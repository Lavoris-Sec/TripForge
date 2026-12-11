from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommandScopeAllPrivateChats, CallbackQuery, MenuButtonCommands, Message, Update
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.http import Http404
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from collaboration.models import Expense, Notification, Poll, PollOption, Vote
from trips.models import BudgetMode, MemberStatus, Transport, Trip, TripMember

from . import codes, commands, delivery, linking, sender
from .bot import configure_menu, make_router, send_codes
from .models import TelegramCode, TelegramLink, TelegramLinkCode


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

    @override_settings(TELEGRAM_BOT_TOKEN="test-value", TRIPFORGE_TELEGRAM_BOT_USERNAME="tripforge_test_bot")
    def test_code_is_one_time_and_unlink_revokes_access(self):
        self.client.force_login(self.user)
        profile_url = reverse("telegram_bot:profile")
        self.assertContains(self.client.get(profile_url), "https://t.me/tripforge_test_bot?start=tripforge")
        self.assertRedirects(self.client.post(reverse("telegram_bot:code")), reverse("telegram_bot:profile"))
        code = linking.active_code(self.user)
        self.assertEqual(len(code), 24)
        self.assertNotEqual(TelegramLinkCode.objects.get().digest, code)
        profile = self.client.get(reverse("telegram_bot:profile"))
        self.assertContains(profile, f'value="/link {code}"')
        self.assertContains(profile, f"https://t.me/tripforge_test_bot?start=link_{code}")
        self.assertContains(profile, 'rel="noreferrer"')
        self.assertContains(profile, "data-copy-command")
        linking.consume_code(code, 101)
        self.assertIsNone(linking.active_code(self.user))
        with self.assertRaises(ValueError):
            linking.consume_code(code, 102)
        self.assertIn(self.trip.title, commands.trips(101))
        unlink_url = reverse("telegram_bot:unlink")
        with patch.object(sender, "_background") as background:
            # A signed-in browser alone cannot remove the recovery channel.
            self.client.post(unlink_url)
            self.assertIn(self.trip.title, commands.trips(101))
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(reverse("telegram_bot:unlink_code"))
            self.assertEqual(background.call_args.args[0], sender.deliver_code)
            self.assertContains(self.client.get(profile_url), "Код из Telegram")
            record = TelegramCode.objects.get(purpose=TelegramCode.Purpose.UNLINK)
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(unlink_url, {"code": codes.code_for(record)})
            self.assertRedirects(response, profile_url)
            self.assertIn("Telegram отвязан", background.call_args.args[2])
        with self.assertRaises(ValueError):
            commands.trips(101)

    @override_settings(TELEGRAM_BOT_TOKEN="test-value")
    def test_unlink_with_password_when_telegram_is_lost(self):
        self.user.set_password("owner-passphrase-Fjord-71")
        self.user.save()
        TelegramLink.objects.create(user=self.user, telegram_id=101)
        self.client.force_login(self.user)
        profile = self.client.get(reverse("telegram_bot:profile"))
        self.assertContains(profile, "Нет доступа к этому Telegram")
        with patch.object(sender, "_background"):
            wrong = self.client.post(reverse("telegram_bot:unlink"), {"password": "nope"}, follow=True)
            self.assertContains(wrong, "Пароль не подошёл")
            self.client.force_login(self.user)
            self.client.post(reverse("telegram_bot:unlink"), {"password": "owner-passphrase-Fjord-71"})
        self.assertFalse(TelegramLink.objects.exists())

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

    def test_poll_cards_show_my_vote_and_expense_reply_is_readable(self):
        TelegramLink.objects.create(user=self.user, telegram_id=101)
        poll = Poll.objects.create(trip=self.trip, question="Куда вечером?", ends_at=timezone.now() + timedelta(days=1))
        first = PollOption.objects.create(poll=poll, label="Театр")
        PollOption.objects.create(poll=poll, label="Кафе")
        title, cards = commands.poll_cards(101, self.trip.pk)
        self.assertEqual((title, cards[0]["mine"]), (self.trip.title, None))
        commands.vote(101, self.trip.pk, poll.pk, first.pk)
        self.assertEqual(commands.poll_cards(101, self.trip.pk)[1][0]["mine"], first.pk)
        reply = commands.expense(101, self.trip.pk, "12,5", "food", 900)
        self.assertEqual(reply, f"Записал 12,50 BYN, «Питание», в поездку «{self.trip.title}». Сумма делится только на вас.")
        self.assertIsNone(commands.greeting(555))
        self.assertEqual(commands.greeting(101), "owner")

    def test_expense_replay_keeps_one_actual_payment(self):
        TelegramLink.objects.create(user=self.user, telegram_id=101)
        commands.expense(101, self.trip.pk, "3.01", "food", 550)
        self.assertEqual(commands.expense(101, self.trip.pk, "3.01", "food", 550), "Этот расход уже обработан.")
        self.assertEqual(Expense.objects.filter(payer=self.membership).count(), 1)


