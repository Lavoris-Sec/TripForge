from django.core.management.base import BaseCommand, CommandError

from providers import firecrawl
from providers.http import ProviderResponseError


class Command(BaseCommand):
    help = "Обновить подтверждённый остаток кредитов Firecrawl для админки."

    def handle(self, *args, **options):
        try:
            remaining = firecrawl.refresh_balance()
        except ProviderResponseError as error:
            raise CommandError(f"Остаток Firecrawl недоступен. {error.status or error.reason}.") from None
        self.stdout.write(f"Кредитов Firecrawl по данным сервиса: {remaining}")
