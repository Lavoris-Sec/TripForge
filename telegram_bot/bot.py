"""Aiogram routing. Trip information is available only in private chats.

People use the keyboard under the input field; the slash commands stay for those who know them.
"""

import asyncio
import logging
import re

from aiogram import Bot, Dispatcher, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand, BotCommandScopeAllPrivateChats, CallbackQuery, CopyTextButton, InlineKeyboardButton,
    InlineKeyboardMarkup, KeyboardButton, MenuButtonCommands, Message, ReplyKeyboardMarkup,
)
from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.http import Http404

from collaboration.models import Category

from . import codes, commands, delivery, linking

logger = logging.getLogger(__name__)

TRIPS, EXPENSE, POLLS, HELP_BUTTON = "Мои поездки", "Добавить расход", "Голосования", "Помощь"
MAIN_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=TRIPS), KeyboardButton(text=EXPENSE)],
              [KeyboardButton(text=POLLS), KeyboardButton(text=HELP_BUTTON)]],
    resize_keyboard=True, is_persistent=True, input_field_placeholder="Выберите действие внизу",
)
HELP = (
    "Что умеет бот TripForge\n\n"
    "«Мои поездки» покажет план: даты, жильё и места по дням.\n"
    "«Добавить расход» запишет, сколько вы заплатили. Сумма делится поровну между участниками поездки.\n"
    "«Голосования» покажет открытые вопросы группы, голосовать можно кнопками.\n\n"
    "Сюда же приходят коды для сброса пароля и уведомления о поездках.\n\n"
    "Команды для быстрых рук:\n"
    "/plan номер_поездки, /polls номер_поездки\n"
    "/vote поездка голосование вариант\n"
    "/expense поездка сумма категория (housing, transport, food, activities, other)"
)
IDENTIFIER = re.compile(r"[1-9][0-9]{0,17}")
TRIP_CALLBACK = re.compile(r"trip:(plan|polls|expense):([1-9][0-9]{0,17})")
VOTE_CALLBACK = re.compile(r"vote:([1-9][0-9]{0,17}):([1-9][0-9]{0,17}):([1-9][0-9]{0,17})")
CATEGORY_CALLBACK = re.compile(r"cat:(" + "|".join(Category.values) + r")")
MENU_COMMANDS = (
    ("start", "Начать работу"),
    ("trips", "Мои поездки"),
    ("plan", "Открыть план поездки"),
    ("polls", "Открыть голосования"),
    ("vote", "Проголосовать"),
    ("expense", "Добавить расход"),
    ("help", "Помощь"),
)
CHOOSE_PROMPT = {"plan": "Какую поездку открыть?", "polls": "Голосования какой поездки показать?",
                 "expense": "В какую поездку записать расход?"}


class ExpenseFlow(StatesGroup):
    amount = State()
    category = State()


def _db(operation, *args):
    return sync_to_async(commands.db_call)(operation, *args)


async def respond(reply, telegram_id, operation, *args, markup=None):
    try:
        answer = await _db(operation, telegram_id, *args)
    except Http404:
        await reply("Ресурс недоступен.")
        return
    except ValidationError:
        answer, markup = "Проверьте параметры команды.", None
    except ValueError as error:
        answer, markup = str(error), None
    if markup is None:
        await reply(answer[:4000])
    else:
        await reply(answer[:4000], reply_markup=markup)


async def link_account(message, code):
    try:
        await _db(linking.consume_code, code, message.from_user.id)
    except ValueError as error:
        await message.answer(str(error))
    else:
        await message.answer("Telegram привязан. Кнопки внизу: поездки, расходы и голосования.",
                             reply_markup=MAIN_KEYBOARD)


async def choose_trip(message, action, state=None):
    try:
        trips = await _db(commands.trip_choices, message.from_user.id)
    except ValueError as error:
        await message.answer(str(error))
        return
    if not trips:
        await message.answer("У вас пока нет поездок. Создайте поездку на сайте или попросите друзей пригласить вас.")
        return
    if len(trips) == 1 and action != "plan":
        # One trip: no need to ask which.
        await open_action(message, message.from_user.id, action, trips[0][0], state)
        return
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=title[:60], callback_data=f"trip:{action}:{trip_id}")]
        for trip_id, title in trips
    ])
    await message.answer(CHOOSE_PROMPT.get(action, "Выберите поездку:"), reply_markup=keyboard)


