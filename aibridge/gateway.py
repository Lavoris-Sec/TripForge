"""Queue AI prompts for the bridge console, wait for answers and apply them.

Every request has a deadline. A console that takes a request holds a short lease; if it disappears,
the request returns to the queue. When the deadline passes, the waiting side falls back to its usual
rules, so the site never hangs on a person who stepped away.
"""

import json
from datetime import timedelta
from time import monotonic, sleep

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import handlers, prompting
from .models import AIRequest, ConsoleHeartbeat
from .schema import AnswerError, parse_answer

ONLINE = timedelta(seconds=20)
LEASE = timedelta(minutes=5)
POLL_SECONDS = 1.0
MAX_REJECTED = 20
Status = AIRequest.Status
Kind = AIRequest.Kind
SYNC_KINDS = {Kind.EXTRACT, Kind.DESCRIBE}


class BridgeUnavailable(Exception):
    """No answer arrived through the bridge in time, or the bridge is switched off."""


def enabled():
    return settings.TRIPFORGE_BRIDGE_ENABLED


def console_online():
    return enabled() and ConsoleHeartbeat.objects.filter(seen_at__gt=timezone.now() - ONLINE).exists()


def heartbeat(name, *, autopilot=False, version=""):
    ConsoleHeartbeat.objects.update_or_create(
        name=(name or "console")[:60],
        defaults={"seen_at": timezone.now(), "autopilot": bool(autopilot), "version": str(version)[:20]},
    )


def sweep():
    """Expire overdue requests and return abandoned leases to the queue."""
    now = timezone.now()
    AIRequest.objects.filter(status=Status.CLAIMED, lease_until__lt=now, deadline_at__gt=now).update(
        status=Status.PENDING, claimed_by="", claim_key="", lease_until=None,
    )
    for request in AIRequest.objects.filter(status__in=AIRequest.OPEN, deadline_at__lte=now):
        if AIRequest.objects.filter(pk=request.pk, status__in=AIRequest.OPEN).update(
            status=Status.EXPIRED, error="Ответ не пришёл до срока.",
        ):
            handlers.expire(request)


def submit(kind, prompt, *, title, schema=None, seconds, trip=None, run=None, user=None, context=None,
           needs_web=False, needs_check=False):
    return AIRequest.objects.create(
        kind=kind, title=title[:200], prompt=prompt, schema=schema or {}, context=context or {},
        trip=trip, run=run, requested_by=user, needs_web=needs_web, needs_check=needs_check,
        deadline_at=timezone.now() + timedelta(seconds=max(seconds, 1)),
    )


def ask(kind, system, data, schema, *, title, seconds=None, trip=None, run=None, user=None, context=None):
    """Queue a prompt and block until the console returns a valid answer or the deadline passes."""
    if not console_online():
        raise BridgeUnavailable("Консоль моста не запущена.")
    seconds = settings.TRIPFORGE_BRIDGE_WAIT_SECONDS if seconds is None else seconds
    request = submit(kind, prompting.render(system, data, schema), title=title, schema=schema, seconds=seconds,
                     trip=trip, run=run, user=user, context=context)
    finish = monotonic() + seconds
    while True:
        current = AIRequest.objects.filter(pk=request.pk).values("status", "answer", "error").first()
        if current is None:
            raise BridgeUnavailable("Запрос удалён.")
        if current["status"] == Status.ANSWERED:
            AIRequest.objects.filter(pk=request.pk).update(status=Status.DONE)
            return current["answer"]
        if current["status"] in (Status.FAILED, Status.EXPIRED, Status.CANCELLED):
            raise BridgeUnavailable(current["error"] or "Запрос закрыт без ответа.")
        if monotonic() >= finish:
            if AIRequest.objects.filter(pk=request.pk, status__in=AIRequest.OPEN).update(
                status=Status.EXPIRED, error="Ответ не пришёл до срока.",
            ):
                raise BridgeUnavailable("Ответ через консоль не пришёл вовремя.")
            continue
        sleep(POLL_SECONDS)


