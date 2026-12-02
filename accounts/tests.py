from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse


@override_settings(SECURE_SSL_REDIRECT=False)
class AccountFlowTests(TestCase):
    password = "test-passphrase-Arctic-639"

    def test_registration_login_and_logout(self):
        registration = self.client.post(reverse("accounts:register"), {
            "username": "traveler", "password1": self.password, "password2": self.password,
        })
        self.assertRedirects(registration, reverse("accounts:login"))
        user = get_user_model().objects.get(username="traveler")
        self.assertTrue(user.check_password(self.password))

        login = self.client.post(reverse("accounts:login"), {
            "username": user.username, "password": self.password,
        })
        self.assertRedirects(login, reverse("accounts:profile"))
        self.assertContains(self.client.get(reverse("accounts:profile")), user.username)

        self.assertEqual(self.client.get(reverse("accounts:logout")).status_code, 405)
        logout = self.client.post(reverse("accounts:logout"))
        self.assertRedirects(logout, reverse("core:home"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_profile_requires_session(self):
        self.assertRedirects(
            self.client.get(reverse("accounts:profile")),
            f"{reverse('accounts:login')}?next={reverse('accounts:profile')}",
        )

    def test_invalid_registration_does_not_create_user(self):
        response = self.client.post(reverse("accounts:register"), {
            "username": "traveler", "password1": self.password, "password2": "different",
        })
        error, = response.context["form"].errors.as_data()["password2"]
        self.assertEqual(error.code, "password_mismatch")
        self.assertFalse(get_user_model().objects.filter(username="traveler").exists())

    def test_forms_require_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        for action in ("register", "login", "logout"):
            with self.subTest(action=action):
                self.assertEqual(client.post(reverse(f"accounts:{action}")).status_code, 403)
