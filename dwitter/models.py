import logging
import re
from threading import Thread
from django.core import signing
from django.core.validators import RegexValidator
from django.db import connection, models, transaction
from django.utils import timezone
from django.utils.functional import cached_property
from django.contrib.auth import get_user_model
from django.contrib.auth.models import User
from django.dispatch import receiver
from django.db.models.signals import pre_delete, post_save, m2m_changed
from math import log
from datetime import datetime, timedelta

from .utils import length_of_code

logger = logging.getLogger(__name__)


def get_sentinel_user():
    users = get_user_model().objects
    return users.get_or_create(username='[deleted]', is_active=False)[0]


@receiver(pre_delete, sender=User)
def soft_delete_user_dweets(instance, **kwargs):
    for dweet in Dweet.objects.filter(author=instance):
        dweet.delete()


def hotness_of(likes, posted):
    """
    Hotness is inspired by the Hackernews ranking algorithm
    Read more here:
    https://medium.com/hacking-and-gonzo/how-hacker-news-ranking-algorithm-works-1d9b0cf2c08d
    """
    epoch = datetime(2015, 5, 5)  # arbitrary start date before Dwitter existed
    td = posted.replace(tzinfo=None) - epoch
    epoch_seconds = td.days * 86400 + td.seconds + (float(td.microseconds) / 1000000)

    order = log(max(likes, 1), 2)
    # 86400 seconds = 24 hours.
    # So for every log(2) likes on a dweet, its effective
    # "posted time" moves 24 forward
    # In other words, it takes log2(likes) * 24hrs before
    # a dweet with a single like beat yours
    return round(order + epoch_seconds/86400, 7)


class NotDeletedDweetManager(models.Manager):
    def get_queryset(self):
        base_queryset = super(NotDeletedDweetManager, self).get_queryset()
        return base_queryset.filter(deleted=False)


class Dweet(models.Model):
    code = models.TextField()
    posted = models.DateTimeField(db_index=True)
    reply_to = models.ForeignKey("self", on_delete=models.DO_NOTHING,
                                 related_name="remixes", null=True, blank=True)

    likes = models.ManyToManyField(User, related_name="liked", blank=True)
    # hotness and awesome_count are derived from the likes. They are stored so that
    # lists can be ordered by them with an index, set again whenever the likes of the
    # dweet change (see update_like_totals), and repaired by the recount_awesomes
    # command where a change went past that, such as a deleted user.
    hotness = models.FloatField(default=1.0, db_index=True)
    # The database default lets code from before this field keep inserting dweets,
    # which a rollback of the code without the migration relies on
    awesome_count = models.IntegerField(default=0, db_default=0)
    deleted = models.BooleanField(default=False)

    author = models.ForeignKey(User, on_delete=models.SET(get_sentinel_user),
                               null=True, blank=True)

    objects = NotDeletedDweetManager()
    with_deleted = models.Manager()

    class Meta:
        ordering = ('-posted',)
        indexes = [
            models.Index(fields=['-awesome_count', '-id'], name='dweet_awesome_idx'),
        ]

    def delete(self):
        self.deleted = True
        self.save()
        # Nobody should be led to a dweet that is gone
        Notification.objects.filter(dweet=self).delete()

    def save(self, *args, **kwargs):
        self.calculate_hotness((self.pk is None))
        super(Dweet, self).save(*args, **kwargs)

    @cached_property
    def top_comment(self):
        """
        Return the top comment. This is mainly a caching optimization to avoid queries
        """
        return self.comments.first()

    @cached_property
    def dweet_length(self):
        return length_of_code(self.code)

    @cached_property
    def has_sticky_comment(self):
        """
        True when first comment should be stickied (first comment author == dweet author)
        """
        if self.top_comment is None:
            return False
        return self.top_comment.author == self.author

    def __str__(self):
        return 'd/' + str(self.id) + ' (' + self.author.username + ')'

    def calculate_hotness(self, is_new):
        self.awesome_count = 0 if is_new else self.likes.count()
        self.hotness = hotness_of(self.awesome_count, self.posted)

    def update_like_totals(self):
        """
        Count the likes again and store the count and the hotness.

        The row is locked first. Without the lock, two likes at the same moment each
        count before the other is committed, and the one that saves last stores a
        count that is one short. Only the two derived fields are written, so that
        this cannot undo a change someone else made to the dweet meanwhile.
        """
        with transaction.atomic():
            # no_key: adding a like holds a key-share lock on the dweet, which a
            # plain FOR UPDATE of two simultaneous likes would deadlock on
            Dweet.with_deleted.select_for_update(no_key=True).only('id').get(pk=self.pk)
            self.save(update_fields=['awesome_count', 'hotness'])