class TelegramRouterTests(SimpleTestCase):
    async def test_code_delivery_uses_private_chat_and_copy_button(self):
        bot = AsyncMock(spec=Bot)
        with (
            patch("telegram_bot.bot.codes.pending_ids", return_value=["a"]),
            patch("telegram_bot.bot.codes.claim_delivery", return_value=(101, "Код: 123 456", "123456")),
            patch("telegram_bot.bot.codes.mark_sent") as mark_sent,
        ):
            await send_codes(bot)
        bot.send_message.assert_awaited_once()
        args, kwargs = bot.send_message.call_args
        self.assertEqual(args[:2], (101, "Код: 123 456"))
        self.assertEqual(kwargs["reply_markup"].inline_keyboard[0][0].copy_text.text, "123456")
        mark_sent.assert_called_once_with("a")

    async def test_unlinked_start_explains_how_to_link_and_shows_keyboard(self):
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router())
        async with Bot("123456:unit-test-only") as bot:
            with (
                patch("telegram_bot.bot.commands.greeting", return_value=None),
                patch.object(Message, "answer", new_callable=AsyncMock) as answer,
            ):
                await dispatcher.feed_update(bot, self.update("/start"))
        self.assertIn("Привязать Telegram", answer.call_args.args[0])
        self.assertEqual(answer.call_args.kwargs["reply_markup"].keyboard[0][0].text, "Мои поездки")

    @staticmethod
    def update(text, update_id=1, message_id=1):
        return Update.model_validate({"update_id": update_id, "message": {
            "message_id": message_id, "date": 1700000000, "text": text,
            "chat": {"id": 101, "type": "private"}, "from": {"id": 101, "is_bot": False, "first_name": "Test"},
        }})

    async def test_expense_is_asked_step_by_step(self):
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router())
        async with Bot("123456:unit-test-only") as bot:
            with (
                patch("telegram_bot.bot.commands.trip_choices", return_value=[(42, "Выходные")]),
                patch("telegram_bot.bot.commands.expense", return_value="Записал.") as expense,
                patch.object(Message, "answer", new_callable=AsyncMock) as answer,
                patch.object(CallbackQuery, "answer", new_callable=AsyncMock),
            ):
                await dispatcher.feed_update(bot, self.update("Добавить расход"))
                self.assertIn("Сколько потратили", answer.call_args.args[0])
                await dispatcher.feed_update(bot, self.update("сорок", 2, 2))
                self.assertIn("Не понял сумму", answer.call_args.args[0])
                await dispatcher.feed_update(bot, self.update("42,50", 3, 3))
                buttons = answer.call_args.kwargs["reply_markup"].inline_keyboard
                self.assertEqual(buttons[2][0].text, "Питание")
                callback = {"id": "c", "from": {"id": 101, "is_bot": False, "first_name": "Test"},
                            "chat_instance": "private", "data": buttons[2][0].callback_data,
                            "message": {"message_id": 4, "date": 1700000000, "text": "На что потратили?",
                                        "chat": {"id": 101, "type": "private"}}}
                await dispatcher.feed_update(bot, Update.model_validate({"update_id": 4, "callback_query": callback}))
        expense.assert_called_once_with(101, 42, "42,50", "food", 3)
        self.assertEqual(answer.call_args.args[0], "Записал.")

    async def test_vote_buttons_cast_vote_and_refresh_card(self):
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router())
        user = {"id": 101, "is_bot": False, "first_name": "Test"}
        callback = {"id": "c", "from": user, "chat_instance": "private", "data": "vote:42:7:3",
                    "message": {"message_id": 4, "date": 1700000000, "text": "Куда?", "chat": {"id": 101, "type": "private"}}}
        card = {"id": 7, "question": "Куда?", "ends_at": timezone.now(), "options": [(3, "Театр")], "mine": 3}
        async with Bot("123456:unit-test-only") as bot:
            with (
                patch("telegram_bot.bot.commands.vote", return_value="Голос учтён.") as vote,
                patch("telegram_bot.bot.commands.poll_cards", return_value=("Выходные", [card])),
                patch.object(Message, "answer", new_callable=AsyncMock) as answer,
                patch.object(CallbackQuery, "answer", new_callable=AsyncMock) as acknowledge,
            ):
                await dispatcher.feed_update(bot, Update.model_validate({"update_id": 1, "callback_query": callback}))
        vote.assert_called_once_with(101, 42, 7, 3)
        acknowledge.assert_awaited_once_with("Голос учтён.", show_alert=False)
        self.assertEqual(answer.call_args.kwargs["reply_markup"].inline_keyboard[0][0].text, "✓ Театр")

    async def test_configure_private_chat_menu(self):
        bot = AsyncMock(spec=Bot)
        await configure_menu(bot)
        bot.set_my_commands.assert_awaited_once()
        args, kwargs = bot.set_my_commands.call_args
        self.assertEqual([command.command for command in args[0]],
                         ["start", "trips", "plan", "polls", "vote", "expense", "help"])
        self.assertIsInstance(kwargs["scope"], BotCommandScopeAllPrivateChats)
        bot.set_chat_menu_button.assert_awaited_once_with(menu_button=MenuButtonCommands())

    async def test_start_payload_uses_existing_linking_service(self):
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router())
        code = "ab" * 12
        event = Update.model_validate({
            "update_id": 1,
            "message": {
                "message_id": 1, "date": 1700000000, "text": f"/start link_{code}",
                "chat": {"id": 101, "type": "private"},
                "from": {"id": 101, "is_bot": False, "first_name": "Test"},
            },
        })
        async with Bot("123456:unit-test-only") as bot:
            with (
                patch("telegram_bot.bot.linking.consume_code") as consume,
                patch.object(Message, "answer", new_callable=AsyncMock) as answer,
            ):
                await dispatcher.feed_update(bot, event)
                consume.assert_called_once_with(code, 101)
                self.assertIn("Telegram привязан", answer.call_args.args[0])

    async def test_plan_menu_can_select_trip_and_rechecks_access(self):
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router())
        user = {"id": 101, "is_bot": False, "first_name": "Test"}
        message = {
            "message_id": 1, "date": 1700000000, "text": "/plan",
            "chat": {"id": 101, "type": "private"}, "from": user,
        }
        async with Bot("123456:unit-test-only") as bot:
            with (
                patch("telegram_bot.bot.commands.trip_choices", return_value=[(42, "Выходные")]) as choices,
                patch("telegram_bot.bot.commands.plan", side_effect=Http404) as plan,
                patch.object(Message, "answer", new_callable=AsyncMock) as answer,
                patch.object(CallbackQuery, "answer", new_callable=AsyncMock) as acknowledge,
            ):
                await dispatcher.feed_update(bot, Update.model_validate({"update_id": 1, "message": message}))
                choices.assert_called_once_with(101)
                keyboard = answer.call_args.kwargs["reply_markup"]
                data = keyboard.inline_keyboard[0][0].callback_data
                self.assertEqual(data, "trip:plan:42")
                callback = {"id": "test", "from": user, "chat_instance": "private", "message": message, "data": data}
                await dispatcher.feed_update(bot, Update.model_validate({"update_id": 2, "callback_query": callback}))
                acknowledge.assert_awaited_once()
                plan.assert_called_once_with(101, 42)
                answer.assert_awaited_with("Ресурс недоступен.")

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
            with (
                patch.object(Message, "answer", new_callable=AsyncMock) as answer,
                patch("telegram_bot.bot.commands.greeting", return_value=None),
            ):
                await dispatcher.feed_update(bot, Update.model_validate(values))
                answer.assert_not_called()
                values["message"]["chat"] = {"id": 101, "type": "private"}
                await dispatcher.feed_update(bot, Update.model_validate(values))
                answer.assert_awaited_once()
