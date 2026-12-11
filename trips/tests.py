from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Invitation, MemberStatus, Preference, Trip, TripMember, TripRole
from .services import invitation_token


@override_settings(SECURE_SSL_REDIRECT=False)
class TripFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.organizer = users.create_user(username="organizer")
        cls.member = users.create_user(username="member")
        cls.outsider = users.create_user(username="outsider")

    def setUp(self):
        today = timezone.localdate()
        self.payload = {
            "title": "Поездка в Брест", "origin": "Минск", "destination": "Брест",
            "start_date": today.isoformat(), "end_date": (today + timedelta(days=2)).isoformat(), "planned_guests": 5,
            "budget_mode": "per_person", "budget": "100.25", "housing_budget": "400",
            "transport": "train", "housing_types": ["apartment"], "max_distance_m": 800,
        }
        self.client.force_login(self.organizer)

    def create_trip(self):
        response = self.client.post(reverse("trips:create"), self.payload)
        trip = Trip.objects.get()
        self.assertRedirects(response, reverse("trips:detail", args=[trip.pk]))
        return trip

    def invite(self, trip):
        response = self.client.post(reverse("trips:invite", args=[trip.pk]))
        self.assertRedirects(response, reverse("trips:detail", args=[trip.pk]))
        invitation = Invitation.objects.get()
        url = reverse("trips:join", args=[invitation_token(invitation)])
        self.assertContains(self.client.get(reverse("trips:detail", args=[trip.pk])), url)
        self.assertNotEqual(invitation.token_hash, invitation_token(invitation))
        return invitation, url

    def test_create_update_delete_as_organizer(self):
        trip = self.create_trip()
        self.assertEqual(trip.total_budget, Decimal("501.25"))
        self.assertEqual(trip.memberships.get().role, TripRole.ORGANIZER)
        self.assertContains(self.client.get(reverse("trips:list")), trip.title)
        self.payload["title"] = "Новый заголовок"
        edit = self.client.post(reverse("trips:edit", args=[trip.pk]), self.payload)
        self.assertRedirects(edit, reverse("trips:detail", args=[trip.pk]))
        trip.refresh_from_db()
        self.assertEqual(trip.title, "Новый заголовок")
        delete = reverse("trips:delete", args=[trip.pk])
        self.assertContains(self.client.get(delete), trip.title)
        self.assertTrue(Trip.objects.filter(pk=trip.pk).exists())
        self.assertRedirects(self.client.post(delete), reverse("trips:list"))
        self.assertFalse(Trip.objects.exists())

    def test_trip_validation(self):
        self.payload.update(end_date=self.payload["start_date"], housing_budget="600")
        response = self.client.post(reverse("trips:create"), self.payload)
        self.assertEqual(set(response.context["form"].errors), {"end_date", "housing_budget"})
        self.assertFalse(Trip.objects.exists())

    def test_edit_preserves_saved_fields_and_rejected_input(self):
        self.payload.update(destination_point="Гостиница Брест", interests="Музеи", food_daily_rate="20.00", food_days=2)
        trip = self.create_trip()
        edit_url = reverse("trips:edit", args=[trip.pk])
        initial = self.client.get(edit_url).context["form"]
        self.assertEqual(initial["destination_point"].value(), "Гостиница Брест")
        self.assertEqual(initial["housing_types"].value(), ["apartment"])
        self.assertEqual(initial["food_daily_rate"].value(), Decimal("20.00"))

        invalid = self.client.post(edit_url, {
            **self.payload, "title": "Изменённый заголовок", "planned_guests": "0", "budget": "-10",
        }).context["form"]
        self.assertEqual(set(invalid.errors), {"planned_guests", "budget"})
        self.assertEqual(invalid["budget"].value(), "-10")
        self.assertEqual(invalid["title"].value(), "Изменённый заголовок")
        self.assertEqual(Trip.objects.get(pk=trip.pk).title, self.payload["title"])

        partial = {key: value for key, value in self.payload.items()
                   if key not in {"destination_point", "interests", "housing_types", "food_daily_rate", "food_days"}}
        self.assertRedirects(self.client.post(edit_url, {**partial, "title": "Новый заголовок"}),
                             reverse("trips:detail", args=[trip.pk]))
        trip.refresh_from_db()
        self.assertEqual((trip.destination_point, trip.interests, trip.housing_types),
                         ("Гостиница Брест", "Музеи", ["apartment"]))
        self.assertEqual(trip.food_daily_rate, Decimal("20.00"))
        self.assertRedirects(self.client.post(edit_url, {**partial, "_trip_form": "1"}),
                             reverse("trips:detail", args=[trip.pk]))
        trip.refresh_from_db()
        self.assertEqual(trip.housing_types, [])

    def test_edit_validates_changed_dates_city_and_food_days(self):
        trip = self.create_trip()
        form = self.client.post(reverse("trips:edit", args=[trip.pk]), {
            **self.payload, "origin": "123", "food_days": "5",
            "start_date": (timezone.localdate() - timedelta(days=1)).isoformat(),
        }).context["form"]
        self.assertEqual(set(form.errors), {"origin", "food_days", "start_date"})

    def test_calendar_and_numeric_bounds_on_create_request(self):
        for field, value in (
            ("start_date", "2622222-01-02"), ("start_date", "2099-02-29"),
            ("start_date", "2099-13-01"), ("start_date", (timezone.localdate() - timedelta(days=1)).isoformat()),
            ("planned_guests", "0"), ("planned_guests", "1001"),
            ("budget", "NaN"), ("housing_budget", "10.001"),
            ("max_distance_m", "-1"), ("max_distance_m", "2147483648"),
        ):
            with self.subTest(field=field, value=value):
                page = self.client.post(reverse("trips:create"), {**self.payload, field: value})
                self.assertIn(field, page.context["form"].errors)
        self.assertFalse(Trip.objects.exists())

    def test_outsider_cannot_read_or_change_trip(self):
        trip = self.create_trip()
        self.client.force_login(self.outsider)
        self.assertNotContains(self.client.get(reverse("trips:list")), trip.title)
        for action in ("detail", "edit", "delete", "preference"):
            with self.subTest(action=action):
                self.assertEqual(self.client.get(reverse(f"trips:{action}", args=[trip.pk])).status_code, 404)
        for action in ("edit", "delete", "invite", "preference"):
            with self.subTest(action=action):
                self.assertEqual(
                    self.client.post(reverse(f"trips:{action}", args=[trip.pk]), self.payload).status_code, 404,
                )

    def test_accept_invitation_once_and_update_only_own_preference(self):
        trip = self.create_trip()
        invitation, url = self.invite(trip)
        own = trip.memberships.get(user=self.organizer)
        Preference.objects.create(membership=own, interests="Музеи")
        self.client.force_login(self.member)

        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page["Referrer-Policy"], "no-referrer")
        self.assertNotContains(page, trip.title)
        invitation.refresh_from_db()
        self.assertIsNone(invitation.used_at)
        self.assertRedirects(self.client.post(url), reverse("trips:detail", args=[trip.pk]))
        member = trip.memberships.get(user=self.member)
        self.assertEqual(member.role, TripRole.MEMBER)
        self.assertEqual(trip.planned_guests, 5)
        self.assertEqual(self.client.post(reverse("trips:edit", args=[trip.pk]), self.payload).status_code, 404)
        self.assertEqual(self.client.post(reverse("trips:invite", args=[trip.pk])).status_code, 404)
        preference_url = reverse("trips:preference", args=[trip.pk])
        self.assertRedirects(self.client.post(preference_url, {
            "interests": "Замки", "membership": own.pk, "personal_budget": "50",
        }), reverse("trips:detail", args=[trip.pk]))
        self.assertEqual(Preference.objects.get(membership=member).interests, "Замки")
        self.assertEqual(Preference.objects.get(membership=own).interests, "Музеи")

        self.client.force_login(self.outsider)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertFalse(trip.memberships.filter(user=self.outsider).exists())

    def test_expired_invitation_is_rejected(self):
        trip = self.create_trip()
        invitation, url = self.invite(trip)
        Invitation.objects.filter(pk=invitation.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(url).status_code, 404)

    def test_organizer_can_revoke_invitation_and_member(self):
        trip = self.create_trip()
        invitation, url = self.invite(trip)
        revoke = reverse("trips:revoke_invite", args=[trip.pk, invitation.pk])
        self.assertEqual(self.client.get(revoke).status_code, 405)
        self.assertRedirects(self.client.post(revoke), reverse("trips:detail", args=[trip.pk]))

        member = TripMember.objects.create(trip=trip, user=self.member)
        self.assertRedirects(
            self.client.post(reverse("trips:revoke_member", args=[trip.pk, member.pk])),
            reverse("trips:detail", args=[trip.pk]),
        )
        member.refresh_from_db()
        self.assertEqual(member.status, MemberStatus.REVOKED)
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertEqual(self.client.get(reverse("trips:detail", args=[trip.pk])).status_code, 404)
