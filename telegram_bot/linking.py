"""We store a digest and derive a shareable code from a random nonce plus the server secret."""

import hashlib
import re
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import TelegramLink, TelegramLinkCode

INVALID_CODE = "Код недействителен, уже использован или истёк."


def _code(record):
    signature = salted_hmac("tripforge.telegram.v1", str(record.pk), algorithm="sha256")
    return signature.hexdigest()[:24]


def _digest(code):
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def active_code(user):
    record = TelegramLinkCode.objects.filter(user=user, expires_at__gt=timezone.now(), used_at__isnull=True).first()
    if record is None:
        return None
    code = _code(record)
    return code if constant_time_compare(record.digest, _digest(code)) else None


@transaction.atomic
def issue_code(user):
    account = get_user_model().objects.select_for_update().get(pk=user.pk, is_active=True)
    if TelegramLink.objects.filter(user=account).exists():
        return
    TelegramLinkCode.objects.filter(user=account).delete()
    record = TelegramLinkCode(id=uuid.uuid4(), user=account, expires_at=timezone.now() + timedelta(minutes=10))
    record.digest = _digest(_code(record))
    record.save(force_insert=True)


def consume_code(code, telegram_id):
    if not re.fullmatch(r"[a-f0-9]{24}", code):
        raise ValueError(INVALID_CODE)
    record = TelegramLinkCode.objects.filter(digest=_digest(code)).first()
    # The digest verifies the issued code across web and bot processes.
    # Expiry, revocation and one-time use are enforced by the database.
    if record is None:
        raise ValueError(INVALID_CODE)
    try:
        with transaction.atomic():
            account = get_user_model().objects.select_for_update().filter(pk=record.user_id, is_active=True).first()
            if account is None:
                raise ValueError(INVALID_CODE)
            now = timezone.now()
            changed = TelegramLinkCode.objects.filter(
                pk=record.pk, expires_at__gt=now, used_at__isnull=True,
            ).update(used_at=now)
            if not changed:
                raise ValueError(INVALID_CODE)
            TelegramLink.objects.create(user=account, telegram_id=telegram_id)
    except IntegrityError:
        raise ValueError("Аккаунт уже привязан. Сначала отмените текущую привязку.") from None


@transaction.atomic
def unlink(user):
    account = get_user_model().objects.select_for_update().get(pk=user.pk)
    TelegramLinkCode.objects.filter(user=account).delete()
    TelegramLink.objects.filter(user=account).delete()
