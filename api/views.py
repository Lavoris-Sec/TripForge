from functools import cached_property

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Subquery
from django.shortcuts import get_object_or_404
from django.utils.cache import add_never_cache_headers
from django.utils import timezone
from rest_framework import generics, permissions, status
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from accommodations.models import AccommodationPlan
from accommodations.services import criteria_snapshot, saved_snapshot
from collaboration.calculations import equal_shares
from collaboration.models import Expense
from collaboration.services import cast_vote, record_expense
from trips.models import MemberStatus, Trip
from trips.services import memberships_for, trip_membership

from . import serializers as data


class TripPermission(permissions.IsAuthenticated):
    def has_object_permission(self, request, view, trip):
        return memberships_for(request.user).filter(trip=trip).exists()


class PrivateAPIView:
    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        add_never_cache_headers(response)
        return response


class TripScoped(PrivateAPIView):
    permission_classes = [TripPermission]

    @cached_property
    def trip(self):
        trip = trip_membership(self.request.user, self.kwargs["trip_id"]).trip
        self.check_object_permissions(self.request, trip)
        return trip


class TripsView(PrivateAPIView, generics.ListAPIView):
    serializer_class = data.TripSerializer

    def get_queryset(self):
        visible_ids = memberships_for(self.request.user).values("trip_id")
        return Trip.objects.filter(pk__in=Subquery(visible_ids))


class TripDetailView(TripScoped, generics.RetrieveAPIView):
    serializer_class = data.TripSerializer

    def get_object(self):
        return self.trip


class MembersView(TripScoped, generics.ListAPIView):
    serializer_class = data.MembershipSerializer

    def get_queryset(self):
        return self.trip.memberships.filter(status=MemberStatus.ACTIVE).select_related("user").order_by("pk")


class HousingPlanView(TripScoped, APIView):
    def get(self, request, trip_id):
        plan = get_object_or_404(
            AccommodationPlan.objects.select_related("run").prefetch_related("items"), trip=self.trip,
        )
        state = saved_snapshot(plan, timezone.now())
        serialized = data.AccommodationPlanSerializer(plan).data
        for item, refreshed in zip(serialized["items"], state["items"], strict=True):
            item["snapshot"] = refreshed
        return Response({**serialized, "stale": plan.run.criteria != criteria_snapshot(self.trip),
                         "estimated_price": state["estimated_price"],
                         "verified_availability": state["verified_availability"], "quote_expired": state["quote_expired"]})


class ItineraryView(TripScoped, generics.ListAPIView):
    serializer_class = data.DaySerializer

    def get_queryset(self):
        return self.trip.itinerary_days.prefetch_related("stops__place")


class ExpensesView(TripScoped, generics.ListCreateAPIView):
    serializer_class = data.ExpenseSerializer

    def get_queryset(self):
        return Expense.objects.filter(payer__trip=self.trip).prefetch_related("shares")

    def create(self, request, *args, **kwargs):
        trip = self.trip
        serializer = data.ExpenseInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        fields = serializer.validated_data
        parties = fields["participants"]
        if len(set(parties)) != len(parties):
            raise ValidationError({"participants": "Укажите каждого участника один раз."})
        try:
            expense = record_expense(request.user, trip.pk, fields, equal_shares(fields["amount"], parties))
        except DjangoValidationError as error:
            raise ValidationError(error.messages) from error
        except ValueError as error:
            raise ValidationError(str(error)) from error
        return Response(self.get_serializer(expense).data, status=status.HTTP_201_CREATED)


class PollsView(TripScoped, generics.ListAPIView):
    serializer_class = data.PollSerializer

    def get_queryset(self):
        return self.trip.polls.prefetch_related("options")


class VoteView(TripScoped, APIView):
    def post(self, request, trip_id, poll_id):
        trip = self.trip
        serializer = data.VoteInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            cast_vote(request.user, trip.pk, poll_id, serializer.validated_data["option_id"])
        except ValueError as error:
            raise ValidationError(str(error)) from error
        return Response(status=status.HTTP_204_NO_CONTENT)