@receiver(m2m_changed, sender=Dweet.likes.through, dispatch_uid="recalculate_hotness")
def recalc_hotness(sender, instance, action, **kwargs):
    if action in ("post_add", "post_remove", "post_clear"):
        instance.update_like_totals()


class Comment(models.Model):
    text = models.TextField()
    posted = models.DateTimeField()
    reply_to = models.ForeignKey(Dweet, on_delete=models.CASCADE,
                                 related_name="comments")
    author = models.ForeignKey(User, on_delete=models.CASCADE)

    class Meta:
        ordering = ('posted',)

    def __str__(self):
        return ('c/' +
                str(self.id) +
                ' (' +
                self.author.username +
                ') to ' +
                str(self.reply_to))


class Hashtag(models.Model):
    name = models.CharField(max_length=30, unique=True, db_index=True)
    dweets = models.ManyToManyField(Dweet, related_name="hashtag", blank=True)

    def __str__(self):
        return '#' + self.name


# Go through hashtags mentioned in the comment
# and add them to the parent dweet.
# Should be idempotent.
@receiver(post_save, sender=Comment, dispatch_uid="add_hashtags_from_comment")
def add_hashtags(sender, instance, **kwargs):
    # (?:^|\s)    # go to the start of the line or the next space
    # (?=\S*#)    # lookahead to see is there a '#' after a bunch of non-whitespace characters?
    # (?!\S*:)    # lookahead to check aren't any ':' characters there
    #               (otherwise it's likely an anchor)
    # \S*#        # skip any of the characters leading up to the '#'
    # then do the hashtag grouping that was there before:
    # (?P<hashtag>[_a-zA-Z][_a-zA-Z\d]*)
    hash_pattern = re.compile(r'(?:^|\s)(?=\S*#)(?!\S*:)\S*#(?P<hashtag>[_a-zA-Z][_a-zA-Z\d]*)')
    for hashtag in re.findall(hash_pattern, instance.text):
        h = Hashtag.objects.get_or_create(name=hashtag.lower())[0]
        if not h.dweets.filter(id=instance.reply_to.id).exists():
            h.dweets.add(instance.reply_to)


class Theme(models.Model):
    """
    The theme of a month: a hashtag to make dweets for.

    Themes for coming months are kept secret. They are entered in the admin, and
    nothing outside the admin may show a theme before its month has started; use
    Theme.started() for anything public.
    """
    month = models.DateField(
        unique=True, help_text="Any day of the month the theme is for; saved as its first day.")
    hashtag = models.CharField(
        max_length=30,
        validators=[RegexValidator(r'^[_a-zA-Z][_a-zA-Z0-9]*$',
                                   "Letters, digits and underscores, not starting with a digit.")],
        help_text="Without the #. Dweets with this hashtag in a comment are listed under it.")
    # When the theme was announced on Discord; empty until then
    announced = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ('-month',)

    def clean(self):
        # Before the uniqueness check of a form, so that a second theme for a month
        # is refused there whichever day was entered
        if self.month:
            self.month = self.month.replace(day=1)

    def save(self, *args, **kwargs):
        self.month = self.month.replace(day=1)
        self.hashtag = self.hashtag.lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return '%s: #%s' % (self.month.strftime('%Y-%m'), self.hashtag)

    @staticmethod
    def this_month():
        return timezone.now().date().replace(day=1)

    @classmethod
    def started(cls):
        """ The themes that may be shown: this month's and earlier ones, newest first """
        return cls.objects.filter(month__lte=cls.this_month())

    @classmethod
    def upcoming(cls):
        return cls.objects.filter(month__gt=cls.this_month())


