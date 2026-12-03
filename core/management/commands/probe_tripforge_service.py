"""Verify one external service with public inputs and sanitized output."""

import asyncio
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.utils.token import TokenValidationError
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from providers.contracts import SearchCriteria
from providers.geonames import housing_references
from providers.heigit import RoutingUnavailable, directions, geocode, walking_diameter
from providers.overpass import OpenStreetMapHousing, nearby_sights


async def _check_telegram(token):
    async with Bot(token) as bot:
        await bot.get_me()


class Command(BaseCommand):
    help = "Проверить живой ответ одного внешнего сервиса без вывода секретов."

    def add_arguments(self, parser):
        parser.add_argument("service", choices=("housing", "places", "heigit", "telegram"))

    def handle(self, *args, **options):
        service = options["service"]
        try:
            if service == "housing":
                start = timezone.localdate() + timedelta(days=14)
                result = OpenStreetMapHousing().search(SearchCriteria("Минск", start, start + timedelta(days=2), 5))
                if not result.complete:
                    raise CommandError(" ".join(item.message for item in result.diagnostics))
                self.stdout.write(f"Overpass: предложений для расчёта {len(result.records)}, справочных объектов {len(result.references)}.")
            elif service == "places":
                records = nearby_sights(city="Минск", interests="музей")
                self.stdout.write(f"Overpass: подтверждён ответ, мест {len(records)}.")
            elif service == "heigit":
                city = geocode("Минск", city_only=True)
                reference = housing_references("Минск")[-1]
                points = [(city["longitude"], city["latitude"]), (reference.longitude, reference.latitude)]
                directions("driving-car", points)
                directions("foot-walking", points)
                walking_diameter(points)
                self.stdout.write("HeiGIT: получены координаты города, два маршрута и пешеходная матрица.")
                geocode("Минск, проспект Независимости 116", address_only=True)
                self.stdout.write("HeiGIT: получены координаты точного адреса.")
            elif not settings.TELEGRAM_BOT_TOKEN:
                raise CommandError("Telegram отключён. Токен отсутствует.")
            else:
                asyncio.run(_check_telegram(settings.TELEGRAM_BOT_TOKEN))
                self.stdout.write("Telegram: получен ответ getMe.")
        except RoutingUnavailable as error:
            raise CommandError(str(error)) from None
        except (TelegramAPIError, TokenValidationError, OSError):
            raise CommandError("Telegram недоступен или токен недействителен.") from None
