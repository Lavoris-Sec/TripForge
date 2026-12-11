from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from telegram_bot.models import TelegramLink
from telegram_bot.password_reset import claim_reset, pending_ids, reset_token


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
        for action in ("register", "login", "logout", "password_reset", "password_reset_confirm"):
            with self.subTest(action=action):
                self.assertEqual(client.post(reverse(f"accounts:{action}")).status_code, 403)


@override_settings(SECURE_SSL_REDIRECT=False, TELEGRAM_BOT_TOKEN="test-value")
class TelegramPasswordResetTests(TestCase):
    new_password = "new-passphrase-Glacier-852"

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="traveler", password="old-passphrase-300")
        self.link = TelegramLink.objects.create(user=self.user, telegram_id=101)
        self.request_url = reverse("accounts:password_reset")
        self.confirm_url = reverse("accounts:password_reset_confirm")

    def submit_reset(self, code, client=None, password=None):
        password = password or self.new_password
        return (client or self.client).post(self.confirm_url, {
            "code": code, "new_password1": password, "new_password2": password,
        })

    def test_queued_code_resets_password_only_once(self):
        self.assertContains(self.client.get(reverse("accounts:login")), "Забыли пароль?")
        self.assertRedirects(self.client.post(self.request_url, {"username": self.user.username}), self.confirm_url)
        self.assertEqual(pending_ids(), [self.link.pk])
        telegram_id, code = claim_reset(self.link.pk)
        self.assertEqual(telegram_id, self.link.telegram_id)
        self.assertIsNone(claim_reset(self.link.pk))
        self.assertContains(self.submit_reset("wrong-code"), "Код недействителен")
        second_browser = Client()
        second_browser.post(self.request_url, {"username": self.user.username})
        self.assertEqual(pending_ids(), [])
        self.assertRedirects(self.submit_reset(code), reverse("accounts:login"))
        self.assertContains(self.submit_reset(code, second_browser), "Код недействителен")
        self.assertTrue(self.client.login(username=self.user.username, password=self.new_password))

    def test_unlinked_and_unknown_user_receive_same_message(self):
        unlinked = get_user_model().objects.create_user(username="unlinked", password="some-other-password")
        linked, missing, without_telegram = (
            self.client.post(self.request_url, {"username": name}, follow=True)
            for name in (self.user.username, "unknown", unlinked.username)
        )
        for response in (linked, missing, without_telegram):
            self.assertContains(response, "Без ранее привязанного Telegram сброс пароля недоступен.")
            self.assertTrue(response.has_header("Cache-Control"))
        self.assertEqual(pending_ids(), [self.link.pk])

    def test_old_code_expires_and_cannot_survive_relinking(self):
        self.client.post(self.request_url, {"username": self.user.username})
        with patch.object(reset_token, "_now", return_value=reset_token._now() - timedelta(minutes=16)):
            _, expired = claim_reset(self.link.pk)
        self.assertContains(self.submit_reset(expired), "Код недействителен")
        code = reset_token.make_token(self.link)
        self.link.delete()
        TelegramLink.objects.create(user=self.user, telegram_id=101)
        self.assertContains(self.submit_reset(code), "Код недействителен")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("old-passphrase-300"))

    def test_expired_delivery_and_inactive_accounts(self):
        self.client.post(self.request_url, {"username": self.user.username})
        TelegramLink.objects.filter(pk=self.link.pk).update(password_reset_requested_at=timezone.now() - timedelta(minutes=16))
        self.assertEqual(pending_ids(), [])
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.client.post(self.request_url, {"username": self.user.username})
        self.assertEqual(pending_ids(), [])
        self.assertContains(self.submit_reset(reset_token.make_token(self.link)), "Код недействителен")
