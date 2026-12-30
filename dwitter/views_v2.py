import datetime
from urllib.parse import urlencode
from dateutil.parser import parse
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import cache, caches
from django.http import HttpResponse
from django.utils.html import escape

from django.db.models import BooleanField, Count, Prefetch, Q, Sum, Value
from django.db.models.expressions import Exists, OuterRef
from django.utils import timezone

from rest_framework import mixins, viewsets, status
from rest_framework.authentication import SessionAuthentication
from rest_framework.authtoken.models import Token
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.serializers import ValidationError
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.generics import GenericAPIView, get_object_or_404
from rest_framework.views import APIView

from dwitter import moderation, notification_email, webpush
from dwitter.webhooks import Webhooks
from dwitter.models import Comment, Dweet, Hashtag, Notification, Theme
from dwitter.models import DweetSubscription, NotificationSettings, PushSubscription
from dwitter.templatetags.to_gravatar_url import to_gravatar_url
from dwitter.serializers_v2 import DweetSerializer, UserSerializer
from dwitter.serializers_v2 import SetEmailSerializer, SetPasswordSerializer
from dwitter.utils import length_of_code

# How long the dweet list is cached for anonymous users, in seconds
CACHE_TTL = 30

# Longer search texts are cut off
MAX_SEARCH_LENGTH = 100

# The query parameters the dweet list understands. Only these go into the cache key.
LIST_PARAMETERS = ('order_by', 'posted_before', 'posted_after', 'username', 'hashtag',
                   'awesomed_by', 'search', 'limit', 'offset')

# How long the hashtag counts are cached, in seconds
HASHTAG_CACHE_TTL = 300

# How many hashtags a prefix lookup returns
HASHTAG_SUGGESTIONS = 10


def parse_time(text, default):
    try:
        return parse(text)
    except (ValueError, OverflowError):
        return default


class UserViewSet(mixins.RetrieveModelMixin, mixins.CreateModelMixin, viewsets.GenericViewSet):
    queryset = User.objects.all()
    serializer_class = UserSerializer

    def get_permissions(self):
        # POST action to create new user need to be available to everyone
        if self.request.method == 'POST' and self.action == 'create':
            self.permission_classes = (AllowAny,)

        return super(UserViewSet, self).get_permissions()

    def get_object(self):
        if self.kwargs['pk'] == 'me':
            if self.request.user.is_authenticated:
                return self.request.user
            else:
                raise PermissionDenied()
        return super().get_object()

    @action(detail=True, methods=['POST'])
    def set_email(self, request, pk=None):
        user = self.get_object()
        if user != self.request.user:
            raise PermissionDenied()
        serializer = SetEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user.email = serializer.validated_data['email']
        user.save()
        context = self.get_serializer_context()
        return Response(UserSerializer(context=context).to_representation(user))

    @action(detail=True, methods=['POST'])
    def set_password(self, request, pk=None):
        user = self.get_object()
        context = self.get_serializer_context()
        if user != self.request.user:
            raise PermissionDenied()
        serializer = SetPasswordSerializer(data=request.data, context=context)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        return Response(UserSerializer(context=context).to_representation(user))


