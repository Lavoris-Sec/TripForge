"""Six-digit codes delivered to the linked Telegram chat.

The database never stores the code: both the web process and the bot derive it from the
record id and SECRET_KEY, so the bot can deliver a code the web issued and vice versa.
Six digits are enough because every code allows only a few attempts and lives minutes.
"""

import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import TelegramCode, TelegramLink

LIFETIME = timedelta(minutes=10)
RESEND_AFTER = timedelta(seconds=60)
HOURLY_LIMIT = 6
MAX_ATTEMPTS = 5

INVALID = "Код не подошёл. Проверьте цифры в последнем сообщении бота."
EXPIRED = "Срок кода истёк или он уже использован. Запросите новый код."
EXHAUSTED = "Слишком много неверных попыток. Запросите новый код."

TEXTS = {
    TelegramCode.Purpose.RESET: (
        "Код для сброса пароля TripForge: {pretty}\n\n"
        "Введите его на сайте в течение 10 минут. Никому не сообщайте код, даже если вам пишут от имени TripForge.\n"
        "Если вы не просили сбросить пароль, ничего не делайте: пароль останется прежним."
    ),
    TelegramCode.Purpose.UNLINK: (
        "Код для отвязки Telegram от TripForge: {pretty}\n\n"
        "Введите его в профиле в течение 10 минут. Если вы не отвязываете Telegram, ничего не делайте "
        "и смените пароль: кто-то вошёл в ваш аккаунт."
    ),
}


def code_for(record):
    digest = salted_hmac("tripforge.telegram.code.v1", f"{record.pk}:{record.purpose}", algorithm="sha256")
    return f"{int(digest.hexdigest(), 16) % 1_000_000:06d}"


def pretty(code):
    return f"{code[:3]} {code[3:]}"


def normalize(text):
    digits = "".join(char for char in str(text) if char.isdigit())
    return digits if len(digits) == 6 else None


@transaction.atomic
def issue(link, purpose):
    """Create a fresh code unless one was sent a moment ago. Returns the record or None."""
    link = TelegramLink.objects.select_for_update().get(pk=link.pk)
    now = timezone.now()
    recent = TelegramCode.objects.filter(link=link, purpose=purpose, created_at__gte=now - timedelta(hours=1))
    if recent.filter(created_at__gt=now - RESEND_AFTER).exists() or recent.count() >= HOURLY_LIMIT:
        return None
    # A new code replaces the previous one, so only the latest message in the chat works.
    TelegramCode.objects.filter(link=link, purpose=purpose, used_at__isnull=True).update(used_at=now)
    return TelegramCode.objects.create(
        id=uuid.uuid4(), link=link, purpose=purpose, created_at=now, expires_at=now + LIFETIME,
    )


def expired(record):
    return record.expires_at <= timezone.now()


def seconds_until_resend(link, purpose):
    last = TelegramCode.objects.filter(link=link, purpose=purpose).order_by("-created_at").first()
    if last is None:
        return 0
    return max(0, int((last.created_at + RESEND_AFTER - timezone.now()).total_seconds()))


def verify(link, purpose, text):
    """Spend one attempt and consume the code on success. Raises ValueError with a message for people."""
    record, error = _check(link, purpose, text)
    if error:
        raise ValueError(error)
    return record


@transaction.atomic
def _check(link, purpose, text):
    # Returns instead of raising so the spent attempt is committed together with the answer.
    record = (TelegramCode.objects.select_for_update()
              .filter(link=link, purpose=purpose).order_by("-created_at").first())
    now = timezone.now()
    if record is None or record.used_at or record.expires_at <= now:
        return None, EXPIRED
    if record.attempts >= MAX_ATTEMPTS:
        return None, EXHAUSTED
    code = normalize(text)
    if code is None or not constant_time_compare(code, code_for(record)):
        TelegramCode.objects.filter(pk=record.pk).update(attempts=F("attempts") + 1)
        left = MAX_ATTEMPTS - record.attempts - 1
        return None, EXHAUSTED if left <= 0 else f"{INVALID} Осталось попыток: {left}."
    TelegramCode.objects.filter(pk=record.pk).update(used_at=now)
    return record, None


def message(record):
    code = code_for(record)
    return TEXTS[record.purpose].format(pretty=pretty(code)), code


def _undelivered():
    now = timezone.now()
    return TelegramCode.objects.filter(
        sent_at__isnull=True, used_at__isnull=True, expires_at__gt=now,
    ).filter(Q(send_attempted_at__isnull=True) | Q(send_attempted_at__lte=now - timedelta(seconds=45)))


def pending_ids():
    return list(_undelivered().order_by("created_at").values_list("pk", flat=True)[:20])


def claim_delivery(record_id):
    """Take a code for sending so the web and the bot never send it twice at once."""
    if not _undelivered().filter(pk=record_id).update(send_attempted_at=timezone.now()):
        return None
    record = TelegramCode.objects.select_related("link").get(pk=record_id)
    text, code = message(record)
    return record.link.telegram_id, text, code


def mark_sent(record_id):
    TelegramCode.objects.filter(pk=record_id).update(sent_at=timezone.now())
