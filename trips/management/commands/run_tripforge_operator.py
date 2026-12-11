import logging
import threading
import webbrowser

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, close_old_connections
from django.http import Http404
from django.utils import timezone

from trips.models import OperatorHeartbeat, PipelineRun
from trips.operator_service import ACTIVE, draft_snapshot, pending_requests, response_context, submit_desktop
from trips.pipeline import RUN_TTL, generate

logger = logging.getLogger(__name__)


def process_next():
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


class Command(BaseCommand):
    help = "Открыть локальное окно оператора TripForge и запустить фоновый расчёт."

    def handle(self, *args, **options):
        if not settings.TRIPFORGE_OPERATOR_REFINEMENT_ENABLED:
            raise CommandError("Включите TRIPFORGE_OPERATOR_REFINEMENT_ENABLED=1 в локальном .env.")
        try:
            import tkinter as tk
            from tkinter import ttk

            root = tk.Tk()
        except (ImportError, RuntimeError) as error:
            raise CommandError("Для окна оператора требуется доступный Tkinter.") from error
        except tk.TclError as error:
            raise CommandError("Не удалось открыть окно оператора в текущем сеансе.") from error

        root.title("TripForge — оператор")
        root.minsize(630, 520)
        frame = ttk.Frame(root, padding=16)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Запросы на жильё").pack(anchor="w")
        jobs = tk.Listbox(frame, height=5, exportselection=False)
        jobs.pack(fill="x", pady=(5, 12))
        ttk.Label(frame, text="Запрос для Gemini").pack(anchor="w")
        prompt = tk.Text(frame, height=7, wrap="word", state="disabled")
        prompt.pack(fill="both", expand=True)
        tools = ttk.Frame(frame)
        tools.pack(fill="x", pady=6)
        ttk.Label(frame, text="Ответ JSON").pack(anchor="w")
        answer = tk.Text(frame, height=8, wrap="word", undo=True)
        answer.pack(fill="both", expand=True)
        verified = tk.BooleanVar()
        ttk.Checkbutton(frame, text="Я сверил сведения с первоисточниками", variable=verified).pack(anchor="w", pady=5)
        actions = ttk.Frame(frame)
        actions.pack(fill="x")
        status = tk.StringVar(value="Ожидаем запросы.")
        ttk.Label(frame, textvariable=status, wraplength=590, justify="left").pack(anchor="w", pady=(8, 0))

        selected = None
        snapshot = None
        cached_answers = {}
        visible = []
        stop = threading.Event()

        def display(text):
            prompt.configure(state="normal")
            prompt.delete("1.0", "end")
            prompt.insert("1.0", text)
            prompt.configure(state="disabled")

        def refresh():
            nonlocal visible
            try:
                close_old_connections()
                OperatorHeartbeat.objects.update_or_create(pk=1, defaults={"seen_at": timezone.now()})
                current = list(pending_requests())
                keys = [(run.pk, run.status) for run in current]
                if keys != [(run.pk, run.status) for run in visible]:
                    visible = current
                    jobs.delete(0, "end")
                    for index, run in enumerate(current):
                        trip = run.trip
                        stage = "расчёт идёт" if run.status in ACTIVE else "можно отправить ответ"
                        jobs.insert("end", f"{trip.search_city} · {trip.start_date:%d.%m}–{trip.end_date:%d.%m} · {stage}")
                        if run.pk == selected:
                            jobs.selection_set(index)
                    if selected and all(run.pk != selected for run in current):
                        status.set("Задача больше не в очереди. Вставленный ответ сохранён в окне.")
                    elif selected is None and current:
                        jobs.selection_set(0)
                        choose(None)
            except DatabaseError:
                status.set("База временно недоступна. Проверяем подключение.")
            if not stop.is_set():
                root.after(2000, refresh)

        def choose(_event):
            nonlocal selected, snapshot
            if not jobs.curselection():
                return
            run = visible[jobs.curselection()[0]]
            if selected != run.pk:
                if selected:
                    cached_answers[selected] = answer.get("1.0", "end-1c")
                answer.delete("1.0", "end")
                answer.insert("1.0", cached_answers.get(run.pk, ""))
                verified.set(False)
            selected = run.pk
            snapshot = draft_snapshot(run.trip, run)
            display(response_context(run.trip, "housing"))
            status.set("Запрос выбран. Ответ можно подготовить во время расчёта.")

        def copy():
            text = prompt.get("1.0", "end-1c")
            if text:
                root.clipboard_clear()
                root.clipboard_append(text)
                status.set("Запрос скопирован.")

        def paste():
            try:
                text = root.clipboard_get()
            except tk.TclError:
                status.set("В буфере обмена нет текста.")
                return
            if len(text) > 16000:
                status.set("Ответ слишком длинный. Скопируйте только JSON.")
                return
            answer.delete("1.0", "end")
            answer.insert("1.0", text)

        def submit(dismiss=False):
            nonlocal selected
            if selected is None:
                status.set("Выберите запрос в списке.")
                return
            try:
                rejected, pending = submit_desktop(
                    selected, snapshot, answer.get("1.0", "end-1c"), verified=verified.get(), dismiss=dismiss,
                )
            except (Http404, ValueError, DatabaseError) as error:
                status.set(str(error) if isinstance(error, ValueError) else "Не удалось сохранить ответ. Повторите попытку.")
                return
            message = "Уточнение завершено." if not pending else "Сведения сохранены. Подходящая комбинация пока не найдена."
            if rejected:
                message += "\n" + "\n".join(rejected[:3])
            status.set(message)
            if not pending:
                cached_answers.pop(selected, None)
                selected = None
                answer.delete("1.0", "end")
                display("")
                verified.set(False)

        def work():
            while not stop.is_set():
                close_old_connections()
                try:
                    if not process_next():
                        stop.wait(1)
                except DatabaseError:
                    stop.wait(2)
            close_old_connections()

        jobs.bind("<<ListboxSelect>>", choose)
        for parent, label, action in (
            (tools, "Скопировать запрос", copy),
            (tools, "Открыть Gemini", lambda: webbrowser.open("https://gemini.google.com/app")),
            (tools, "Вставить ответ", paste),
            (actions, "Отправить в TripForge", submit),
            (actions, "Завершить без результата", lambda: submit(dismiss=True)),
        ):
            ttk.Button(parent, text=label, command=action).pack(side="left", padx=(0, 6))

        threading.Thread(target=work).start()
        try:
            refresh()
            root.mainloop()
        finally:
            stop.set()