class DweetViewSet(mixins.RetrieveModelMixin,
                   mixins.ListModelMixin,
                   mixins.CreateModelMixin,
                   mixins.DestroyModelMixin,
                   viewsets.GenericViewSet):
    queryset = Dweet.objects.all().select_related(
        'author',
        'reply_to',
        'reply_to__author'
    ).prefetch_related(
        Prefetch('remixes'),
        Prefetch('comments', queryset=Comment.objects.select_related('author'))
    ).order_by('-hotness')

    serializer_class = DweetSerializer

    def retrieve(self, request, pk):
        # For single dweet view, also include deleted dweets.
        # DRF's get_object_or_404 also turns a non-integer pk into a 404.
        queryset = Dweet.with_deleted.select_related(
            'author',
            'reply_to',
            'reply_to__author'
        ).prefetch_related(
            Prefetch('remixes'),
            Prefetch('comments', queryset=Comment.objects.select_related('author'))
        ).annotate(
            has_user_awesomed=Exists(Dweet.objects.filter(
                id=OuterRef('id'), likes__in=[request.user.id]))
        )
        dweet = get_object_or_404(queryset, id=pk)

        context = self.get_serializer_context()
        return Response(DweetSerializer(context=context).to_representation(dweet))

    def create(self, request):
        code = request.data.get('code', '')
        if (length_of_code(code) > 140):
            raise ValidationError("Code longer than 140 characters")

        remix_of_pk = request.data.get('remix_of', -1)
        # Using filter().first() will return None if it doesn't exist
        # instead of raising a DoesNotExist exception
        remix_of = self.queryset.filter(pk=remix_of_pk).first()

        d = Dweet(code=code,
                  author=request.user,
                  reply_to=remix_of,
                  posted=timezone.now())
        d.save()
        d.likes.add(d.author)
        d.save()

        first_comment = request.data.get('first-comment', '')
        if first_comment:
            c = Comment(text=first_comment,
                        posted=timezone.now(),
                        author=request.user,
                        reply_to=d)
            c.save()

        return self.retrieve(request, d.id)

    def get_throttles(self):
        if self.action == 'list' and self.request.query_params.get('search', '').strip():
            return [SearchBurstThrottle(), SearchHourThrottle()]
        return super().get_throttles()

    def list(self, request):
        posted_before = parse_time(
            request.query_params.get('posted_before', ''),
            datetime.datetime(year=9999, month=12, day=31, tzinfo=datetime.timezone.utc))
        posted_after = parse_time(
            request.query_params.get('posted_after', ''),
            datetime.datetime(year=1, month=1, day=1, tzinfo=datetime.timezone.utc))
        # The frontend sends "a month ago" to the millisecond, which is a new value on
        # every request. Rounded down to the hour, such requests share a cache entry.
        posted_after = posted_after.replace(minute=0, second=0, microsecond=0)

        # Only the known parameters, in a fixed order: an unknown or reordered
        # parameter must not make a new cache entry and a new run of the query
        key_parts = {name: request.query_params.get(name, '') for name in LIST_PARAMETERS}
        key_parts['posted_after'] = posted_after.isoformat()
        cache_key = 'dweets:list:' + urlencode(key_parts)

        if not request.user.is_authenticated:
            cached = cache.get(cache_key)
            if cached is not None:
                return Response(cached)

        order_by = request.query_params.get('order_by', '-hotness')
        if order_by not in ('hotness', '-hotness', 'posted', '-posted', '-awesome_count', '?'):
            order_by = '-hotness'

        username = request.query_params.get('username', None)
        hashtag = request.query_params.get('hashtag', None)
        awesomed_by = request.query_params.get('awesomed_by', None)
        filters = {}
        if username:
            filters['author__username'] = username
        if hashtag:
            filters['hashtag__name'] = hashtag
        if awesomed_by:
            # A subquery, not a join on likes, which would repeat nothing here but
            # costs more than looking the ids up
            filters['id__in'] = Dweet.likes.through.objects.filter(
                user__username=awesomed_by).values('dweet_id')

        if request.user.is_authenticated:
            self.queryset = self.queryset.annotate(
                has_user_awesomed=Exists(Dweet.objects.filter(
                    id=OuterRef('id'), likes__in=[request.user.id]))
            )
        else:
            self.queryset = self.queryset.annotate(
                has_user_awesomed=Value(False, output_field=BooleanField())
            )

        # The id breaks ties, so that dweets with the same count or hotness keep
        # their place from one page to the next
        ordering = (order_by,) if order_by == '?' else (order_by, '-id')
        self.queryset = self.queryset.order_by(*ordering).filter(
            posted__gte=posted_after, posted__lt=posted_before, **filters)

        search = request.query_params.get('search', '').strip()[:MAX_SEARCH_LENGTH]
        if search:
            # Case-insensitive match in the code, the author's name or any comment
            # (the first comment is the dweet's title). Comments are matched by id,
            # not joined, which would repeat a dweet for every matching comment.
            self.queryset = self.queryset.filter(
                Q(code__icontains=search)
                | Q(author__username__icontains=search)
                | Q(id__in=Comment.objects.filter(
                    text__icontains=search).values('reply_to')))

        response = super().list(request)

        if not request.user.is_authenticated and response.status_code == 200:
            cache.set(cache_key, response.data, CACHE_TTL)

        return response

    def destroy(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            raise PermissionDenied()

        dweet = self.get_object()

        # Only allow deletion of own dweets
        # unless the deleter is a mod
        if request.user == dweet.author or request.user.is_staff:
            moderation.delete_dweet(dweet, request.user)
            return Response(status=status.HTTP_204_NO_CONTENT)

        raise PermissionDenied()

    @action(methods=['POST'], detail=True)
    def set_like(self, request, pk=None):
        if not request.user.is_authenticated:
            raise PermissionDenied()

        dweet = self.get_object()

        like = request.data.get('like', True)

        if like:
            dweet.likes.add(request.user)
        else:
            dweet.likes.remove(request.user)

        return self.retrieve(request, dweet.id)

    @action(methods=['POST'], detail=True)
    def add_comment(self, request, pk=None):
        if not request.user.is_authenticated:
            raise PermissionDenied()

        text = request.data.get('text', '')

        dweet = self.get_object()
        Comment.objects.create(
            reply_to=dweet, text=text, author=request.user, posted=timezone.now())

        return self.retrieve(request, dweet.id)

    @action(methods=['POST'], detail=True)
    def report(self, request, pk=None):
        if not request.user.is_authenticated:
            raise PermissionDenied()

        dweet = self.get_object()
        result = Webhooks.send_mod_chat_message('[u/%s](https://www.dwitter.net/u/%s) reported [d/%s](https://www.dwitter.net/d/%s)' % (  # noqa: E501
            request.user.username,
            request.user.username,
            dweet.id,
            dweet.id,
        ))

        content = {'success': result}
        return_code = status.HTTP_200_OK
        if not result:
            return_code = status.HTTP_503_SERVICE_UNAVAILABLE

        return Response(content, status=return_code)


class CommentViewSet(viewsets.GenericViewSet,
                     mixins.DestroyModelMixin):
    queryset = Comment.objects.all().select_related(
        'author',
    ).order_by('posted')
    serializer_class = DweetSerializer

    def destroy(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            raise PermissionDenied()

        comment = self.get_object()

        # Only allow deletion of own dweets
        # unless the deleter is a mod
        if request.user == comment.author or request.user.is_staff:
            moderation.delete_comment(comment, request.user)
            return Response(status=status.HTTP_204_NO_CONTENT)

        raise PermissionDenied()

    @action(methods=['POST'], detail=True)
    def report(self, request, pk=None):
        if not request.user.is_authenticated:
            raise PermissionDenied()

        comment = self.get_object()
        result = Webhooks.send_mod_chat_message('[u/%s](https://www.dwitter.net/u/%s) reported comment on'  # noqa: E501
                                                ' [d/%s](https://www.dwitter.net/d/%s)'
                                                ' by [u/%s](https://www.dwitter.net/u/%s):'
                                                ' "%s" (Comment id: %d)' % (
                                                    request.user.username, request.user.username,
                                                    comment.reply_to.pk, comment.reply_to.pk,
                                                    comment.author, comment.author,
                                                    comment.text, comment.pk)
                                                )
        content = {'success': result}
        return_code = status.HTTP_200_OK
        if not result:
            return_code = status.HTTP_503_SERVICE_UNAVAILABLE

        return Response(content, status=return_code)


class StatsAPI(GenericAPIView):
    queryset = Dweet.objects.all()

    def get(self, _, **kwargs):
        username = kwargs.get('url_username')
        dweets = self.queryset.filter(author__username=username)
        stats = {
            'dweet_count': dweets.count(),
            'awesome_count': dweets.aggregate(total=Sum('awesome_count'))['total'] or 0,
        }
        return Response(stats)


class AddressThrottle(SimpleRateThrottle):
    """
    Limit requests per client address.

    The counters live in the cache, which is per gunicorn worker, so the real limit
    is up to the rate times the worker count.
    """
    def allow_request(self, request, view):
        if not settings.THROTTLE_ENABLED:
            return True
        return super().allow_request(request, view)

    # Its own cache, so that other cached things cannot push the counters out
    cache = caches['throttle']

    def get_cache_key(self, request, view):
        return 'throttle_%s_%s' % (self.scope, self.get_ident(request))


# Every new search text is a scan of all dweets and comments in the database
class SearchBurstThrottle(AddressThrottle):
    scope = 'search_burst'
    rate = '30/min'


class SearchHourThrottle(AddressThrottle):
    scope = 'search_hour'
    rate = '500/hour'


class LoginThrottle(AddressThrottle):
    """
    Limit login attempts, to slow down password guessing.

    The limit is per address and not per username, so nobody can lock another user
    out of their account by guessing at it.
    """


# The rates are far above what a person needs, also behind a shared address such as a
# school, and far below what guessing a password takes: at most 300 a day per worker.
class LoginBurstThrottle(LoginThrottle):
    scope = 'login_burst'
    rate = '20/min'


class LoginHourThrottle(LoginThrottle):
    scope = 'login_hour'
    rate = '100/hour'


class LoginDayThrottle(LoginThrottle):
    scope = 'login_day'
    rate = '300/day'


class LoginAPI(ObtainAuthToken):
    """
    Exchange a username and password for an API token.

    No authentication classes: the default ones include session authentication, which
    rejects a POST without a CSRF token from a browser that still has a session cookie
    from the Django frontend. Logging in must work regardless of that cookie.
    """
    authentication_classes = ()
    throttle_classes = (LoginBurstThrottle, LoginHourThrottle, LoginDayThrottle)


class SessionTokenAPI(APIView):
    """
    Give a browser that is logged in with a Django session cookie its API token.

    This lets the React frontend take over the login of someone who logged in on the
    Django frontend, when both are served from the same origin. Only the session cookie
    is accepted. The response cannot be read from another origin: the CORS headers do
    not allow credentials.
    """
    authentication_classes = (SessionAuthentication,)
    permission_classes = (IsAuthenticated,)

    def get(self, request):
        token, _ = Token.objects.get_or_create(user=request.user)
        response = Response({'token': token.key})
        response['Cache-Control'] = 'no-store'
        return response


class ThemesAPI(APIView):
    """
    The theme of the month and the earlier ones. Coming themes are secret, so this
    lists only themes whose month has started.
    """
    authentication_classes = ()
    permission_classes = (AllowAny,)

    def get(self, request):
        cache_key = 'themes:' + Theme.this_month().isoformat()
        themes = cache.get(cache_key)
        if themes is None:
            themes = [{
                'month': theme.month.strftime('%Y-%m'),
                'hashtag': theme.hashtag,
            } for theme in Theme.started()]
            cache.set(cache_key, themes, 300)

        has_current = bool(themes) and themes[0]['month'] == Theme.this_month().strftime('%Y-%m')
        return Response({
            'current': themes[0] if has_current else None,
            'past': themes[1:] if has_current else themes,
        })


class HashtagsAPI(APIView):
    """
    The most used hashtags whose name starts with ?prefix=, for autocompletion.

    All hashtags with their counts are fetched in one query and cached together, and
    every prefix is answered from that list. So the database cost does not depend on
    how many different prefixes are asked for, and they cannot fill the cache.
    """
    authentication_classes = ()
    permission_classes = (AllowAny,)

    def get(self, request):
        max_length = Hashtag._meta.get_field('name').max_length
        prefix = request.query_params.get('prefix', '').lower()[:max_length]

        # Sorted by count, so the first matches are the most used ones
        counts = cache.get('hashtags:counts')
        if counts is None:
            counts = list(
                Hashtag.objects.filter(dweets__deleted=False)
                .annotate(dweet_count=Count('dweets'))
                .order_by('-dweet_count', 'name')
                .values_list('name', 'dweet_count'))
            cache.set('hashtags:counts', counts, HASHTAG_CACHE_TTL)

        matches = []
        for name, dweet_count in counts:
            if name.startswith(prefix):
                matches.append({'name': name, 'dweet_count': dweet_count})
                if len(matches) == HASHTAG_SUGGESTIONS:
                    break

        response = Response(matches)
        response['Cache-Control'] = 'public, max-age=%d' % HASHTAG_CACHE_TTL
        return response


class NotificationsAPI(APIView):
    """
    The notifications of the logged-in user.

    GET  notifications/               the newest ones (?limit, ?offset), with unread_count
    GET  notifications/unread_count/  only the count, for the badge
    POST notifications/mark_read/     mark as read; {"up_to": id} leaves newer ones unread,
                                      {"id": id} marks only that one
    POST notifications/clear/         delete them; {"up_to": id} keeps newer ones
    DELETE notifications/<id>/        delete one
    POST notifications/unfollow/      {"dweet_id": id}: no more notifications about
                                      comments on that dweet or remixes of it
    POST notifications/follow/        {"dweet_id": id}: follow it (again)

    A notification has followed_dweet_id when it came from following a dweet,
    which includes the user's own dweets: that is the dweet to unfollow.

    The kind "awesome" has no actor: it says how many awesomes the dweet gained
    since the user last looked, in awesomes.
    """
    permission_classes = (IsAuthenticated,)
    MAX_LIMIT = 50
    TEXT_LENGTH = 140

    def unread_count(self, request):
        return Notification.objects.filter(recipient=request.user, read=False).count()

    def get(self, request, action=None, pk=None):
        if action == 'unread_count':
            return Response({'unread_count': self.unread_count(request)})
        if action is not None or pk is not None:
            return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)

        try:
            limit = min(max(int(request.query_params.get('limit', 20)), 1), self.MAX_LIMIT)
            offset = max(int(request.query_params.get('offset', 0)), 0)
        except ValueError:
            raise ValidationError('limit and offset must be numbers')

        notifications = Notification.objects.filter(recipient=request.user).select_related(
            'actor', 'comment', 'dweet')[offset:offset + limit]
        return Response({
            'unread_count': self.unread_count(request),
            'results': [{
                'id': notification.id,
                'kind': notification.kind,
                'actor': {
                    'username': notification.actor.username,
                    'avatar': to_gravatar_url(notification.actor.email),
                } if notification.actor else None,
                'awesomes': notification.awesomes,
                'dweet_id': notification.dweet_id,
                'followed_dweet_id': notification.followed_dweet_id(),
                'comment_id': notification.comment_id,
                'text': (notification.comment.text[:self.TEXT_LENGTH]
                         if notification.comment else ''),
                'created': notification.created,
                'read': notification.read,
            } for notification in notifications],
        })

    def follow(self, request, subscribed):
        try:
            dweet = Dweet.objects.filter(id=int(request.data.get('dweet_id'))).first()
        except (TypeError, ValueError):
            raise ValidationError('dweet_id must be the id of a dweet')
        if dweet is None:
            raise ValidationError('There is no such dweet')
        DweetSubscription.objects.update_or_create(
            user=request.user, dweet=dweet, defaults={'subscribed': subscribed})
        return Response({'dweet_id': dweet.id, 'subscribed': subscribed})

    def post(self, request, action=None, pk=None):
        if action in ('follow', 'unfollow'):
            return self.follow(request, action == 'follow')
        if action not in ('mark_read', 'clear'):
            return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)

        notifications = Notification.objects.filter(recipient=request.user)
        try:
            if request.data.get('up_to') is not None:
                notifications = notifications.filter(id__lte=int(request.data['up_to']))
            if request.data.get('id') is not None:
                notifications = notifications.filter(id=int(request.data['id']))
        except (TypeError, ValueError):
            raise ValidationError('up_to and id must be notification ids')

        if action == 'clear':
            notifications.delete()
        else:
            notifications.filter(read=False).update(read=True)
        return Response({'unread_count': self.unread_count(request)})

    def delete(self, request, action=None, pk=None):
        if pk is None:
            return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)
        # Somebody else's notification is simply not found here
        Notification.objects.filter(recipient=request.user, id=pk).delete()
        return Response({'unread_count': self.unread_count(request)})


