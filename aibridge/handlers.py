"""What happens to an answer after the console returns it, and to a request that ran out of time."""

import json

from django.db import transaction
from django.utils import timezone

REFINEMENT_ERRORS = {
    "Invalid refinement": "Нужны ровно три поля: housing_choice, schedule и sources.",
    "Invalid housing choice": "housing_choice должен быть номером варианта из списка plans или -1.",
    "Invalid refinement length": "Слишком длинный ответ: не больше 14 дней и 6 ссылок.",
    "Invalid schedule item": "Каждый день расписания: объект с полями day и activity.",
    "Invalid schedule day": "Номер дня вне поездки или повторяется.",
    "Unknown activity": "activity может быть только walk, meal или free_time.",
    "Invalid source": "Каждая ссылка: объект с одним полем url.",
}


def _housing(request, value, verified):
    from trips.operator_service import submit_desktop

    notes, still_pending = submit_desktop(
        request.run_id, request.context.get("snapshot", {}), json.dumps(value, ensure_ascii=False), verified=verified,
    )
    if still_pending:
        notes = [*notes, "Подходящего жилья пока не хватает: можно прислать ещё варианты новым запросом."]
    return notes


def _refine(request, value, verified):
    from trips import refinement

    facts = request.context.get("facts", {})
    try:
        result = refinement.validate(value, facts)
    except ValueError as error:
        raise ValueError(REFINEMENT_ERRORS.get(str(error), "Ответ не подошёл к черновику.")) from None
    if not refinement.store(request.run_id, request.trip_id, facts, result):
        return ["Черновик уже изменился, поэтому уточнение не применено."]
    return ["Уточнение сохранено в черновике."]


APPLY = {"housing": _housing, "refine": _refine}


def apply(request, value, *, verified):
    handler = APPLY.get(request.kind)
    return handler(request, value, verified) if handler else []


def expire(request):
    if request.kind == "refine" and request.run_id:
        from trips.models import PipelineRun

        PipelineRun.objects.filter(
            pk=request.run_id, refinement_status=PipelineRun.RefinementStatus.RUNNING,
        ).update(refinement_status=PipelineRun.RefinementStatus.FAILED)


def sync_tasks(now=None):
    """Turn background work that needs a person with an AI chat into bridge requests.

    Called while a console polls, so requests appear only when someone can answer them.
    """
    from django.conf import settings

    from trips import operator_service, refinement
    from trips.models import PipelineRun

    from . import gateway, prompting
    from .models import AIRequest

    now = now or timezone.now()
    created = 0
    if settings.TRIPFORGE_OPERATOR_REFINEMENT_ENABLED:
        pending = list(operator_service.pending_requests())
        pending_ids = {run.pk for run in pending}
        for run in pending:
            with transaction.atomic():
                current = PipelineRun.objects.select_for_update().filter(pk=run.pk, operator_pending=True).first()
                if current is None or AIRequest.objects.filter(
                    run=current, kind=AIRequest.Kind.HOUSING, status__in=AIRequest.OPEN,
                ).exists():
                    continue
                trip = current.trip
                gateway.submit(
                    AIRequest.Kind.HOUSING, prompting.render(
                        "Найди в интернете публичные объявления о жилье и места для поездки по условиям ниже. "
                        "Открой каждую страницу и бери данные только из неё.\n\n"
                        + operator_service.response_context(trip, "housing")),
                    title=f"Жильё: {trip.search_city}, {trip.start_date:%d.%m}–{trip.end_date:%d.%m}",
                    schema=HOUSING_SCHEMA, seconds=settings.TRIPFORGE_BRIDGE_TASK_SECONDS, trip=trip, run=current,
                    user=current.requested_by, context={"snapshot": operator_service.draft_snapshot(trip, current)},
                    needs_web=True, needs_check=True,
                )
                created += 1
        stale = AIRequest.objects.filter(kind=AIRequest.Kind.HOUSING, status__in=AIRequest.OPEN)
        for request_id in stale.exclude(run_id__in=pending_ids).values_list("pk", flat=True):
            gateway.cancel(request_id, "Черновик изменился или жильё уже добавлено.")
    if settings.TRIPFORGE_BRIDGE_REFINEMENT:
        queued = PipelineRun.objects.filter(
            refinement_status=PipelineRun.RefinementStatus.QUEUED,
            finished_at__gt=now - refinement.QUEUE_WINDOW,
        ).select_related("trip", "housing_search").order_by("finished_at")[:10]
        for run in queued:
            if run.trip.pipeline_runs.exclude(pk__lte=run.pk).exists():
                PipelineRun.objects.filter(pk=run.pk).update(refinement_status=PipelineRun.RefinementStatus.FAILED)
                continue
            if not PipelineRun.objects.filter(pk=run.pk, refinement_status=PipelineRun.RefinementStatus.QUEUED).update(
                refinement_status=PipelineRun.RefinementStatus.RUNNING, refinement_started_at=now,
            ):
                continue
            facts = refinement.payload(run)
            gateway.submit(
                AIRequest.Kind.REFINE, prompting.render(refinement.prompt(facts), None, refinement.SCHEMA),
                title=f"Уточнить черновик: {run.trip.title}", schema=refinement.SCHEMA,
                seconds=settings.TRIPFORGE_BRIDGE_WAIT_SECONDS * 3, trip=run.trip, run=run,
                user=run.requested_by, context={"facts": facts}, needs_web=not facts["plans"],
            )
            created += 1
    return created


HOUSING_SCHEMA = {
    "type": "object", "required": ["items"],
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "required": ["kind", "url"],
        "properties": {
            "kind": {"type": "string", "enum": ["housing", "place", "deal", "coordinates"]},
            "url": {"type": "string"}, "title": {"type": ["string", "null"]},
            "address": {"type": ["string", "null"]}, "quote": {"type": ["string", "null"]},
            "hours": {"type": ["string", "null"]}, "valid_until": {"type": ["string", "null"]},
            "latitude": {"type": ["number", "null"]}, "longitude": {"type": ["number", "null"]},
        },
    }}},
}