class ModeratorAction(models.Model):
    """
    A record of a moderator acting on content that is not their own.

    Written by dwitter.moderation, in the same transaction as the action itself.
    The people and the content are stored as plain ids and names, not as foreign
    keys, so that a record stays as it was when the comment, the dweet or either
    account is deleted or renamed later.
    """
    DELETED_DWEET = 'deleted_dweet'
    DELETED_COMMENT = 'deleted_comment'
    ACTIONS = (
        (DELETED_DWEET, 'Deleted dweet'),
        (DELETED_COMMENT, 'Deleted comment'),
    )

    time = models.DateTimeField(default=timezone.now, db_index=True)
    action = models.CharField(max_length=30, choices=ACTIONS)
    moderator_id = models.IntegerField()
    moderator_username = models.CharField('moderator', max_length=150)
    # The dweet that was acted on, or the dweet the comment was on
    dweet_id = models.IntegerField(null=True, blank=True)
    comment_id = models.IntegerField(null=True, blank=True)
    # The author of the content when the action was taken
    owner_id = models.IntegerField(null=True, blank=True)
    owner_username = models.CharField('owner', max_length=150, blank=True)
    # What was removed: the code of the dweet or the text of the comment,
    # cut off at SNAPSHOT_LENGTH characters
    snapshot = models.TextField(blank=True)

    SNAPSHOT_LENGTH = 2000

    class Meta:
        ordering = ('-time', '-id')

    def __str__(self):
        target = 'd/%s' % self.dweet_id
        if self.comment_id is not None:
            target = 'c/%s on %s' % (self.comment_id, target)
        return '%s: %s %s' % (self.moderator_username, self.get_action_display(), target)


class Notification(models.Model):
    """
    Something that happened which a user is told about: a comment on their dweet, a
    comment that mentions them, or a remix of their dweet.

    One row per recipient per event, written when the event happens (see the
    receivers below). Awesomes are the exception: they are counted in one row per
    dweet for as long as the author has not seen it, and who gave them is not kept.

    Rows go away with the comment, dweet or user they are about, and
    prune_notifications removes old ones.
    """
    COMMENT = 'comment'
    MENTION = 'mention'
    REMIX = 'remix'
    FOLLOWED_COMMENT = 'followed_comment'
    FOLLOWED_REMIX = 'followed_remix'
    AWESOME = 'awesome'
    KINDS = (
        (COMMENT, 'Commented on your dweet'),
        (MENTION, 'Mentioned you in a comment'),
        (REMIX, 'Remixed your dweet'),
        (FOLLOWED_COMMENT, 'Commented on a dweet you follow'),
        (FOLLOWED_REMIX, 'Remixed a dweet you follow'),
        (AWESOME, 'New awesomes on your dweet'),
    )

    recipient = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notifications')
    kind = models.CharField(max_length=20, choices=KINDS)
    # Who did it. Nobody for awesomes: those are only counted
    actor = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+',
                              null=True, blank=True)
    # The dweet to open: the one commented on, or for a remix the new dweet
    dweet = models.ForeignKey(Dweet, on_delete=models.CASCADE, related_name='+')
    comment = models.ForeignKey(Comment, on_delete=models.CASCADE, related_name='+',
                                null=True, blank=True)
    created = models.DateTimeField(default=timezone.now)
    read = models.BooleanField(default=False)
    # How many awesomes the dweet gained, for the kind that counts them
    awesomes = models.IntegerField(default=0)

    class Meta:
        ordering = ('-id',)
        indexes = [
            models.Index(fields=['recipient', '-id'], name='notification_list_idx'),
            # Counting the unread ones happens on every page a logged-in user loads
            models.Index(fields=['recipient'], condition=models.Q(read=False),
                         name='notification_unread_idx'),
        ]

    def __str__(self):
        return '%s: %s by %s on d/%s' % (
            self.recipient.username, self.kind,
            self.actor.username if self.actor else 'some', self.dweet_id)

    def followed_dweet_id(self):
        """
        The dweet whose followers got this notification, which is the one to
        unfollow to get no more like it. For a remix that is the original.
        """
        if self.kind in (self.COMMENT, self.FOLLOWED_COMMENT):
            return self.dweet_id
        if self.kind in (self.REMIX, self.FOLLOWED_REMIX):
            return self.dweet.reply_to_id
        return None

    def sentence(self):
        """ What happened, as told to the recipient in a push message or an email """
        if self.kind == self.AWESOME:
            return '%d new awesome%s on your dweet d/%s' % (
                self.awesomes, '' if self.awesomes == 1 else 's', self.dweet_id)
        if self.kind == self.FOLLOWED_COMMENT:
            return 'u/%s commented on d/%s, which you follow' % (
                self.actor.username, self.dweet_id)
        if self.kind == self.FOLLOWED_REMIX:
            return 'u/%s remixed d/%s, which you follow, as d/%s' % (
                self.actor.username, self.dweet.reply_to_id, self.dweet_id)
        return 'u/%s %s d/%s' % (self.actor.username, {
            self.COMMENT: 'commented on your dweet',
            self.MENTION: 'mentioned you on',
            self.REMIX: 'remixed your dweet as',
        }[self.kind], self.dweet_id)

    def url(self):
        return 'https://www.dwitter.net/d/%s' % self.dweet_id