class NotificationSettingsAPI(APIView):
    """
    How the logged-in user wants to hear of notifications besides the bell.

    GET  notifications/settings/   {"email", "has_email", "email_confirmed", "awesomes",
                                    "newsletter", "new_dweets_push", "push_public_key"}
    POST notifications/settings/   any of these, the others stay as they are:
                                   {"email": "none", "instantly", "daily" or "weekly",
                                    "newsletter": "none", "daily", "weekly" or "monthly",
                                    "awesomes": true or false,
                                    "new_dweets_push": true or false}

    awesomes is whether the user is told of awesomes on their dweets at all.
    newsletter is how often the user is mailed the top new dweets.
    new_dweets_push sends a push message for every new dweet, to the browsers
    of the user that subscribed to push messages.

    Notifications are only mailed to an address the user has confirmed. Choosing
    emails with an unconfirmed address saves the choice and sends an email with a
    link to confirm it; posting the same choice again sends that email again, at
    most once an hour.

    push_public_key is null when the server has no keys for push messages.
    """
    permission_classes = (IsAuthenticated,)
    CONFIRMATION_EVERY = datetime.timedelta(hours=1)

    def get(self, request):
        settings_of_user = NotificationSettings.objects.filter(user=request.user).first()
        return Response({
            'email': settings_of_user.email if settings_of_user else NotificationSettings.NONE,
            'has_email': bool(request.user.email),
            'email_confirmed': bool(settings_of_user and settings_of_user.can_email()),
            'awesomes': settings_of_user.awesomes if settings_of_user else True,
            'newsletter': (settings_of_user.newsletter if settings_of_user
                           else NotificationSettings.NONE),
            'new_dweets_push': bool(settings_of_user and settings_of_user.new_dweets_push),
            'push_public_key': webpush.public_key(),
        })

    def post(self, request):
        given = {name: request.data[name]
                 for name in ('email', 'newsletter', 'awesomes', 'new_dweets_push')
                 if request.data.get(name) is not None}
        if not given:
            raise ValidationError('Nothing to change')
        for name in ('awesomes', 'new_dweets_push'):
            if name in given and not isinstance(given[name], bool):
                raise ValidationError(name + ' must be true or false')
        if 'email' in given and given['email'] not in dict(NotificationSettings.EMAIL_CHOICES):
            raise ValidationError('email must be none, instantly, daily or weekly')
        if ('newsletter' in given
                and given['newsletter'] not in dict(NotificationSettings.NEWSLETTER_CHOICES)):
            raise ValidationError('newsletter must be none, daily, weekly or monthly')
        wants_mail = [given[name] for name in ('email', 'newsletter')
                      if given.get(name, NotificationSettings.NONE) != NotificationSettings.NONE]
        if wants_mail and not request.user.email:
            raise ValidationError('Set an email address first')

        settings_of_user, _ = NotificationSettings.objects.get_or_create(user=request.user)
        if 'email' in given and given['email'] != settings_of_user.email:
            # The emails are about what happens from now on
            newest = Notification.objects.filter(recipient=request.user).first()
            settings_of_user.emailed_up_to = newest.id if newest else 0
            settings_of_user.last_emailed = timezone.now()
        for name, value in given.items():
            setattr(settings_of_user, name, value)
        now = timezone.now()
        if (wants_mail and not settings_of_user.can_email()
                and (settings_of_user.confirmation_sent is None
                     or settings_of_user.confirmation_sent < now - self.CONFIRMATION_EVERY)):
            settings_of_user.confirmation_sent = now
            settings_of_user.save()
            try:
                notification_email.confirmation(request.user).send()
            except Exception:
                settings_of_user.confirmation_sent = None
                settings_of_user.save(update_fields=['confirmation_sent'])
                raise ValidationError('Could not send the email to confirm your address')
        else:
            settings_of_user.save()
        return self.get(request)


