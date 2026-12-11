import re
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from telegram_bot import codes, sender
from telegram_bot.models import TelegramCode, TelegramLink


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
        for action in ("register", "login", "logout", "password_reset", "password_reset_confirm",
                       "password_reset_resend"):
            with self.subTest(action=action):
                self.assertEqual(client.post(reverse(f"accounts:{action}")).status_code, 403)


@override_settings(SECURE_SSL_REDIRECT=False, TELEGRAM_BOT_TOKEN="test-value",
                   TRIPFORGE_TELEGRAM_BOT_USERNAME="tripforge_test_bot")
@patch.object(sender, "_background")
class TelegramPasswordResetTests(TestCase):
    new_password = "new-passphrase-Glacier-852"

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="traveler", password="old-passphrase-300")
        self.link = TelegramLink.objects.create(user=self.user, telegram_id=101)
        self.request_url = reverse("accounts:password_reset")
        self.confirm_url = reverse("accounts:password_reset_confirm")

    def ask_code(self, client=None, username=None):
        with self.captureOnCommitCallbacks(execute=True):
            response = (client or self.client).post(self.request_url, {"username": username or self.user.username})
        return response

    def latest_code(self):
        record = TelegramCode.objects.filter(link=self.link).order_by("-created_at").first()
        return codes.code_for(record) if record else None

    def submit_reset(self, code, client=None, password=None):
        password = password or self.new_password
        with self.captureOnCommitCallbacks(execute=True):
            return (client or self.client).post(self.confirm_url, {
                "code": code, "new_password1": password, "new_password2": password,
            })

    def test_six_digit_code_resets_password_once_and_notifies_chat(self, background):
        self.assertContains(self.client.get(reverse("accounts:login")), "Забыли пароль?")
        self.assertRedirects(self.ask_code(), self.confirm_url)
        background.assert_called_once()
        self.assertEqual(background.call_args.args[0], sender.deliver_code)
        code = self.latest_code()
        self.assertRegex(code, r"^[0-9]{6}$")
        page = self.client.get(self.confirm_url)
        self.assertContains(page, "https://t.me/tripforge_test_bot")
        self.assertContains(page, 'inputmode="numeric"')
        wrong = "000000" if code != "000000" else "111111"
        self.assertContains(self.submit_reset(wrong), "Осталось попыток: 4")
        background.reset_mock()
        # People copy codes with the space from the message.
        self.assertRedirects(self.submit_reset(f"{code[:3]} {code[3:]}"), reverse("accounts:login"))
        self.assertEqual(background.call_args.args[0], sender.send_message)
        self.assertIn("Пароль TripForge изменён", background.call_args.args[2])
        self.assertTrue(self.client.login(username=self.user.username, password=self.new_password))
        second = Client()
        second.post(self.request_url, {"username": self.user.username})
        self.assertContains(self.submit_reset(code, second, "another-passphrase-Tundra-4"), "уже использован")

    def test_unlinked_and_unknown_users_see_the_same_page(self, background):
        unlinked = get_user_model().objects.create_user(username="unlinked", password="some-other-password")
        pages = [self.client_for(name) for name in (self.user.username, "unknown", unlinked.username)]
        texts = {re.sub(r'name="csrfmiddlewaretoken" value="[^"]+"', "", page.content.decode()).replace(name, "")
                 for page, name in zip(pages, (self.user.username, "unknown", unlinked.username))}
        self.assertEqual(len(texts), 1)
        self.assertContains(pages[0], "Если к аккаунту")
        self.assertEqual(TelegramCode.objects.count(), 1)
        self.assertEqual(background.call_count, 1)

    def client_for(self, username):
        client = Client()
        self.ask_code(client, username)
        return client.get(self.confirm_url)

    def test_wrong_attempts_burn_the_code(self, background):
        self.ask_code()
        code = self.latest_code()
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(codes.MAX_ATTEMPTS - 1):
            self.submit_reset(wrong)
        self.assertContains(self.submit_reset(wrong), "Слишком много неверных попыток")
        self.assertContains(self.submit_reset(code), "Слишком много неверных попыток")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("old-passphrase-300"))

    def test_weak_password_does_not_spend_an_attempt(self, background):
        self.ask_code()
        self.submit_reset(self.latest_code(), password="123")
        self.assertEqual(TelegramCode.objects.get().attempts, 0)
        self.assertIsNone(TelegramCode.objects.get().used_at)

    def test_resend_waits_a_minute_and_replaces_the_old_code(self, background):
        self.ask_code()
        first = self.latest_code()
        with self.captureOnCommitCallbacks(execute=True):
            resent = self.client.post(reverse("accounts:password_reset_resend"), follow=True)
        self.assertContains(resent, "не чаще раза в минуту")
        self.assertEqual(TelegramCode.objects.count(), 1)
        TelegramCode.objects.update(created_at=timezone.now() - timedelta(seconds=61))
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("accounts:password_reset_resend"))
        self.assertEqual(TelegramCode.objects.count(), 2)
        second = self.latest_code()
        if first != second:
            self.assertContains(self.submit_reset(first), "Код не подошёл")
        self.assertRedirects(self.submit_reset(second), reverse("accounts:login"))

    def test_expired_code_and_relinking_invalidate_codes(self, background):
        self.ask_code()
        code = self.latest_code()
        TelegramCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertContains(self.submit_reset(code), "Срок кода истёк")
        TelegramCode.objects.update(expires_at=timezone.now() + timedelta(minutes=5))
        self.link.delete()
        self.link = TelegramLink.objects.create(user=self.user, telegram_id=101)
        self.assertContains(self.submit_reset(code), "Срок кода истёк")
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("old-passphrase-300"))

    def test_inactive_account_gets_no_code(self, background):
        self.user.is_active = False
        self.user.save(update_fields=["is_active"])
        self.ask_code()
        self.assertFalse(TelegramCode.objects.exists())

    def test_site_sends_code_and_bot_only_picks_up_failures(self, background):
        self.ask_code()
        record = TelegramCode.objects.get()
        with patch.object(sender, "send_message", return_value=False) as send:
            sender.deliver_code(record.pk)
        chat_id, text = send.call_args.args
        self.assertEqual(chat_id, 101)
        self.assertIn(codes.pretty(codes.code_for(record)), text)
        self.assertEqual(send.call_args.kwargs["copy"], codes.code_for(record))
        # Failed send: the bot retries after a pause, not immediately.
        self.assertEqual(codes.pending_ids(), [])
        TelegramCode.objects.update(send_attempted_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(codes.pending_ids(), [record.pk])
        with patch.object(sender, "send_message", return_value=True):
            sender.deliver_code(record.pk)
        TelegramCode.objects.update(send_attempted_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(codes.pending_ids(), [])


@override_settings(SECURE_SSL_REDIRECT=False, TELEGRAM_BOT_TOKEN="")
class DisabledTelegramResetTests(TestCase):
    def test_page_says_reset_is_unavailable(self):
        self.assertContains(self.client.get(reverse("accounts:password_reset")), "бот на сайте выключен")