class DweetSubscription(models.Model):
    """
    Whether a user follows a dweet, which means being told of new comments on it
    and remixes of it.

    The author of a dweet follows it without a row, and so does nobody else.
    Commenting on a dweet or remixing it adds a row that follows it. Unfollowing
    sets subscribed to False, which also is how authors unfollow their own dweet,
    and such a row is never switched on again by a later comment or remix.
    """
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='+')
    dweet = models.ForeignKey(Dweet, on_delete=models.CASCADE, related_name='+')
    subscribed = models.BooleanField(default=True)

    # At most this many followers are told of one comment or remix
    MAX_NOTIFIED = 100

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['dweet', 'user'], name='one_subscription_per_dweet'),
        ]

    def __str__(self):
        return '%s %s d/%s' % (
            self.user.username, 'follows' if self.subscribed else 'unfollowed', self.dweet_id)

    @classmethod
    def recipients(cls, dweet, kind_for_author, kind_for_followers):
        """ Who is told of something new on the dweet, as {user id: kind} """
        choices = dict(cls.objects.filter(dweet=dweet).order_by('id').values_list(
            'user_id', 'subscribed'))
        followers = [user_id for user_id, subscribed in choices.items() if subscribed]
        recipients = {user_id: kind_for_followers for user_id in followers[:cls.MAX_NOTIFIED]}
        if dweet.author_id and choices.get(dweet.author_id) is not False:
            recipients[dweet.author_id] = kind_for_author
        return recipients

    @classmethod
    def follow_after_taking_part(cls, user, dweet):
        """ Someone who comments on a dweet or remixes it follows it from then on """
        if user.id == dweet.author_id:
            return
        try:
            # A savepoint, so that an error does not break the transaction of the caller
            with transaction.atomic():
                cls.objects.get_or_create(user=user, dweet=dweet)
        except Exception:
            logger.exception('Could not let u/%s follow d/%s', user.username, dweet.id)