class PushSubscriptionsAPI(APIView):
    """
    The browsers that get push messages for the logged-in user.

    POST notifications/push/subscribe/    {"endpoint", "keys": {"p256dh", "auth"}},
                                          which is what the browser hands out
    POST notifications/push/unsubscribe/  {"endpoint"}
    """
    permission_classes = (IsAuthenticated,)

    def post(self, request, action):
        endpoint = request.data.get('endpoint')
        if not isinstance(endpoint, str):
            raise ValidationError('endpoint is missing')

        if action == 'unsubscribe':
            PushSubscription.objects.filter(user=request.user, endpoint=endpoint).delete()
            return Response({'subscribed': False})

        if not webpush.is_configured():
            raise ValidationError('Push messages are not set up on this server')
        keys = request.data.get('keys')
        keys = keys if isinstance(keys, dict) else {}
        p256dh, auth = keys.get('p256dh'), keys.get('auth')
        fields = PushSubscription._meta
        if (not isinstance(p256dh, str) or not isinstance(auth, str)
                or len(endpoint) > fields.get_field('endpoint').max_length
                or len(p256dh) > fields.get_field('p256dh').max_length
                or len(auth) > fields.get_field('auth').max_length
                or not webpush.is_push_service(endpoint)):
            raise ValidationError('Not a push subscription of a known browser')
        try:
            webpush.encrypt(b'', p256dh, auth)
        except Exception:
            raise ValidationError('The keys of the subscription are not valid')

        # A browser has one subscription. It follows whoever is logged in there.
        PushSubscription.objects.update_or_create(
            endpoint=endpoint, defaults={'user': request.user, 'p256dh': p256dh, 'auth': auth})
        too_many = PushSubscription.objects.filter(user=request.user).order_by(
            '-id').values_list('id', flat=True)[PushSubscription.MAX_PER_USER:]
        PushSubscription.objects.filter(id__in=list(too_many)).delete()
        return Response({'subscribed': True})


