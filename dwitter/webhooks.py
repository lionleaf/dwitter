from django.conf import settings
import requests


class Webhooks:
    @staticmethod
    def send_discord_message(message, webhook=None, link_previews=True):
        webhook = webhook or getattr(settings, 'DISCORD_WEBHOOK', None)
        if not webhook:
            return False  # No discord webhook set up

        post_data = {'content': message}
        if not link_previews:
            post_data['flags'] = 4  # Discord's SUPPRESS_EMBEDS

        try:
            response = requests.post(webhook, json=post_data)
            # Discord should return the success code 204
            return (response.status_code == 204)
        except Exception:
            return False  # Fail silently, webhooks will stop rather than breaking the site

    @staticmethod
    def theme_webhook():
        """
        Where a new theme of the month is announced: its own channel if
        DISCORD_THEME_WEBHOOK is set, else the channel for new dweets
        """
        return (getattr(settings, 'DISCORD_THEME_WEBHOOK', None)
                or getattr(settings, 'DISCORD_WEBHOOK', None))

    @staticmethod
    def new_dweet_notifications(dweet):
        authorname = dweet.author.username
        msg = ('[u/%s](https://www.dwitter.net/u/%s) posted new dweet ' %
               (authorname, authorname) +
               '[d/%d](https://www.dwitter.net/d/%s):\n```js\n%s\n```' %
               (dweet.id, dweet.id, dweet.code))

        Webhooks.send_discord_message(msg, link_previews=False)

    @staticmethod
    def send_mod_chat_message(message):
        if (not hasattr(settings, 'DISCORD_MOD_CHAT_WEBHOOK')):
            return False  # No discord webhook set up

        try:
            response = requests.post(settings.DISCORD_MOD_CHAT_WEBHOOK, json={
                'content': message,
            })

            # Discord should return the success code 204
            return (response.status_code == 204)
        except Exception:
            return False
