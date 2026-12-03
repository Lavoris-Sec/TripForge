"""Membership rules and atomic writes shared by future Django and API entry points."""

import hashlib
import re
import uuid
from datetime import timedelta

from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import Invitation, MemberStatus, Trip, TripMember, TripRole

INVITATION_TTL = timedelta(days=2)
TOKEN = re.compile(r"[a-f0-9]{64}")


def memberships_for(user):
    return TripMember.objects.filter(user=user, status=MemberStatus.ACTIVE)


def trip_membership(user, trip_id, *, organizer=False):
    permitted = memberships_for(user).select_related("trip")
    if organizer:
        permitted = permitted.filter(role=TripRole.ORGANIZER)
    return get_object_or_404(permitted, trip_id=trip_id)


def lock_trip_for(user, trip_id, *, organizer=False):
    """Lock the parent row before a write. Recheck membership once the lock is held."""
    trip_membership(user, trip_id, organizer=organizer)
    get_object_or_404(Trip.objects.select_for_update(), pk=trip_id)
    return trip_membership(user, trip_id, organizer=organizer)


@transaction.atomic
def create_trip(user, form):
    trip = form.save()
    TripMember.objects.create(trip=trip, user=user, role=TripRole.ORGANIZER)
    save_verified_points(trip, form.verified_points)
    return trip


def save_verified_points(trip, points):
    if not points:
        return
    from itineraries.models import Journey

    journey, _ = Journey.objects.get_or_create(trip=trip)
    fields = {"route": {}, "point_sources": dict(journey.point_sources)}
    for role, ((longitude, latitude), source) in points.items():
        fields.update({f"{role}_latitude": latitude, f"{role}_longitude": longitude})
        fields["point_sources"][role] = {"source": source, "precision": "building"}
    Journey.objects.filter(pk=journey.pk).update(**fields)


def invitation_token(invitation):
    # Derive the link on demand so the database does not store a reusable token.
    return salted_hmac("tripforge.invitation.v1", str(invitation.pk), algorithm="sha256").hexdigest()


def _token_hash(token):
    if not TOKEN.fullmatch(token):
        raise Http404
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def usable_invitations():
    return Invitation.objects.filter(
        expires_at__gt=timezone.now(), used_at__isnull=True, revoked_at__isnull=True,
    )


def shareable_invitations(trip):
    for invitation in usable_invitations().filter(trip=trip).order_by("expires_at", "pk"):
        token = invitation_token(invitation)
        if _token_hash(token) == invitation.token_hash:
            yield invitation, token


@transaction.atomic
def create_invitation(user, trip_id):
    membership = lock_trip_for(user, trip_id, organizer=True)
    invitation = Invitation(id=uuid.uuid4(), trip=membership.trip, expires_at=timezone.now() + INVITATION_TTL)
    invitation.token_hash = _token_hash(invitation_token(invitation))
    invitation.save(force_insert=True)


@transaction.atomic
def revoke_invitation(user, trip_id, invitation_id):
    membership = lock_trip_for(user, trip_id, organizer=True)
    if not usable_invitations().filter(trip=membership.trip, pk=invitation_id).update(revoked_at=timezone.now()):
        raise Http404


@transaction.atomic
def revoke_membership(user, trip_id, membership_id):
    membership = lock_trip_for(user, trip_id, organizer=True)
    changed = TripMember.objects.filter(
        trip=membership.trip, pk=membership_id, role=TripRole.MEMBER, status=MemberStatus.ACTIVE,
    ).update(status=MemberStatus.REVOKED)
    if not changed:
        raise Http404


def find_invitation(token):
    invitation = get_object_or_404(usable_invitations(), token_hash=_token_hash(token))
    if not constant_time_compare(token, invitation_token(invitation)):
        raise Http404
    return invitation


def accept_invitation(user, token):
    invitation = find_invitation(token)
    with transaction.atomic():
        get_object_or_404(Trip.objects.select_for_update(), pk=invitation.trip_id)
        if memberships_for(user).filter(trip_id=invitation.trip_id).exists():
            return invitation.trip_id, False
        changed = usable_invitations().filter(pk=invitation.pk).update(used_at=timezone.now())
        if not changed:
            raise Http404
        TripMember.objects.update_or_create(
            trip_id=invitation.trip_id, user=user,
            defaults={"role": TripRole.MEMBER, "status": MemberStatus.ACTIVE},
        )
        return invitation.trip_id, True