class NotificationSettings(models.Model):
    """
    How a user wants to hear of notifications besides the bell on the site.
    Nobody has a row until they change a setting: everything is off by default.
    """
    user = models.OneToOneField(User, on_delete=models.CASCADE,
                                related_name='notification_settings')
    NONE = 'none'
    INSTANTLY = 'instantly'
    DAILY = 'daily'
    WEEKLY = 'weekly'
    EMAIL_CHOICES = [(NONE, 'None'), (INSTANTLY, 'Instantly'), (DAILY, 'Daily'),
                     (WEEKLY, 'Weekly')]
    # At most this many notifications a day lead to an email right away, over all
    # users: a stop in case something goes very wrong
    MAX_INSTANT_EMAILS_A_DAY = 200

    email = models.CharField(max_length=10, choices=EMAIL_CHOICES, default=NONE)
    # The id of the newest notification that needs no daily or weekly email any
    # more: it has been in one, or it was there when the user last chose
    emailed_up_to = models.IntegerField(default=0)
    # When the last daily or weekly email went out, or when the user last chose
    last_emailed = models.DateTimeField(default=timezone.now)
    # The address the user has shown to be theirs, by following the link in an
    # email to it. Notifications are only mailed to this address: anybody can
    # type somebody else's address into their account
    confirmed_email = models.CharField(max_length=254, blank=True, default='')
    confirmation_sent = models.DateTimeField(null=True, blank=True)
    # Whether the user is told of awesomes on their dweets, by the bell included
    awesomes = models.BooleanField(default=True)
    # The newsletter with the top new dweets, to the confirmed address only
    MONTHLY = 'monthly'
    NEWSLETTER_CHOICES = [(NONE, 'None'), (DAILY, 'Daily'), (WEEKLY, 'Weekly'),
                          (MONTHLY, 'Monthly')]
    newsletter = models.CharField(max_length=10, choices=NEWSLETTER_CHOICES, default=NONE)
    newsletter_sent = models.DateTimeField(null=True, blank=True)
    # A push message for every new dweet. Push only: there is no email for this
    # and nothing is added to the list behind the bell
    new_dweets_push = models.BooleanField(default=False)

    class Meta:
        verbose_name_plural = 'notification settings'

    UNSUBSCRIBE_SALT = 'notification-digest-unsubscribe'
    NEWSLETTER_UNSUBSCRIBE_SALT = 'newsletter-unsubscribe'
    CONFIRM_SALT = 'notification-email-confirm'
    CONFIRM_DAYS = 7

    def __str__(self):
        return self.user.username

    @classmethod
    def unsubscribe_url(cls, user):
        """ A link that stops the emails without logging in, for the foot of each one """
        return 'https://www.dwitter.net/apiv2beta/notifications/unsubscribe/?token=%s' % (
            signing.dumps(user.id, salt=cls.UNSUBSCRIBE_SALT))

    @classmethod
    def newsletter_unsubscribe_url(cls, user):
        return ('https://www.dwitter.net/apiv2beta/notifications/unsubscribe_newsletter/'
                '?token=%s' % signing.dumps(user.id, salt=cls.NEWSLETTER_UNSUBSCRIBE_SALT))

    def can_email(self):
        """ Whether the address of the user is the one they confirmed """
        address = self.user.email.strip().lower()
        return bool(address) and address == self.confirmed_email.lower()

    @classmethod
    def confirm_url(cls, user):
        """ The link in the email that asks whether the address is theirs """
        return 'https://www.dwitter.net/apiv2beta/notifications/confirm_email/?token=%s' % (
            signing.dumps([user.id, user.email.strip().lower()], salt=cls.CONFIRM_SALT))

    @classmethod
    def from_confirm_token(cls, token):
        """ The user id and the address of a confirm link, or (None, None) """
        try:
            user_id, address = signing.loads(
                token, salt=cls.CONFIRM_SALT, max_age=cls.CONFIRM_DAYS * 24 * 60 * 60)
            return user_id, address
        except (signing.BadSignature, ValueError, TypeError):
            return None, None

    @classmethod
    def user_id_from_unsubscribe_token(cls, token, salt=UNSUBSCRIBE_SALT):
        try:
            return signing.loads(token, salt=salt)
        except signing.BadSignature:
            return None


class PushSubscription(models.Model):
    """
    A browser that asked for push notifications for a user: the address at the
    push service of its vendor, and the two keys to encrypt messages for it.
    """
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='push_subscriptions')
    endpoint = models.CharField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    created = models.DateTimeField(default=timezone.now)

    MAX_PER_USER = 10

    def __str__(self):
        return '%s at %s' % (self.user.username, self.endpoint[:40])


# A reference to a user in a comment, as the site links it: u/name
MENTION_PATTERN = re.compile(r'(?:^|[^a-zA-Z\d])u/(?P<username>[\w.@+-]+)')
# A comment cannot be used to notify a crowd
MAX_MENTIONS = 5


def _notify(recipient_ids_and_kinds, actor, dweet, comment=None):
    """
    Store the notifications. A failure here is logged and otherwise ignored: a
    notification is never a reason to refuse a comment or a dweet.
    """
    try:
        # A savepoint, so that an error does not break the transaction of the caller
        with transaction.atomic():
            active = set(User.objects.filter(
                id__in=recipient_ids_and_kinds.keys(), is_active=True
            ).values_list('id', flat=True))
            notifications = Notification.objects.bulk_create([
                Notification(recipient_id=recipient_id, kind=kind, actor=actor,
                             dweet=dweet, comment=comment)
                for recipient_id, kind in recipient_ids_and_kinds.items()
                if recipient_id in active and recipient_id != actor.id
            ])
            _deliver(notifications)
    except Exception:
        logger.exception('Could not store notifications for d/%s', dweet.id)


