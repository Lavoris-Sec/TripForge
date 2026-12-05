"""Aiogram routing. Trip information is available only in private chats."""

import asyncio
import re

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.http import Http404

from . import commands, delivery, linking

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


async def respond(message, operation, *args):
    try:
        answer = await sync_to_async(commands.db_call)(operation, message.from_user.id, *args)
    except Http404:
        answer = "Ресурс недоступен."
    except ValidationError:
        answer = "Проверьте параметры команды."
    except ValueError as error:
        answer = str(error)
    await message.answer(answer[:4000])


def _identifiers(command, count):
    parts = (command.args or "").split()
    if len(parts) != count or any(not IDENTIFIER.fullmatch(part) for part in parts):
        return None
    return [int(part) for part in parts]


def make_router():
    router = Router()
    router.message.filter(F.chat.type == ChatType.PRIVATE, F.from_user)

    @router.message(Command("start", "help"))
    async def start(message: Message):
        await message.answer(HELP)

    @router.message(Command("link"))
    async def link(message: Message, command: CommandObject):
        try:
            await sync_to_async(commands.db_call)(linking.consume_code, (command.args or "").strip(), message.from_user.id)
        except ValueError as error:
            await message.answer(str(error))
        else:
            await message.answer("Telegram привязан. Посмотрите поездки командой /trips.")

    @router.message(Command("trips"))
    async def list_trips(message: Message):
        await respond(message, commands.trips)

    @router.message(Command("plan", "polls"))
    async def read_trip(message: Message, command: CommandObject):
        ids = _identifiers(command, 1)
        if ids:
            await respond(message, commands.plan if command.command == "plan" else commands.polls, *ids)
        else:
            await message.answer(f"Формат: /{command.command} номер_поездки")

    @router.message(Command("vote"))
    async def vote(message: Message, command: CommandObject):
        ids = _identifiers(command, 3)
        if ids:
            await respond(message, commands.vote, *ids)
        else:
            await message.answer("Формат: /vote номер_поездки номер_голосования номер_варианта")

    @router.message(Command("expense"))
    async def expense(message: Message, command: CommandObject):
        parts = (command.args or "").split()
        if len(parts) == 3 and IDENTIFIER.fullmatch(parts[0]):
            await respond(message, commands.expense, int(parts[0]), parts[1], parts[2], message.message_id)
        else:
            await message.answer("Формат: /expense номер_поездки сумма категория")

    return router


async def notify(bot):
    while True:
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


async def run(token):
    async with Bot(token) as bot:
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router())
        notifications = asyncio.create_task(notify(bot))
        try:
            await dispatcher.start_polling(bot, close_bot_session=False, allowed_updates=["message"])
        finally:
            notifications.cancel()
            await asyncio.gather(notifications, return_exceptions=True)
