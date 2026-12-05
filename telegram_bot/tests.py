from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Dispatcher
from aiogram.types import Message, Update
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.http import Http404
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from collaboration.models import Expense, Notification, Poll, PollOption, Vote
from trips.models import BudgetMode, MemberStatus, Transport, Trip, TripMember

from . import commands, delivery, linking
from .bot import make_router
from .models import TelegramLink, TelegramLinkCode


@override_settings(SECURE_SSL_REDIRECT=False)
class TelegramTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(username="owner")
        cls.trip = Trip.objects.create(
            title="Выходные", origin="Гродно", destination="Брест",
            start_date=date(2027, 1, 2), end_date=date(2027, 1, 4), planned_guests=3,
            budget_mode=BudgetMode.TOTAL, budget=Decimal("700"), housing_budget=Decimal("400"),
            transport=Transport.CAR,
        )
        cls.membership = TripMember.objects.create(trip=cls.trip, user=cls.user)

    @override_settings(TELEGRAM_BOT_TOKEN="test-value")
    def test_code_is_one_time_and_unlink_revokes_access(self):
        self.client.force_login(self.user)
        self.assertRedirects(self.client.post(reverse("telegram_bot:code")), reverse("telegram_bot:profile"))
        code = linking.active_code(self.user)
        self.assertEqual(len(code), 24)
        self.assertNotEqual(TelegramLinkCode.objects.get().digest, code)
        profile = self.client.get(reverse("telegram_bot:profile"))
        self.assertContains(profile, f'value="/link {code}"')
        self.assertContains(profile, "data-copy-command")
        linking.consume_code(code, 101)
        self.assertIsNone(linking.active_code(self.user))
        with self.assertRaises(ValueError):
            linking.consume_code(code, 102)
        self.assertIn(self.trip.title, commands.trips(101))
        self.assertRedirects(self.client.post(reverse("telegram_bot:unlink")), reverse("telegram_bot:profile"))
        with self.assertRaises(ValueError):
            commands.trips(101)

    def test_expired_code_rejected(self):
        linking.issue_code(self.user)
        code = linking.active_code(self.user)
        TelegramLinkCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        with self.assertRaises(ValueError):
            linking.consume_code(code, 101)
        self.assertFalse(TelegramLink.objects.exists())

    def test_bot_accepts_issued_code_under_a_different_process_key(self):
        linking.issue_code(self.user)
        code = linking.active_code(self.user)
        with override_settings(SECRET_KEY="test-bot-process-key"):
            linking.consume_code(code, 101)
        self.assertTrue(TelegramLink.objects.filter(user=self.user, telegram_id=101).exists())

    def test_commands_and_delivery_respect_revoked_membership(self):
        TelegramLink.objects.create(user=self.user, telegram_id=101)
        notification = Notification.objects.create(member=self.membership, text="План обновлён.")
        self.assertEqual(delivery.pending_ids(), [notification.pk])
        self.assertEqual(delivery.prepare(notification.pk), (101, "План обновлён."))
        self.assertIsNone(delivery.prepare(notification.pk))
        delivery.mark_sent(notification.pk)
        commands.expense(101, self.trip.pk, "3,01", "food")
        self.assertEqual(Expense.objects.get().amount, Decimal("3.01"))
        self.membership.status = MemberStatus.REVOKED
        self.membership.save(update_fields=["status"])
        Notification.objects.create(member=self.membership, text="План обновлён.")
        self.assertEqual(delivery.pending_ids(), [])
        with self.assertRaises(Http404):
            commands.plan(101, self.trip.pk)
        with self.assertRaises(Http404):
            commands.expense(101, self.trip.pk, "3,01", "food")

    def test_plan_polls_and_vote_for_linked_member(self):
        TelegramLink.objects.create(user=self.user, telegram_id=101)
        poll = Poll.objects.create(trip=self.trip, question="Выбрать музей?", ends_at=timezone.now() + timedelta(days=1))
        option = PollOption.objects.create(poll=poll, label="Да")
        self.assertIn(self.trip.title, commands.plan(101, self.trip.pk))
        self.assertIn(poll.question, commands.polls(101, self.trip.pk))
        self.assertEqual(commands.vote(101, self.trip.pk, poll.pk, option.pk), "Голос учтён.")
        self.assertTrue(Vote.objects.filter(poll=poll, option=option, member=self.membership).exists())
        self.membership.status = MemberStatus.REVOKED
        self.membership.save(update_fields=["status"])
        with self.assertRaises(Http404):
            commands.polls(101, self.trip.pk)
        with self.assertRaises(Http404):
            commands.vote(101, self.trip.pk, poll.pk, option.pk)

    def test_expense_replay_keeps_one_actual_payment(self):
        TelegramLink.objects.create(user=self.user, telegram_id=101)
        commands.expense(101, self.trip.pk, "3.01", "food", 550)
        self.assertEqual(commands.expense(101, self.trip.pk, "3.01", "food", 550), "Этот расход уже обработан.")
        self.assertEqual(Expense.objects.filter(payer=self.membership).count(), 1)


class TelegramRouterTests(SimpleTestCase):
    @override_settings(TELEGRAM_BOT_TOKEN="")
    def test_disabled_command(self):
        with self.assertRaisesMessage(CommandError, "Бот отключён"):
            call_command("run_tripforge_bot")

    async def test_group_messages_never_trigger_trip_handlers(self):
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router())
        values = {
            "update_id": 1,
            "message": {
                "message_id": 1, "date": 1700000000, "text": "/start",
                "chat": {"id": -123, "type": "group"},
                "from": {"id": 101, "is_bot": False, "first_name": "Test"},
            },
        }
        async with Bot("123456:unit-test-only") as bot:
            with patch.object(Message, "answer", new_callable=AsyncMock) as answer:
                await dispatcher.feed_update(bot, Update.model_validate(values))
                answer.assert_not_called()
                values["message"]["chat"] = {"id": 101, "type": "private"}
                await dispatcher.feed_update(bot, Update.model_validate(values))
                answer.assert_awaited_once()