def open_requests():
    sweep()
    return AIRequest.objects.filter(status__in=AIRequest.OPEN).select_related("trip").order_by("created_at")


@transaction.atomic
def claim(request_id, console, console_key):
    request = AIRequest.objects.select_for_update().filter(pk=request_id).first()
    now = timezone.now()
    if not console_key:
        raise AnswerError(["Обновите и перезапустите консоль TripForge."])
    if request is None or request.status not in AIRequest.OPEN or request.deadline_at <= now:
        raise AnswerError(["Запрос уже закрыт."])
    if (request.status == Status.CLAIMED and request.claim_key
            and request.claim_key != console_key and request.lease_until > now):
        raise AnswerError([f"Запрос уже взят консолью «{request.claimed_by}»."])
    request.status, request.claimed_by = Status.CLAIMED, console[:60]
    request.claim_key = console_key
    request.claimed_at = request.claimed_at or now
    request.lease_until = min(now + LEASE, request.deadline_at)
    request.save(update_fields=["status", "claimed_by", "claim_key", "claimed_at", "lease_until"])
    return request


def release(request_id, console_key):
    now = timezone.now()
    if not console_key or not AIRequest.objects.filter(
        pk=request_id, status=Status.CLAIMED, claim_key=console_key, lease_until__gt=now, deadline_at__gt=now,
    ).update(status=Status.PENDING, claimed_by="", claim_key="", lease_until=None):
        raise AnswerError(["Сначала возьмите запрос в этой консоли."])


def _require_active_claim(request, console_key):
    if (not console_key or request.status != Status.CLAIMED or request.claim_key != console_key
            or request.lease_until is None or request.lease_until <= timezone.now()):
        raise AnswerError(["Сначала возьмите запрос в этой консоли."])


@transaction.atomic
def cancel(request_id, reason, *, console_key=None):
    """Cancel an obsolete task internally or check the claim for a console action."""
    request = AIRequest.objects.select_for_update().filter(pk=request_id).first()
    if request is None or request.status not in AIRequest.OPEN:
        return False
    if console_key is not None:
        if request.deadline_at <= timezone.now():
            return False
        _require_active_claim(request, console_key)
    request.status, request.error = Status.CANCELLED, reason[:500]
    request.save(update_fields=["status", "error"])
    handlers.expire(request)
    return True


def answer(request_id, text, *, console_key, verified=False):
    """Check the pasted answer and, for background kinds, apply it. Raises AnswerError with readable reasons."""
    failure = None
    with transaction.atomic():
        request = AIRequest.objects.select_for_update().filter(pk=request_id).first()
        if request is None or request.status not in AIRequest.OPEN:
            raise AnswerError(["Запрос уже закрыт: время вышло, его отменили или ответ уже принят."])
        if request.deadline_at <= timezone.now():
            raise AnswerError(["Срок ответа истёк. TripForge продолжил без этого ответа."])
        _require_active_claim(request, console_key)
        if request.needs_check and not verified:
            raise AnswerError(["Отметьте, что сверили ссылки и цены с первоисточниками."])
        try:
            value = parse_answer(text if isinstance(text, str) else json.dumps(text, ensure_ascii=False),
                                 request.schema)
            notes = [] if request.kind in SYNC_KINDS else handlers.apply(request, value, verified=verified)
        except AnswerError as error:
            failure = error
        except ValueError as error:
            failure = AnswerError([line for line in str(error).splitlines() if line] or ["Ответ не подошёл."])
        if failure is not None:
            request.rejected_answers = min(request.rejected_answers + 1, 999)
            request.save(update_fields=["rejected_answers"])
        else:
            request.answer, request.answered_at = value, timezone.now()
            request.status = Status.ANSWERED if request.kind in SYNC_KINDS else Status.DONE
            request.error = "\n".join(notes)[:2000]
            request.save(update_fields=["answer", "answered_at", "status", "error"])
    if failure is not None:
        raise failure
    return request, notes
