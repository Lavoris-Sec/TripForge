"""Token-protected JSON API for the bridge console. Disabled bridge answers 404 everywhere."""

import hashlib
import hmac
import json
import re
from functools import wraps
from urllib.parse import unquote

from django.conf import settings
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import gateway
from .handlers import sync_tasks
from .models import AIRequest
from .schema import AnswerError

MAX_BODY = 80_000
API_VERSION = 1


def _console_name(request):
    name = unquote(request.headers.get("X-Bridge-Console") or "console").strip()
    return "".join(char for char in name if char.isprintable())[:60] or "console"


def _console_key(request):
    value = request.headers.get("X-Bridge-Instance", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        return ""
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def bridge_api(view):
    @csrf_exempt
    @never_cache
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not settings.TRIPFORGE_BRIDGE_ENABLED or not settings.TRIPFORGE_BRIDGE_TOKEN:
            raise Http404
        supplied = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(supplied.encode(), settings.TRIPFORGE_BRIDGE_TOKEN.encode()):
            return JsonResponse({"error": "Неверный ключ консоли. Сверьте TRIPFORGE_BRIDGE_TOKEN."}, status=401)
        if len(request.body) > MAX_BODY:
            return JsonResponse({"error": "Слишком большой запрос."}, status=413)
        return view(request, *args, **kwargs)

    return wrapper


def _body(request):
    try:
        value = json.loads(request.body or b"{}")
    except ValueError:
        value = None
    if not isinstance(value, dict):
        raise AnswerError(["Тело запроса должно быть JSON-объектом."])
    return value


def _summary(item):
    now = timezone.now()
    return {
        "id": str(item.pk), "kind": item.kind, "kind_label": item.get_kind_display(), "title": item.title,
        "status": item.status, "claimed_by": item.claimed_by, "needs_web": item.needs_web,
        "needs_check": item.needs_check, "rejected_answers": item.rejected_answers,
        "created_at": item.created_at.isoformat(), "deadline_at": item.deadline_at.isoformat(),
        "seconds_left": max(0, int((item.deadline_at - now).total_seconds())),
        "trip": item.trip.title if item.trip_id else "",
    }


def _detail(item):
    return {**_summary(item), "prompt": item.prompt, "schema": item.schema}


@bridge_api
@require_http_methods(["GET"])
def health(request):
    return JsonResponse({"ok": True, "version": API_VERSION, "route": settings.TRIPFORGE_AI_ROUTE,
                         "server_time": timezone.now().isoformat()})


@bridge_api
@require_http_methods(["GET"])
def request_list(request):
    gateway.heartbeat(_console_name(request), autopilot=request.GET.get("autopilot") == "1",
                      version=request.headers.get("X-Bridge-Version", ""))
    from trips.background import kick

    sync_tasks()
    kick()
    items = [_summary(item) for item in gateway.open_requests()[:50]]
    recent = AIRequest.objects.exclude(status__in=AIRequest.OPEN).order_by("-created_at")[:10]
    return JsonResponse({"requests": items, "recent": [_summary(item) for item in recent],
                         "server_time": timezone.now().isoformat()})


@bridge_api
@require_http_methods(["GET"])
def request_detail(request, request_id):
    item = AIRequest.objects.select_related("trip").filter(pk=request_id).first()
    if item is None:
        return JsonResponse({"error": "Запрос не найден."}, status=404)
    return JsonResponse(_detail(item))


@bridge_api
@require_http_methods(["POST"])
def request_claim(request, request_id):
    try:
        item = gateway.claim(request_id, _console_name(request), _console_key(request))
    except AnswerError as error:
        return JsonResponse({"error": error.problems[0]}, status=409)
    return JsonResponse(_detail(item))


@bridge_api
@require_http_methods(["POST"])
def request_release(request, request_id):
    try:
        gateway.release(request_id, _console_key(request))
    except AnswerError as error:
        return JsonResponse({"error": error.problems[0]}, status=409)
    return JsonResponse({"ok": True})


@bridge_api
@require_http_methods(["POST"])
def request_cancel(request, request_id):
    try:
        reason = str(_body(request).get("reason") or "Отменено в консоли.")
    except AnswerError:
        reason = "Отменено в консоли."
    try:
        cancelled = gateway.cancel(request_id, reason, console_key=_console_key(request))
    except AnswerError as error:
        return JsonResponse({"error": error.problems[0]}, status=409)
    if not cancelled:
        return JsonResponse({"error": "Запрос уже закрыт."}, status=409)
    return JsonResponse({"ok": True})


@bridge_api
@require_http_methods(["POST"])
def request_answer(request, request_id):
    try:
        body = _body(request)
        answer = body.get("answer")
        if not isinstance(answer, (str, dict)):
            raise AnswerError(["Передайте ответ ИИ в поле answer."])
        item, notes = gateway.answer(request_id, answer, console_key=_console_key(request),
                                     verified=body.get("verified") is True)
    except AnswerError as error:
        return JsonResponse({"ok": False, "problems": error.problems}, status=422)
    return JsonResponse({"ok": True, "status": item.status, "notes": notes})