def trip_actions(trip_id):
    rows = [[InlineKeyboardButton(text=POLLS, callback_data=f"trip:polls:{trip_id}"),
             InlineKeyboardButton(text=EXPENSE, callback_data=f"trip:expense:{trip_id}")]]
    url = commands.site_url(f"/trips/{trip_id}/")
    if url.startswith("https://"):
        rows.append([InlineKeyboardButton(text="Открыть на сайте", url=url)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def show_polls(message, telegram_id, trip_id):
    try:
        title, cards = await _db(commands.poll_cards, telegram_id, trip_id)
    except Http404:
        await message.answer("Ресурс недоступен.")
        return
    except ValueError as error:
        await message.answer(str(error))
        return
    if not cards:
        await message.answer(f"В поездке «{title}» нет открытых голосований.")
        return
    for card in cards:
        rows = [[InlineKeyboardButton(
            text=("✓ " if option_id == card["mine"] else "") + label[:60],
            callback_data=f"vote:{trip_id}:{card['id']}:{option_id}",
        )] for option_id, label in card["options"]]
        note = "Вы уже голосовали, голос можно поменять." if card["mine"] else "Выберите вариант."
        await message.answer(f"{card['question']}\nДо {card['ends_at']:%d.%m %H:%M}. {note}",
                             reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


async def open_action(message, telegram_id, action, trip_id, state=None):
    if action == "plan":
        await respond(message.answer, telegram_id, commands.plan, trip_id, markup=trip_actions(trip_id))
    elif action == "polls":
        await show_polls(message, telegram_id, trip_id)
    elif state is not None:
        await state.set_state(ExpenseFlow.amount)
        await state.update_data(trip_id=trip_id)
        await message.answer("Сколько потратили? Напишите сумму в BYN, например 42,50.\nПередумали? Напишите «отмена».")
    else:
        await message.answer("Нажмите «Добавить расход» ещё раз.", reply_markup=MAIN_KEYBOARD)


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


def category_keyboard():
    rows = [[InlineKeyboardButton(text=label, callback_data=f"cat:{value}")] for value, label in Category.choices]
    rows.append([InlineKeyboardButton(text="Отмена", callback_data="cat:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def make_router():
    router = Router()
    router.message.filter(F.chat.type == ChatType.PRIVATE, F.from_user)

    @router.message(Command("start", "help"))
    async def start(message: Message, command: CommandObject, state: FSMContext):
        await state.clear()
        payload = (command.args or "").strip()
        if command.command == "start" and re.fullmatch(r"link_[a-f0-9]{24}", payload):
            await link_account(message, payload.removeprefix("link_"))
            return
        if command.command == "help":
            await message.answer(HELP, reply_markup=MAIN_KEYBOARD)
            return
        name = await _db(commands.greeting, message.from_user.id)
        if name:
            await message.answer(f"Здравствуйте, {name}. Выберите действие на клавиатуре внизу.",
                                 reply_markup=MAIN_KEYBOARD)
        else:
            await message.answer(f"Это бот TripForge для совместных поездок.\n\n{commands.NOT_LINKED}",
                                 reply_markup=MAIN_KEYBOARD)

    @router.message(F.text == HELP_BUTTON)
    async def help_button(message: Message, state: FSMContext):
        await state.clear()
        await message.answer(HELP, reply_markup=MAIN_KEYBOARD)

    @router.message(F.text.casefold().in_({"отмена", "отменить", "/cancel"}))
    async def cancel(message: Message, state: FSMContext):
        await state.clear()
        await message.answer("Отменил.", reply_markup=MAIN_KEYBOARD)

    @router.message(Command("link"))
    async def link(message: Message, command: CommandObject):
        await link_account(message, (command.args or "").strip())

    @router.message(Command("trips"))
    @router.message(F.text == TRIPS)
    async def list_trips(message: Message, state: FSMContext):
        await state.clear()
        await choose_trip(message, "plan")

    @router.message(F.text == POLLS)
    async def polls_button(message: Message, state: FSMContext):
        await state.clear()
        await choose_trip(message, "polls")

    @router.message(F.text == EXPENSE)
    async def expense_button(message: Message, state: FSMContext):
        await state.clear()
        await choose_trip(message, "expense", state)

    @router.message(Command("plan", "polls"))
    async def read_trip(message: Message, command: CommandObject):
        ids = _identifiers(command, 1)
        if not command.args:
            await choose_trip(message, command.command)
        elif ids:
            await open_action(message, message.from_user.id, command.command, ids[0])
        else:
            await message.answer(f"Формат: /{command.command} номер_поездки")

    @router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data.regexp(TRIP_CALLBACK))
    async def open_trip(callback: CallbackQuery, state: FSMContext):
        await callback.answer()
        match = TRIP_CALLBACK.fullmatch(callback.data)
        if not isinstance(callback.message, Message) or match is None:
            return
        action, trip_id = match.groups()
        await open_action(callback.message, callback.from_user.id, action, int(trip_id), state)

    @router.callback_query(F.message.chat.type == ChatType.PRIVATE, F.data.regexp(VOTE_CALLBACK))
    async def vote_button(callback: CallbackQuery):
        match = VOTE_CALLBACK.fullmatch(callback.data)
        if not isinstance(callback.message, Message) or match is None:
            await callback.answer()
            return
        trip_id, poll_id, option_id = (int(value) for value in match.groups())
        try:
            text = await _db(commands.vote, callback.from_user.id, trip_id, poll_id, option_id)
        except Http404:
            text = "Голосование недоступно."
        except ValueError as error:
            text = str(error)
        await callback.answer(text, show_alert=False)
        if text == "Голос учтён.":
            await show_polls(callback.message, callback.from_user.id, trip_id)

    @router.message(StateFilter(ExpenseFlow.amount), F.text)
    async def expense_amount(message: Message, state: FSMContext):
        amount = message.text.strip().replace(" ", "").removesuffix("BYN").removesuffix("р").removesuffix("руб")
        if not commands.MONEY.fullmatch(amount) or float(amount.replace(",", ".")) <= 0:
            await message.answer("Не понял сумму. Напишите только число, например 42 или 42,50.")
            return
        await state.update_data(amount=amount, message_id=message.message_id)
        await state.set_state(ExpenseFlow.category)
        await message.answer("На что потратили?", reply_markup=category_keyboard())

    @router.callback_query(StateFilter(ExpenseFlow.category), F.data.regexp(r"cat:[a-z]+"))
    async def expense_category(callback: CallbackQuery, state: FSMContext):
        await callback.answer()
        data = await state.get_data()
        await state.clear()
        if not isinstance(callback.message, Message):
            return
        if callback.data == "cat:cancel" or not CATEGORY_CALLBACK.fullmatch(callback.data):
            await callback.message.answer("Расход не записан.", reply_markup=MAIN_KEYBOARD)
            return
        await respond(callback.message.answer, callback.from_user.id, commands.expense,
                      data["trip_id"], data["amount"], callback.data.removeprefix("cat:"), data["message_id"],
                      markup=MAIN_KEYBOARD)

    @router.message(Command("vote"))
    async def vote(message: Message, command: CommandObject):
        ids = _identifiers(command, 3)
        if ids:
            await respond(message.answer, message.from_user.id, commands.vote, *ids)
        else:
            await message.answer("Формат: /vote номер_поездки номер_голосования номер_варианта")

    @router.message(Command("expense"))
    async def expense(message: Message, command: CommandObject, state: FSMContext):
        parts = (command.args or "").split()
        if not parts:
            await choose_trip(message, "expense", state)
        elif len(parts) == 3 and IDENTIFIER.fullmatch(parts[0]):
            await respond(message.answer, message.from_user.id, commands.expense,
                          int(parts[0]), parts[1], parts[2], message.message_id)
        else:
            await message.answer("Формат: /expense номер_поездки сумма категория. "
                                 "Проще нажать «Добавить расход» на клавиатуре.")

    @router.message(F.text)
    async def fallback(message: Message):
        await message.answer("Не понял сообщение. Выберите действие на клавиатуре внизу или нажмите «Помощь».",
                             reply_markup=MAIN_KEYBOARD)

    return router


async def notify(bot):
    rounds = 0
    while True:
        # Codes are usually sent straight from the site; this catches the ones that did not go through.
        await send_codes(bot)
        if rounds % 3 == 0:
            await send_notifications(bot)
        rounds += 1
        await asyncio.sleep(10)


async def send_notifications(bot):
    for notice_id in await _db(delivery.pending_ids):
        recipient = await _db(delivery.prepare, notice_id)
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
        await _db(delivery.mark_sent, notice_id)


async def send_codes(bot):
    for record_id in await _db(codes.pending_ids):
        claimed = await _db(codes.claim_delivery, record_id)
        if claimed is None:
            continue
        telegram_id, text, code = claimed
        keyboard = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Скопировать код", copy_text=CopyTextButton(text=code)),
        ]])
        try:
            await bot.send_message(telegram_id, text, reply_markup=keyboard)
        except TelegramRetryAfter as error:
            await asyncio.sleep(error.retry_after)
            break
        except TelegramAPIError:
            logger.warning("Telegram code delivery failed.")
            continue
        await _db(codes.mark_sent, record_id)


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
