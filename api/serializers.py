from decimal import Decimal

from django.utils import timezone
from rest_framework import serializers

from accommodations.models import AccommodationPlan, PlanItem
from collaboration.models import Category, Expense, ExpenseShare, Poll, PollOption
from collaboration.services import is_open
from itineraries.models import ItineraryDay, ItineraryStop, Place
from trips.models import Trip, TripMember


class MembershipSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username")

    class Meta:
        model = TripMember
        fields = ("id", "username", "role")


class TripSerializer(serializers.ModelSerializer):
    total_budget = serializers.DecimalField(max_digits=13, decimal_places=2, read_only=True)

    class Meta:
        model = Trip
        fields = (
            "id", "title", "origin", "origin_point", "destination", "destination_point", "start_date", "end_date", "planned_guests",
            "total_budget", "housing_budget", "transport", "max_distance_m", "is_demo",
        )


class PlanItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = PlanItem
        fields = ("guests", "cost", "snapshot")


class AccommodationPlanSerializer(serializers.ModelSerializer):
    items = PlanItemSerializer(many=True)

    class Meta:
        model = AccommodationPlan
        fields = (
            "total", "demo", "diameter_m", "walking_max_m", "estimated_price",
            "verified_availability", "saved_at", "items",
        )


class PlaceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Place
        fields = ("id", "name", "category", "address", "latitude", "longitude", "cost", "source_url")


class StopSerializer(serializers.ModelSerializer):
    place = PlaceSerializer()

    class Meta:
        model = ItineraryStop
        fields = ("id", "start_time", "minutes", "place")


class DaySerializer(serializers.ModelSerializer):
    stops = StopSerializer(many=True)

    class Meta:
        model = ItineraryDay
        fields = ("id", "date", "start_time", "end_time", "budget", "stops")


class ExpenseShareSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExpenseShare
        fields = ("member_id", "amount")


class ExpenseSerializer(serializers.ModelSerializer):
    shares = ExpenseShareSerializer(many=True)

    class Meta:
        model = Expense
        fields = ("id", "payer_id", "amount", "category", "occurred_on", "description", "shares")


class ExpenseInput(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("0.01"))
    category = serializers.ChoiceField(choices=Category.choices)
    occurred_on = serializers.DateField(default=timezone.localdate)
    description = serializers.CharField(max_length=160, allow_blank=True, default="")
    participants = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False, max_length=1000)


class PollOptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = PollOption
        fields = ("id", "label")


class PollSerializer(serializers.ModelSerializer):
    options = PollOptionSerializer(many=True)
    open = serializers.SerializerMethodField()

    class Meta:
        model = Poll
        fields = ("id", "question", "ends_at", "open", "options")

    def get_open(self, poll):
        return is_open(poll)


class VoteInput(serializers.Serializer):
    option_id = serializers.IntegerField(min_value=1)
