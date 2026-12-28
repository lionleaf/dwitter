import re
from django.contrib.staticfiles import finders
from django.core.cache import caches
from django.test import TransactionTestCase, Client
from django.contrib.auth.models import User
from dwitter.models import Dweet
from django.utils import timezone


def assertResponse(self, response=None, status_code=None, templates=None):
    self.assertEqual(response.status_code, status_code)
    self.assertEqual([template.name for template in response.templates],
                     templates)


class DweetTestCase(TransactionTestCase):
    def setUp(self):
        # The dweet views are cached, and cached responses have no templates
        for each in caches.all():
            each.clear()
        self.client = Client(HTTP_HOST='dweet.localhost:8000')
        self.user = User.objects.create(username="user", password="")
        self.dweet = Dweet.objects.create(id=1,
                                          code="dweet code",
                                          posted=timezone.now(),
                                          author=self.user)

    def test_fullscreen_dweet_returns_404_if_dweet_does_not_exist(self):
        response = self.client.get('/id/2')
        assertResponse(self,
                       response=response,
                       status_code=404,
                       templates=['404_dweet.html'])

    def test_fullscreen_dweet_returns_dweet_with_correct_code(self):
        response = self.client.get('/id/1')
        assertResponse(self,
                       response=response,
                       status_code=200,
                       templates=['dweet/dweet.html'])

    def test_blank_dweet_renders_with_correct_template(self):
        response = self.client.get('/blank')
        assertResponse(self,
                       response=response,
                       status_code=200,
                       templates=['dweet/dweet.html'])

    def test_dweet_iframe_pages_can_be_framed(self):
        # These are shown in iframes on www (a different origin), so they
        # must never send X-Frame-Options
        for url in ('/id/1', '/blank'):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('X-Frame-Options', response.headers)

    def test_gif_worker_named_in_the_page_exists(self):
        # The page loads the GIF encoder only when a recording starts, so a
        # wrong path would go unnoticed until somebody records
        page = self.client.get('/id/1').content.decode()
        path = re.search(r"new Worker\('/static/([^'?]+)", page).group(1)
        self.assertIsNotNone(finders.find(path))


class FramingTestCase(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create(username="user", password="")
        self.dweet = Dweet.objects.create(id=1,
                                          code="dweet code",
                                          posted=timezone.now(),
                                          author=self.user)

    def test_embed_page_can_be_framed_by_other_sites(self):
        response = self.client.get('/e/1')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('X-Frame-Options', response.headers)

    def test_regular_pages_can_only_be_framed_by_same_origin(self):
        for url in ('/', '/d/1'):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers['X-Frame-Options'], 'SAMEORIGIN')
