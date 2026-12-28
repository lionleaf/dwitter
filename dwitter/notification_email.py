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
            'You asked to get your Dwitter notifications by email. To confirm that',
            'this is your address, open this link and press the button:',
            '',
            NotificationSettings.confirm_url(user),
            '',
            'The link works for %d days. If this was not you, ignore this email:' % (
                NotificationSettings.CONFIRM_DAYS),
            'no notifications are sent to an address that is not confirmed.',
        ]),
        to=[user.email],
    )
