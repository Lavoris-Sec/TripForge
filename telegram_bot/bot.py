"""Aiogram routing. Trip information is available only in private chats."""

import asyncio
import logging
import re

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    BotCommand, BotCommandScopeAllPrivateChats, CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup,
    MenuButtonCommands, Message,
)
from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.http import Http404

from . import commands, delivery, linking, password_reset

logger = logging.getLogger(__name__)

HELP = (
    "TripForge\n"
    "/link код — привязка из профиля\n"
    "/trips — список поездок\n"
    "/plan номер_поездки — план\n"
    "/polls номер_поездки — открытые голосования\n"
    "/vote поездка голосование вариант — подать голос\n"
    "/expense поездка сумма категория — разделить оплату между активными участниками.\n"
    "Категории расходов: housing, transport, food, activities, other."
)
IDENTIFIER = re.compile(r"[1-9][0-9]{0,17}")
TRIP_CALLBACK = re.compile(r"trip:(plan|polls):([1-9][0-9]{0,17})")
MENU_COMMANDS = (
    ("start", "Начать работу"),
    ("trips", "Мои поездки"),
    ("plan", "Открыть план поездки"),
    ("polls", "Открыть голосования"),
    ("vote", "Проголосовать"),
    ("expense", "Добавить расход"),
    ("help", "Помощь"),
)


async def respond(reply, telegram_id, operation, *args):
    try:
        answer = await sync_to_async(commands.db_call)(operation, telegram_id, *args)
    except Http404:
        answer = "Ресурс недоступен."
    except ValidationError:
        answer = "Проверьте параметры команды."
    except ValueError as error:
        answer = str(error)
    await reply(answer[:4000])


async def link_account(message, code):
    try:
        await sync_to_async(commands.db_call)(linking.consume_code, code, message.from_user.id)
    except ValueError as error:
        await message.answer(str(error))
    else:
        await message.answer("Telegram привязан. Откройте «Мои поездки» в меню команд.")


async def choose_trip(message, action):
    try:
        trips = await sync_to_async(commands.db_call)(commands.trip_choices, message.from_user.id)
    except ValueError as error:
        await message.answer(str(error))
        return
    if not trips:
        await message.answer("У вас пока нет поездок.")
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{trip_id} · {title[:45]}", callback_data=f"trip:{action}:{trip_id}")]
        for trip_id, title in trips
    ])
    await message.answer("Выберите поездку:", reply_markup=keyboard)


async def configure_menu(bot):
    await bot.set_my_commands(
        [BotCommand(command=command, description=label) for command, label in MENU_COMMANDS],
        scope=BotCommandScopeAllPrivateChats(),
    )
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())


def _identifiers(command, count):
    parts = (command.args or "").split()
    if len(parts) != count or any(not IDENTIFIER.fullmatch(part) for part in parts):
        return None
    return [int(part) for part in parts]


def make_router():
    router = Router()
    router.message.filter(F.chat.type == ChatType.PRIVATE, F.from_user)

    @router.message(Command("start", "help"))
    async def start(message: Message, command: CommandObject):
        payload = (command.args or "").strip()
        if command.command == "start" and re.fullmatch(r"link_[a-f0-9]{24}", payload):
            await link_account(message, payload.removeprefix("link_"))
        else:
            await message.answer(HELP)

    @router.message(Command("link"))
    async def link(message: Message, command: CommandObject):
        await link_account(message, (command.args or "").strip())

    @router.message(Command("trips"))
    async def list_trips(message: Message):
        await choose_trip(message, "plan")

    @router.message(Command("plan", "polls"))
    async def read_trip(message: Message, command: CommandObject):
        ids = _identifiers(command, 1)
        if not command.args:
            await choose_trip(message, command.command)
        elif ids:
            await respond(message.answer, message.from_user.id,
                          commands.plan if command.command == "plan" else commands.polls, *ids)
        else:
            await message.answer(f"Формат: /{command.command} номер_поездки")

    @router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data.regexp(TRIP_CALLBACK))
    async def open_trip(callback: CallbackQuery):
        await callback.answer()
        match = TRIP_CALLBACK.fullmatch(callback.data)
        if not isinstance(callback.message, Message) or match is None:
            return
        action, trip_id = match.groups()
        operation = commands.plan if action == "plan" else commands.polls
        await respond(callback.message.answer, callback.from_user.id, operation, int(trip_id))

    @router.message(Command("vote"))
    async def vote(message: Message, command: CommandObject):
        ids = _identifiers(command, 3)
        if ids:
            await respond(message.answer, message.from_user.id, commands.vote, *ids)
        else:
            await message.answer("Формат: /vote номер_поездки номер_голосования номер_варианта")

    @router.message(Command("expense"))
    async def expense(message: Message, command: CommandObject):
        parts = (command.args or "").split()
        if len(parts) == 3 and IDENTIFIER.fullmatch(parts[0]):
            await respond(message.answer, message.from_user.id, commands.expense,
                          int(parts[0]), parts[1], parts[2], message.message_id)
        else:
            await message.answer("Формат: /expense номер_поездки сумма категория")

    return router


async def notify(bot):
    while True:
        await send_password_resets(bot)
        for notice_id in await sync_to_async(commands.db_call)(delivery.pending_ids):
            recipient = await sync_to_async(commands.db_call)(delivery.prepare, notice_id)
            if recipient is None:
                continue
            telegram_id, text = recipient
            try:
                await bot.send_message(telegram_id, text)
            except TelegramRetryAfter as error:
                await asyncio.sleep(error.retry_after)
                break
            except TelegramAPIError:
                continue
            await sync_to_async(commands.db_call)(delivery.mark_sent, notice_id)
        await asyncio.sleep(30)


async def send_password_resets(bot):
    for link_id in await sync_to_async(commands.db_call)(password_reset.pending_ids):
        recovery = await sync_to_async(commands.db_call)(password_reset.claim_reset, link_id)
        if recovery is None:
            continue
        telegram_id, code = recovery
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Скопировать код", copy_text=CopyTextButton(text=code)),
        ]])
        try:
            await bot.send_message(
                telegram_id,
                f"Код восстановления пароля TripForge: {code}\n\n"
                "Код действует 15 минут. Введите его на странице восстановления TripForge. "
                "Если вы не запрашивали сброс пароля, просто проигнорируйте это сообщение.",
                reply_markup=keyboard,
            )
        except TelegramRetryAfter as error:
            await asyncio.sleep(error.retry_after)
            break
        except TelegramAPIError:
            logger.warning("Telegram password reset delivery failed.")


async def run(token):
    async with Bot(token) as bot:
        try:
            await configure_menu(bot)
        except TelegramAPIError:
            logger.warning("Telegram command menu could not be configured at startup.")
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router())
        notifications = asyncio.create_task(notify(bot))
        try:
            await dispatcher.start_polling(bot, close_bot_session=False, allowed_updates=dispatcher.resolve_used_update_types())
        finally:
            notifications.cancel()
            await asyncio.gather(notifications, return_exceptions=True)
