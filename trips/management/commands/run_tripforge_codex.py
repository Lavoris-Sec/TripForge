from time import sleep

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from trips.refinement import has_chatgpt_login, run_next


class Command(BaseCommand):
    help = "Уточнять локальные черновики TripForge через Codex CLI."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Обработать не более одной задачи.")

    def handle(self, *args, **options):
        if not settings.TRIPFORGE_CODEX_REFINEMENT_ENABLED:
            raise CommandError("Уточнение Codex отключено. Для локального запуска включите DEBUG и TRIPFORGE_CODEX_REFINEMENT_ENABLED.")
        if not has_chatgpt_login():
            raise CommandError("Для локального обработчика нужен вход в Codex CLI через ChatGPT.")
        if options["once"]:
            run_next()
            return
        self.stdout.write("Локальный обработчик Codex ожидает черновики TripForge.")
        try:
            while True:
                close_old_connections()
                if not run_next():
                    sleep(2)
        except KeyboardInterrupt:
            return