class DigestUnsubscribeAPI(APIView):
    """
    The link at the foot of the notification emails. It works without logging in.
    Opening it shows a button, and the button (a POST) stops the emails: programs
    that open the links in an email to check them should not unsubscribe anybody.
    Mail programs with their own unsubscribe button send the POST directly.
    """
    authentication_classes = ()
    permission_classes = (AllowAny,)

    PAGE = ('<!doctype html><meta charset="utf-8"><meta name="viewport" '
            'content="width=device-width"><title>Dwitter emails</title>'
            '<body style="font-family: sans-serif; max-width: 30em; margin: 3em auto; '
            'padding: 0 1em">%s<p><a href="https://www.dwitter.net/">Dwitter</a></p>')

    def page(self, content, status_code=200):
        return HttpResponse(self.PAGE % content, status=status_code)

    SALT = NotificationSettings.UNSUBSCRIBE_SALT
    FIELD = 'email'
    WHAT = 'the emails about notifications on Dwitter'

    def user_id(self, request):
        return NotificationSettings.user_id_from_unsubscribe_token(
            request.query_params.get('token', ''), self.SALT)

    def get(self, request):
        if self.user_id(request) is None:
            return self.page('<p>This link is not valid.</p>', 400)
        return self.page(
            '<p>Stop %s?</p>'
            '<form method="post"><button style="font-size: 1em; padding: 0.5em 1em">'
            'Stop the emails</button></form>' % self.WHAT)

    def post(self, request):
        user_id = self.user_id(request)
        if user_id is None:
            return self.page('<p>This link is not valid.</p>', 400)
        NotificationSettings.objects.filter(user_id=user_id).update(
            **{self.FIELD: NotificationSettings.NONE})
        return self.page('<p>Done. You will get no more of these emails. '
                         'You can switch them on again in your settings.</p>')


