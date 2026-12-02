from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from core.demo import seed_demo


class Command(BaseCommand):
    help = "Добавить демопоездку существующему пользователю."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, **options):
        user = get_user_model().objects.filter(username=options["username"], is_active=True).first()
        if user is None:
            raise CommandError("Активный пользователь не найден.")
        trip, created = seed_demo(user)
        state = "создана" if created else "уже существует"
        self.stdout.write(f"Демопоездка №{trip.pk} {state}.")