def _deliver(notifications):
    """
    Send the notifications to the browsers that subscribed to push messages, and
    by email to the users who want an email right away. It happens after the
    response to the user, in a thread: the push and mail services are other
    people's servers, and nobody should wait for them to post a comment.
    """
    if not notifications:
        return
    _send_after_response(_instant_emails(notifications), _push_messages(notifications))


def _send_after_response(emails, pushes):
    if not pushes and not emails:
        return

    def send():
        from dwitter import webpush

        for email in emails:
            try:
                email.send()
            except Exception:
                logger.exception('Could not send a notification email')
        gone = []
        for subscription_id, endpoint, p256dh, auth, message in pushes:
            try:
                if webpush.send(endpoint, p256dh, auth, message) in (404, 410):
                    gone.append(subscription_id)
            except Exception:
                logger.exception('Could not send a push message')
        if gone:
            # The browser no longer wants them, or the user took the permission away
            try:
                PushSubscription.objects.filter(id__in=gone).delete()
            finally:
                connection.close()

    transaction.on_commit(lambda: Thread(target=send, daemon=True).start())


def _push_messages(notifications):
    from dwitter import webpush

    if not webpush.is_configured():
        return []
    return [
        (subscription.id, subscription.endpoint, subscription.p256dh, subscription.auth, {
            'title': 'Dwitter',
            'body': notification.sentence(),
            'url': notification.url(),
            'tag': 'notification-%s' % notification.id,
        })
        for notification in notifications
        for subscription in PushSubscription.objects.filter(user_id=notification.recipient_id)
    ]


def _instant_emails(notifications):
    """
    The emails for the recipients who want one right away. A dweet leads to one
    email only, until the recipient has seen its notifications on the site: a
    busy thread should not be an email for every comment. Awesomes never lead
    to an email right away, they only show up in the daily and weekly ones.
    """
    from dwitter import notification_email

    notifications = [notification for notification in notifications
                     if notification.kind != Notification.AWESOME]

    wanted = {
        settings_of_user.user_id: settings_of_user
        for settings_of_user in NotificationSettings.objects.filter(
            user_id__in=[notification.recipient_id for notification in notifications],
            email=NotificationSettings.INSTANTLY,
        ).select_related('user')
        if settings_of_user.can_email()
    }
    if not wanted:
        return []
    today = Notification.objects.filter(
        created__gt=timezone.now() - timedelta(days=1),
        recipient__notification_settings__email=NotificationSettings.INSTANTLY).count()
    if today > NotificationSettings.MAX_INSTANT_EMAILS_A_DAY:
        logger.warning('Too many instant notification emails today, not sending more')
        return []
    emails = []
    for notification in notifications:
        settings_of_user = wanted.get(notification.recipient_id)
        if not settings_of_user:
            continue
        waiting = Notification.objects.filter(
            recipient_id=notification.recipient_id, dweet_id=notification.dweet_id,
            read=False, id__gt=settings_of_user.emailed_up_to, id__lt=notification.id
        ).exclude(kind=Notification.AWESOME)
        if not waiting.exists():
            emails.append(notification_email.message(settings_of_user.user, [notification], 1))
    return emails


@receiver(post_save, sender=Comment, dispatch_uid="notify_about_comment")
def notify_about_comment(sender, instance, created, **kwargs):
    if not created:
        return
    dweet = instance.reply_to
    # The author of the dweet and the users who follow it
    recipients = DweetSubscription.recipients(
        dweet, Notification.COMMENT, Notification.FOLLOWED_COMMENT)

    names = []
    for name in MENTION_PATTERN.findall(instance.text):
        # "thanks u/name." ends a sentence; a name may also really end in a dot
        names += [name, name.rstrip('.')]
    if names:
        mentioned = User.objects.filter(username__in=names).values_list('id', flat=True)
        for user_id in list(mentioned)[:MAX_MENTIONS]:
            # The author of the dweet hears about the comment as a comment,
            # mentioned or not. Anybody else hears about the mention, also when
            # they unfollowed the dweet: it is addressed to them
            if recipients.get(user_id) != Notification.COMMENT:
                recipients[user_id] = Notification.MENTION

    _notify(recipients, instance.author, dweet, instance)
    DweetSubscription.follow_after_taking_part(instance.author, dweet)


