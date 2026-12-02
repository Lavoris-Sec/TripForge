from datetime import date, time
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from providers.heigit import RoutingUnavailable, directions
from trips.models import BudgetMode, Transport, Trip, TripMember, TripRole

from .models import Deal, ItineraryDay, Journey, Place
from .scheduling import propose_stops


@override_settings(SECURE_SSL_REDIRECT=False, HEIGIT_API_KEY="")
class ItineraryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user(username="owner")
        cls.member = users.create_user(username="member")
        cls.outside = users.create_user(username="outside")
        cls.trip = Trip.objects.create(
            title="Выходные", origin="Гродно", destination="Брест",
            start_date=date(2027, 1, 2), end_date=date(2027, 1, 4), planned_guests=3,
            budget_mode=BudgetMode.TOTAL, budget=Decimal("700"), housing_budget=Decimal("400"),
            transport=Transport.CAR,
        )
        TripMember.objects.create(trip=cls.trip, user=cls.owner, role=TripRole.ORGANIZER)
        TripMember.objects.create(trip=cls.trip, user=cls.member)

    def setUp(self):
        self.client.force_login(self.owner)

    def url(self, action, *ids):
        return reverse(f"itineraries:{action}", args=[self.trip.pk, *ids])

    def test_journey_fallback_and_validated_route(self):
        edit = self.client.post(self.url("journey_edit"), {
            "origin_latitude": "53.669", "origin_longitude": "23.815",
            "destination_latitude": "52.097", "destination_longitude": "23.734",
        })
        self.assertRedirects(edit, self.url("journey"))
        page = self.client.get(self.url("journey"))
        self.assertContains(page, "trip-map-data")
        self.assertContains(page, "Данные маршрута и времени отсутствуют")
        calc = self.url("journey_recalculate")
        self.assertRedirects(self.client.post(calc), self.url("journey"))
        self.assertEqual(Journey.objects.get().route, {})

        payload = {
            "points": [[23.815, 53.669], [23.734, 52.097]],
            "meters": 200000, "seconds": 11500, "profile": "driving-car",
        }
        with patch("itineraries.views.directions", return_value=payload) as handler:
            self.assertRedirects(self.client.post(calc), self.url("journey"))
            handler.assert_called_once_with("driving-car", payload["points"])
        self.assertContains(self.client.get(self.url("journey")), "Маршрут HeiGIT")
        Trip.objects.filter(pk=self.trip.pk).update(transport=Transport.TRAIN)
        self.assertNotContains(self.client.get(self.url("journey")), "Маршрут HeiGIT")

    def test_journey_rejects_bad_arrival_and_coordinate_pairs_via_post(self):
        cases = [
            ("arrival", {"arrival": "2622222-01-03T11:00"}),
            ("arrival", {"arrival": "2027-02-29T11:00"}),
            ("arrival", {"arrival": "2028-02-29T25:00"}),
            ("arrival", {"departure": "2028-02-29T12:00", "arrival": "2028-02-29T11:00"}),
            ("origin_latitude", {"origin_latitude": "90.1", "origin_longitude": "0"}),
            ("origin_longitude", {"origin_latitude": "0", "origin_longitude": "180.1"}),
            ("origin_latitude", {"origin_longitude": "27.56"}),
        ]
        for field, data in cases:
            with self.subTest(data=data):
                response = self.client.post(self.url("journey_edit"), data)
                self.assertIn(field, response.context["form"].errors)
        self.assertFalse(Journey.objects.exists())
        self.assertRedirects(self.client.post(self.url("journey_edit"), {
            "departure": "2028-02-29T10:00", "arrival": "2028-02-29T11:00",
        }), self.url("journey"))

    def test_roles_and_scoped_day(self):
        target = ItineraryDay.objects.create(trip=self.trip, date=self.trip.start_date, start_time=time(9), end_time=time(18))
        self.client.force_login(self.member)
        self.assertContains(self.client.get(self.url("day", target.pk)), "Пешеходный маршрут")
        self.assertEqual(self.client.post(self.url("fill_day", target.pk)).status_code, 404)
        self.assertEqual(self.client.get(self.url("stop_create", target.pk)).status_code, 404)
        self.client.force_login(self.outside)
        self.assertEqual(self.client.get(self.url("activities")).status_code, 404)
        self.assertEqual(self.client.get(self.url("day", target.pk)).status_code, 404)

    def test_greedy_schedule_respects_hours_and_cost(self):
        model = ItineraryDay.objects.create(
            trip=self.trip, date=self.trip.start_date, start_time=time(9), end_time=time(12), budget=Decimal("30"),
        )
        museum = Place.objects.create(
            trip=self.trip, name="Музей", category="музей", cost=Decimal("20"),
            open_from=time(10), open_until=time(11), visit_minutes=45,
        )
        Place.objects.create(trip=self.trip, name="Неизвестная цена")
        Place.objects.create(trip=self.trip, name="Дорогой тур", cost=Decimal("40"))
        park = Place.objects.create(trip=self.trip, name="Парк", cost=Decimal("0"), visit_minutes=30)
        suggestions = propose_stops(model, self.trip.places.all(), [], "Музей")
        self.assertEqual(suggestions, [(museum, time(10), 45), (park, time(11), 30)])
        self.assertRedirects(self.client.post(self.url("fill_day", model.pk)), self.url("day", model.pk))
        self.assertEqual(model.stops.count(), 2)
        self.client.post(self.url("fill_day", model.pk))
        self.assertEqual(model.stops.count(), 2)

    def test_day_form_and_manual_stop_rejects_overlap(self):
        run = self.client.post(self.url("day_create"), {
            "date": self.trip.start_date.isoformat(), "start_time": "09:00", "end_time": "12:00", "budget": "10",
        })
        self.assertRedirects(run, self.url("itinerary"))
        model = ItineraryDay.objects.get()
        first = Place.objects.create(trip=self.trip, name="Парк", cost=Decimal("0"))
        second = Place.objects.create(trip=self.trip, name="Площадь", cost=Decimal("0"))
        path = self.url("stop_create", model.pk)
        self.assertRedirects(self.client.post(path, {
            "place": first.pk, "start_time": "09:00", "minutes": "60",
        }), self.url("day", model.pk))
        overlap = self.client.post(path, {"place": second.pk, "start_time": "09:30", "minutes": "45"})
        self.assertContains(overlap, "Время пересекается")
        self.assertEqual(model.stops.count(), 1)
        edit_day = self.client.post(self.url("day_edit", model.pk), {
            "date": model.date.isoformat(), "start_time": "09:30", "end_time": "12:00", "budget": "10",
        })
        self.assertContains(edit_day, "полностью помещаться")
        model.refresh_from_db()
        self.assertEqual(model.start_time, time(9))

    def test_slivki_manual_import_requires_source_domain(self):
        payload = {"title": "Акция", "source_url": "https://example.com/slivki"}
        self.assertContains(self.client.post(self.url("deal_import"), payload), "Укажите ссылку")
        self.assertFalse(Deal.objects.exists())
        payload["source_url"] = "https://brest.slivki.by/example"
        self.assertRedirects(self.client.post(self.url("deal_import"), payload), self.url("activities"))
        self.assertEqual(Deal.objects.get().source_url, payload["source_url"])

    def test_mocked_openstreetmap_import_deduplicates(self):
        Journey.objects.create(trip=self.trip, destination_longitude=Decimal("23.734"), destination_latitude=Decimal("52.097"))
        sights = [{
            "name": "Площадь", "latitude": 52.097, "longitude": 23.734,
            "external_id": "node/1", "source_url": "https://www.openstreetmap.org/node/1", "category": "attraction",
        }]
        with patch("itineraries.views.nearby_sights", return_value=sights):
            self.assertRedirects(self.client.post(self.url("load_sights")), self.url("activities"))
            self.client.post(self.url("load_sights"))
        self.assertEqual(self.trip.places.count(), 1)
        self.assertIsNone(self.trip.places.get().cost)

    def test_locate_journey_uses_public_city_centres_and_preserves_manual_coordinate(self):
        Journey.objects.create(trip=self.trip, origin_latitude=Decimal("53.61"), origin_longitude=Decimal("23.71"))
        response = self.client.post(self.url("journey_locate"))
        self.assertRedirects(response, self.url("journey"))
        model = Journey.objects.get()
        self.assertEqual(model.origin_latitude, Decimal("53.61"))
        self.assertEqual(model.origin_longitude, Decimal("23.71"))
        self.assertIsNotNone(model.destination_latitude)
        self.assertIsNotNone(model.destination_longitude)

    @override_settings(TRIPFORGE_OVERPASS_ENABLED=False)
    def test_licensed_snapshot_feeds_the_activities_catalog(self):
        Trip.objects.filter(pk=self.trip.pk).update(destination="Минск")
        self.assertRedirects(self.client.post(self.url("load_sights")), self.url("activities"))
        self.assertTrue(self.trip.places.filter(source="geonames", cost__isnull=True).exists())
        self.assertContains(self.client.get(self.url("activities")), "GeoNames")


class RoutingContractTests(TestCase):
    def test_uses_only_validated_geometry_and_summary(self):
        fixture = {"features": [{
            "geometry": {"type": "LineString", "coordinates": [[23.8, 53.6], [23.7, 52.1]]},
            "properties": {"summary": {"distance": 200049.7, "duration": 11132.2}},
        }]}
        points = [[23.8, 53.6], [23.7, 52.1]]
        with patch("providers.heigit._request_data", return_value=fixture) as fetch:
            result = directions("cycling-regular", points)
        self.assertEqual((result["meters"], result["seconds"]), (200050, 11132))
        fetch.assert_called_once_with(
            "/openrouteservice/v2/directions/cycling-regular/geojson",
            payload={"coordinates": [(23.8, 53.6), (23.7, 52.1)]},
        )
        with patch("providers.heigit._request_data", return_value={"features": []}), self.assertRaises(RoutingUnavailable):
            directions("cycling-regular", points)
