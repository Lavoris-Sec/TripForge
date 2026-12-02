import asyncio

from aiogram.exceptions import TelegramAPIError
from aiogram.utils.token import TokenValidationError
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from telegram_bot.bot import run


class Command(BaseCommand):
    help = "Запустить Telegram-бота TripForge в отдельном процессе."

    def handle(self, *args, **options):
        if not settings.TELEGRAM_BOT_TOKEN:
            raise CommandError("Бот отключён. Укажите TELEGRAM_BOT_TOKEN.")
        try:
            asyncio.run(run(settings.TELEGRAM_BOT_TOKEN))
        except (TelegramAPIError, TokenValidationError):
            raise CommandError("Telegram недоступен или токен недействителен.") from None
