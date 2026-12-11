"""Run queued trip generations outside the web request.

The desktop operator and the AI bridge console both keep a worker alive while they are open.
A queued run older than RUN_TTL is failed, so a closed console never leaves a trip waiting forever.
"""

import logging
import threading

from django.db import close_old_connections
from django.http import Http404
from django.utils import timezone

from .models import PipelineRun

logger = logging.getLogger(__name__)
_worker_lock = threading.Lock()
_worker = None


def process_next():
    from .pipeline import RUN_TTL, generate

    now = timezone.now()
    waiting = PipelineRun.objects.filter(status=PipelineRun.Status.QUEUED)
    waiting.filter(started_at__lt=now - RUN_TTL).update(
        status=PipelineRun.Status.FAILED, finished_at=now, operator_pending=False,
    )
    run = waiting.select_related("requested_by").order_by("started_at").first()
    if run is None:
        return False
    try:
        if not run.requested_by or not run.requested_by.is_active:
            raise Http404
        generate(run.requested_by, run.trip_id, queued_run_id=run.pk)
    except Exception as error:
        logger.warning("Background generation stopped (%s).", type(error).__name__)
        waiting.filter(pk=run.pk).update(status=PipelineRun.Status.FAILED, finished_at=timezone.now(), operator_pending=False)
    return True


def _drain():
    global _worker
    try:
        while True:
            close_old_connections()
            if not process_next():
                break
    except Exception as error:  # A worker must never take the web process down.
        logger.warning("Background worker stopped (%s).", type(error).__name__)
    finally:
        close_old_connections()
        with _worker_lock:
            _worker = None


def kick():
    """Start one daemon thread per process that drains queued runs. Returns True if it started now."""
    global _worker
    if not PipelineRun.objects.filter(status=PipelineRun.Status.QUEUED).exists():
        return False
    with _worker_lock:
        if _worker is not None and _worker.is_alive():
            return False
        _worker = threading.Thread(target=_drain, name="tripforge-generation", daemon=True)
        _worker.start()
    return True
