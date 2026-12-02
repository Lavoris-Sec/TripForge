from django.test import SimpleTestCase, override_settings
from django.urls import reverse


class HomeTests(SimpleTestCase):
    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_home_displays_registration(self):
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, reverse("accounts:register"))
        self.assertTemplateUsed(response, "base.html")

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_http_redirects_when_https_required(self):
        self.assertRedirects(
            self.client.get(reverse("core:home")), "https://testserver/", status_code=301,
        )
