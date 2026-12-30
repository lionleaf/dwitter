from django.core.mail import EmailMessage

from dwitter.models import NotificationSettings

# The notifications spelled out in one email; the rest are counted
MAX_LISTED = 20
TEXT_LENGTH = 140


def message(user, notifications, count):
    """
    The email that tells the user of these notifications, newest first, ready to
    send. count is how many there are in all, when not all of them are listed.
    """
    how_often = NotificationSettings.objects.get(user=user).email
    instantly = how_often == NotificationSettings.INSTANTLY
    lines = ['Hi u/%s,' % user.username, '']
    if not instantly:
        lines += ['New on Dwitter since the last email:', '']
    for notification in notifications[:MAX_LISTED]:
        line = '- ' + notification.sentence()
        if notification.comment:
            text = ' '.join(notification.comment.text.split())
            if len(text) > TEXT_LENGTH:
                text = text[:TEXT_LENGTH] + '...'
            line += ': "%s"' % text
        lines += [line, '  ' + notification.url(), '']
    if count > MAX_LISTED:
        lines += ['...and %d more.' % (count - MAX_LISTED), '']
    if instantly:
        lines += [
            'There will be no further email about this dweet until you have seen',
            'its notifications behind the bell on https://www.dwitter.net/',
        ]
        subject = notifications[0].sentence()
    else:
        lines += ['See them all behind the bell on https://www.dwitter.net/']
        subject = '%d new notification%s on Dwitter' % (count, '' if count == 1 else 's')
    unsubscribe = NotificationSettings.unsubscribe_url(user)
    lines += [
        '',
        '--',
        'You get this email because you chose to get notifications by email (%s)' % how_often,
        'in your Dwitter settings: https://www.dwitter.net/u/%s/settings' % user.username,
        'Stop these emails: ' + unsubscribe,
    ]
    return EmailMessage(
        subject=subject,
        body='\n'.join(lines),
        to=[user.email],
        headers={
            'List-Unsubscribe': '<%s>' % unsubscribe,
            'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click',
        },
    )


def confirmation(user):
    """ The email that asks the user whether this address is theirs """
    return EmailMessage(
        subject='Is this your email address on Dwitter?',
        body='\n'.join([
            'Hi u/%s,' % user.username,
            '',
            'You asked to get emails from Dwitter. To confirm that',
            'this is your address, open this link and press the button:',
            '',
            NotificationSettings.confirm_url(user),
            '',
            'The link works for %d days. If this was not you, ignore this email:' % (
                NotificationSettings.CONFIRM_DAYS),
            'nothing more is sent to an address that is not confirmed.',
        ]),
        to=[user.email],
    )


def newsletter(user, how_often, dweets):
    """
    The email with the top new dweets of the period, best first. A dweet is a
    line with its awesomes, its author and the start of the author's own first
    comment, which is what serves as its title.
    """
    period = {NotificationSettings.DAILY: 'day', NotificationSettings.WEEKLY: 'week',
              NotificationSettings.MONTHLY: 'month'}[how_often]
    lines = ['Hi u/%s,' % user.username, '',
             'The top new dweets of the last %s:' % period, '']
    for number, dweet in enumerate(dweets, 1):
        line = '%d. d/%s by u/%s, %d awesome%s' % (
            number, dweet.id, dweet.author.username, dweet.awesome_count,
            '' if dweet.awesome_count == 1 else 's')
        lines.append(line)
        if dweet.title:
            lines.append('   "%s"' % dweet.title)
        lines += ['   https://www.dwitter.net/d/%s' % dweet.id, '']
    unsubscribe = NotificationSettings.newsletter_unsubscribe_url(user)
    lines += [
        '--',
        'You get this email because you chose the %s newsletter' % how_often,
        'in your Dwitter settings: https://www.dwitter.net/u/%s/settings' % user.username,
        'Stop the newsletter: ' + unsubscribe,
    ]
    return EmailMessage(
        subject='The top new dweets of the last %s' % period,
        body='\n'.join(lines),
        to=[user.email],
        headers={
            'List-Unsubscribe': '<%s>' % unsubscribe,
            'List-Unsubscribe-Post': 'List-Unsubscribe=One-Click',
        },
    )
