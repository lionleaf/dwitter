from django.conf import settings
import requests


class Webhooks:
    @staticmethod
    def post(webhook, message):
        """ The one place that talks to Discord, so no message gets link previews """
        if not webhook:
            return False  # No discord webhook set up

        # 4 is Discord's SUPPRESS_EMBEDS: links stay links, without preview cards
        post_data = {'content': message, 'flags': 4}

        try:
            response = requests.post(webhook, json=post_data)
            # Discord should return the success code 204
            return (response.status_code == 204)
        except Exception:
            return False  # Fail silently, webhooks will stop rather than breaking the site

    @staticmethod
    def send_discord_message(message, webhook=None):
        return Webhooks.post(webhook or getattr(settings, 'DISCORD_WEBHOOK', None), message)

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

        Webhooks.send_discord_message(msg)

    @staticmethod
    def send_mod_chat_message(message):
        return Webhooks.post(getattr(settings, 'DISCORD_MOD_CHAT_WEBHOOK', None), message)
