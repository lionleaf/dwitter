import re
from django.conf import settings
from django.contrib.auth.models import User
from django.core.cache import caches
from django.test import TestCase, override_settings
from django.utils import timezone
from dwitter.models import Dweet


def linked_hosts(response):
    """ The hosts that the links, forms, scripts and iframes of a page point to """
    urls = re.findall(r'(?:href|src|action)=["\']?([^"\' >]+)', response.content.decode())
    return {re.sub(r'^(?:https?:)?//([^/]+).*', r'\1', url)
            for url in urls if re.match(r'^(?:https?:)?//', url)}


PARENT = settings.PARENT_HOST
WWW = 'www.' + PARENT
LEGACY = 'legacy.' + PARENT
DWEET = 'dweet.' + PARENT


@override_settings(ALLOWED_HOSTS=['*'], LOGIN_URL='/accounts/login/')
class HostsTestCase(TestCase):
    """ The site is served on the www host and on the legacy host """

    def setUp(self):
        for each in caches.all():
            each.clear()
        user = User.objects.create_user('bob', password='hunter2')
        Dweet.objects.create(id=1, code='x.fillRect(0,0,9,9)', posted=timezone.now(), author=user)

    def get(self, path, host):
        return self.client.get(path, HTTP_HOST=host)

    def test_pages_are_served_on_both_hosts(self):
        for host in (WWW, LEGACY):
            for path in ('/', '/new', '/about', '/accounts/login/', '/d/1', '/u/bob'):
                self.assertEqual(self.get(path, host).status_code, 200, host + path)

    def test_pages_link_to_the_host_they_are_on(self):
        # Links are relative: an absolute link would always go to the default host
        for host in (WWW, LEGACY):
            for path in ('/', '/about', '/accounts/login/', '/d/1', '/u/bob'):
                hosts = linked_hosts(self.get(path, host))
                self.assertEqual(hosts & {PARENT, WWW, LEGACY}, set(), host + path)

    def test_dweets_are_framed_from_the_dweet_host(self):
        for host in (WWW, LEGACY):
            response = self.get('/d/1', host)
            self.assertContains(response, '//%s/id/1?code=' % DWEET)

    def test_login_redirect_stays_on_the_host(self):
        response = self.get('/dweet', LEGACY)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response['Location'].startswith('/accounts/login/?next='))

    def test_dweet_iframe_takes_messages_from_both_hosts(self):
        response = self.get('/id/1', DWEET)
        self.assertContains(response, 'origin !== "https://www.dwitter.net"')
        self.assertContains(response, 'origin !== "https://legacy.dwitter.net"')