class NewsletterUnsubscribeAPI(DigestUnsubscribeAPI):
    """ The same for the newsletter, which is switched off by itself """
    SALT = NotificationSettings.NEWSLETTER_UNSUBSCRIBE_SALT
    FIELD = 'newsletter'
    WHAT = 'the Dwitter newsletter'


class ConfirmEmailAPI(DigestUnsubscribeAPI):
    """
    The link in the email that asks whether an address belongs to the user. Like
    the unsubscribe link it works without logging in and only acts on the button
    (a POST): a program that opens the links in an email must not confirm an
    address that somebody else typed in.
    """

    def owner(self, request):
        user_id, address = NotificationSettings.from_confirm_token(
            request.query_params.get('token', ''))
        user = User.objects.filter(id=user_id, is_active=True).first() if user_id else None
        # A link for an address the account no longer has confirms nothing
        if user is None or user.email.strip().lower() != address:
            return None
        return user

    def get(self, request):
        user = self.owner(request)
        if user is None:
            return self.page('<p>This link is not valid, or too old.</p>', 400)
        return self.page(
            '<p>Send the Dwitter emails of u/%s to this email address?</p>'
            '<form method="post"><button style="font-size: 1em; padding: 0.5em 1em">'
            'Yes, this is my address</button></form>' % escape(user.username))

    def post(self, request):
        user = self.owner(request)
        if user is None:
            return self.page('<p>This link is not valid, or too old.</p>', 400)
        newest = Notification.objects.filter(recipient=user).first()
        NotificationSettings.objects.filter(user=user).update(
            confirmed_email=user.email.strip().lower(),
            # The emails are about what happens from now on
            emailed_up_to=newest.id if newest else 0, last_emailed=timezone.now())
        return self.page('<p>Confirmed. You can change how often the emails come, or '
                         'stop them, in your settings.</p>')