@receiver(post_save, sender=Dweet, dispatch_uid="notify_about_remix")
def notify_about_remix(sender, instance, created, **kwargs):
    if not created or not instance.reply_to_id or not instance.author_id:
        return
    original = Dweet.with_deleted.filter(id=instance.reply_to_id).first()
    if original is None:
        return
    recipients = DweetSubscription.recipients(
        original, Notification.REMIX, Notification.FOLLOWED_REMIX)
    _notify(recipients, instance.author, instance)
    DweetSubscription.follow_after_taking_part(instance.author, original)


# A new dweet is pushed to at most this many browsers
MAX_NEW_DWEET_PUSHES = 500


# Connected after notify_about_remix, so that its notifications are there to look at
@receiver(post_save, sender=Dweet, dispatch_uid="push_new_dweet")
def push_new_dweet(sender, instance, created, **kwargs):
    """
    Push the new dweet to the users who asked to hear of every one. Those who
    are told of it anyway, because it is a remix of a dweet they follow, are not
    told twice.
    """
    from dwitter import webpush

    if not created or not instance.author_id or instance.deleted:
        return
    try:
        if not webpush.is_configured():
            return
        told = Notification.objects.filter(dweet=instance).values('recipient_id')
        subscriptions = PushSubscription.objects.filter(
            user__notification_settings__new_dweets_push=True, user__is_active=True,
        ).exclude(user_id=instance.author_id).exclude(user_id__in=told)
        message = {
            'title': 'Dwitter',
            'body': 'New dweet d/%s by u/%s' % (instance.id, instance.author.username),
            'url': 'https://www.dwitter.net/d/%s' % instance.id,
            'tag': 'dweet-%s' % instance.id,
        }
        _send_after_response([], [
            (subscription.id, subscription.endpoint, subscription.p256dh, subscription.auth,
             message)
            for subscription in subscriptions[:MAX_NEW_DWEET_PUSHES]
        ])
    except Exception:
        logger.exception('Could not push the new dweet d/%s', instance.id)


@receiver(m2m_changed, sender=Dweet.likes.through, dispatch_uid="notify_about_awesomes")
def notify_about_awesomes(sender, instance, action, reverse, pk_set, **kwargs):
    if reverse or not pk_set:
        return
    others = set(pk_set) - {instance.author_id}
    if action == "pre_remove":
        # Removing an awesome that was not there is not an error, and is announced
        # like a real one: count the real ones while they are still there
        instance._awesomes_being_removed = instance.likes.filter(pk__in=others).count()
    elif action == "post_remove":
        _count_awesomes(instance, -getattr(instance, '_awesomes_being_removed', 0))
    elif action == "post_add":
        # pk_set has only the users who had not given one yet
        _count_awesomes(instance, len(others))


def _count_awesomes(dweet, change):
    """
    Add the change to the notification that counts the new awesomes of the dweet
    for its author. There is one such notification at a time: it counts until
    the author has seen it, and the next awesome after that starts a new one.

    An awesome that is taken back is taken off the count, so that giving and
    taking one over and over tells the author nothing. The row is replaced
    instead of changed, which moves it to the top of the list. A push message is
    only sent when the counting starts.
    """
    if not change or dweet.deleted:
        return
    try:
        # A savepoint, so that an error does not break the transaction of the caller
        with transaction.atomic():
            wanted = User.objects.filter(id=dweet.author_id, is_active=True).exclude(
                notification_settings__awesomes=False)
            if not wanted.exists():
                return
            # The lock keeps two awesomes at the same moment from each starting a count
            Dweet.with_deleted.select_for_update(no_key=True).only('id').get(pk=dweet.pk)
            counting = Notification.objects.filter(
                recipient_id=dweet.author_id, dweet=dweet, kind=Notification.AWESOME,
                read=False).first()
            awesomes = (counting.awesomes if counting else 0) + change
            if counting:
                counting.delete()
            if awesomes <= 0:
                return
            notification = Notification.objects.create(
                recipient_id=dweet.author_id, dweet=dweet, kind=Notification.AWESOME,
                awesomes=awesomes)
            if not counting:
                _deliver([notification])
    except Exception:
        logger.exception('Could not count the awesomes of d/%s', dweet.id)
