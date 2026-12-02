from decimal import Decimal
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from config.environment import load_local_settings
from trips.models import Trip


class EnvironmentTests(SimpleTestCase):
    def test_local_settings_preserve_process_values_and_do_not_expand_references(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, {"DJANGO_DEBUG": "0"}, clear=True):
            path = Path(directory) / ".env"
            path.write_text(
                'DJANGO_DEBUG=1\nBRAVE_SEARCH_API_KEY="literal-${OTHER}"\nUNRELATED_SETTING=1\n',
                encoding="utf-8-sig",
            )
            load_local_settings(path)
            self.assertEqual(os.environ["DJANGO_DEBUG"], "0")
            self.assertEqual(os.environ["BRAVE_SEARCH_API_KEY"], "literal-${OTHER}")
            self.assertNotIn("UNRELATED_SETTING", os.environ)


class HomeTests(SimpleTestCase):
    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_home_displays_registration(self):
        response = self.client.get(reverse("core:home"))
        self.assertContains(response, reverse("accounts:register"))
        self.assertTemplateUsed(response, "base.html")

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_http_redirects_when_https_required(self):
        self.assertRedirects(
            self.client.get(reverse("core:home")), "https://testserver/", status_code=301,
        )


@override_settings(SECURE_SSL_REDIRECT=False, TRIPFORGE_MAX_LODGINGS=3)
class DemoTests(TestCase):
    def test_seed_is_private_repeatable_and_marks_synthetic_records(self):
        users = get_user_model().objects
        owner = users.create_user(username="demo-owner")
        outsider = users.create_user(username="outsider")
        self.client.force_login(owner)
        first = self.client.post(reverse("core:demo"))
        trip = Trip.objects.get(is_demo=True)
        self.assertRedirects(first, reverse("trips:detail", args=[trip.pk]))
        self.assertEqual(trip.housing_plan.total, Decimal("371.00"))
        self.assertTrue(trip.housing_plan.demo)
        self.assertEqual(sum(trip.housing_plan.items.values_list("guests", flat=True)), 5)
        self.assertEqual(trip.itinerary_days.get().stops.count(), 2)
        self.assertEqual(trip.polls.count(), 1)

        output = StringIO()
        call_command("seed_tripforge_demo", owner.username, stdout=output)
        self.assertIn("уже существует", output.getvalue())
        self.assertEqual(Trip.objects.count(), 1)
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(reverse("trips:detail", args=[trip.pk])).status_code, 404)
