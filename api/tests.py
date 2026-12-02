from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from collaboration.models import Expense
from trips.models import BudgetMode, Transport, Trip, TripMember, TripRole


@override_settings(SECURE_SSL_REDIRECT=False)
class ApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user(username="owner")
        cls.outside = users.create_user(username="outside")
        values = {
            "title": "Поездка", "origin": "Гродно", "destination": "Брест",
            "start_date": date(2027, 1, 2), "end_date": date(2027, 1, 4), "planned_guests": 3,
            "budget_mode": BudgetMode.TOTAL, "budget": Decimal("700"), "housing_budget": Decimal("400"),
            "transport": Transport.CAR,
        }
        cls.trip = Trip.objects.create(**values)
        cls.foreign_trip = Trip.objects.create(**values)
        cls.member = TripMember.objects.create(trip=cls.trip, user=cls.owner, role=TripRole.ORGANIZER)
        cls.foreign_member = TripMember.objects.create(trip=cls.foreign_trip, user=cls.outside, role=TripRole.ORGANIZER)

    def test_api_authentication_pagination_and_object_permissions(self):
        client = APIClient()
        listing = reverse("api:trips")
        self.assertEqual(client.get(listing).status_code, 403)
        client.force_login(self.owner)
        page = client.get(listing)
        self.assertEqual(page.json()["count"], 1)
        self.assertEqual(page.json()["results"][0]["id"], self.trip.pk)
        self.assertIn("no-store", page.headers["Cache-Control"])
        self.assertEqual(client.get(reverse("api:trip", args=[self.foreign_trip.pk])).status_code, 404)

    def test_api_expense_needs_csrf_and_trip_member_ids(self):
        path = reverse("api:expenses", args=[self.trip.pk])
        values = {"amount": "10.51", "category": "food", "participants": [self.member.pk, self.foreign_member.pk]}
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        self.assertEqual(client.post(path, values, format="json").status_code, 403)
        client.get(reverse("core:home"))
        csrf = client.cookies["csrftoken"].value
        response = client.post(path, values, format="json", HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Expense.objects.exists())
        values["participants"] = [self.member.pk]
        response = client.post(path, values, format="json", HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["shares"], [{"member_id": self.member.pk, "amount": "10.51"}])
