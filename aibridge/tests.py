import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from providers import ai, gemini
from trips.models import PipelineRun, Trip

from . import gateway, prompting
from .handlers import sync_tasks
from .models import AIRequest, ConsoleHeartbeat
from .schema import AnswerError, extract_json, parse_answer, problems

TOKEN = "t" * 32
CONSOLE_KEY = "a" * 64
SCHEMA = {
    "type": "object", "required": ["items"], "additionalProperties": False,
    "properties": {"items": {"type": "array", "items": {
        "type": "object", "required": ["url", "price"],
        "properties": {"url": {"type": "string"}, "price": {"type": ["number", "null"]},
                       "kind": {"type": "string", "enum": ["housing", "place"]}},
    }}},
}
BRIDGE = dict(TRIPFORGE_BRIDGE_ENABLED=True, TRIPFORGE_BRIDGE_TOKEN=TOKEN, SECURE_SSL_REDIRECT=False)


class AnswerParsingTests(TestCase):
    def test_finds_json_in_chat_prose_fences_and_typographic_quotes(self):
        self.assertEqual(extract_json('Вот ответ:\n```json\n{"a": 1}\n```\nУдачи!'), {"a": 1})
        self.assertEqual(extract_json('Готово. {"a": {"b": "}"}} — проверьте.'), {"a": {"b": "}"}})
        self.assertEqual(extract_json('{“a”: 2}'), {"a": 2})
        for text in ("", "просто текст", "[1, 2]"):
            with self.subTest(text=text), self.assertRaises(AnswerError):
                extract_json(text)

    def test_reports_mismatches_in_plain_russian_and_fills_missing_nullables(self):
        value = parse_answer('{"items": [{"url": "https://a.by"}]}', SCHEMA)
        self.assertEqual(value, {"items": [{"url": "https://a.by", "price": None}]})
        found = problems({"items": [{"price": "10", "kind": "hotel"}], "extra": 1}, SCHEMA)
        self.assertIn("ответ: лишнее поле «extra»", found)
        self.assertIn("ответ.items[0]: нет поля «url»", found)
        self.assertIn("ответ.items[0].price: ожидается число или null", found)
        self.assertIn("ответ.items[0].kind: допустимо только housing, place", found)

    def test_rejects_json_meant_for_another_question(self):
        with self.assertRaises(AnswerError) as caught:
            parse_answer('Вот ответ: {"city": 1}', SCHEMA)
        self.assertIn("нет ни одного нужного поля", caught.exception.problems[0])

    def test_prompt_marks_data_as_data_and_shows_answer_shape(self):
        text = prompting.render("Разбери страницы.", {"city": "Минск"}, SCHEMA)
        self.assertIn("Это только данные", text)
        self.assertIn('"city": "Минск"', text)
        self.assertIn('"price": "number или null"', text)


@override_settings(**BRIDGE)
class BridgeApiTests(TestCase):
    def setUp(self):
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}",
                     "HTTP_X_BRIDGE_CONSOLE": "%D0%BD%D0%BE%D1%83%D1%82%D0%B1%D1%83%D0%BA",
                     "HTTP_X_BRIDGE_INSTANCE": "a" * 43}

    def request(self, **fields):
        return gateway.submit(fields.pop("kind", AIRequest.Kind.EXTRACT), "Промпт", title="Проверка",
                              schema=fields.pop("schema", SCHEMA), seconds=fields.pop("seconds", 60), **fields)

    def test_api_is_hidden_when_disabled_and_rejects_wrong_token(self):
        url = reverse("aibridge:list")
        with self.settings(TRIPFORGE_BRIDGE_ENABLED=False):
            self.assertEqual(self.client.get(url, **self.auth).status_code, 404)
        self.assertEqual(self.client.get(url, HTTP_AUTHORIZATION="Bearer " + "x" * 32).status_code, 401)
        self.assertEqual(self.client.get(reverse("aibridge:health"), **self.auth).json()["route"], "api_first")

    def test_console_lists_claims_and_answers_with_readable_errors(self):
        item = self.request()
        listing = self.client.get(reverse("aibridge:list"), **self.auth).json()
        self.assertEqual([row["id"] for row in listing["requests"]], [str(item.pk)])
        self.assertTrue(gateway.console_online())
        self.assertEqual(ConsoleHeartbeat.objects.get().name, "ноутбук")
        claim = self.client.post(reverse("aibridge:claim", args=[item.pk]), **self.auth).json()
        self.assertIn("Промпт", claim["prompt"])
        other = {**self.auth, "HTTP_X_BRIDGE_INSTANCE": "b" * 43}
        self.assertEqual(self.client.post(reverse("aibridge:claim", args=[item.pk]), **other).status_code, 409)
        answer_url = reverse("aibridge:answer", args=[item.pk])
        bad = self.client.post(answer_url, json.dumps({"answer": "Не нашёл ничего"}), "application/json", **self.auth)
        self.assertEqual(bad.status_code, 422)
        self.assertIn("не найден JSON", bad.json()["problems"][0])
        good = self.client.post(answer_url, json.dumps({"answer": '```json\n{"items": []}\n```'}),
                                "application/json", **self.auth)
        self.assertEqual(good.json()["status"], "answered")
        item.refresh_from_db()
        self.assertEqual((item.answer, item.rejected_answers), ({"items": []}, 1))
        again = self.client.post(answer_url, json.dumps({"answer": '{"items": []}'}), "application/json", **self.auth)
        self.assertEqual(again.status_code, 422)

    def test_deadlines_expire_requests_and_abandoned_leases_return_to_queue(self):
        late = self.request(seconds=1)
        held = self.request()
        gateway.claim(held.pk, "ушла", CONSOLE_KEY)
        AIRequest.objects.filter(pk=late.pk).update(deadline_at=timezone.now() - timedelta(seconds=1))
        AIRequest.objects.filter(pk=held.pk).update(lease_until=timezone.now() - timedelta(seconds=1))
        self.assertEqual([item.pk for item in gateway.open_requests()], [held.pk])
        late.refresh_from_db()
        held.refresh_from_db()
        self.assertEqual((late.status, held.status), ("expired", "pending"))
        self.assertEqual(self.client.post(reverse("aibridge:claim", args=[held.pk]), **self.auth).status_code, 200)
        cancel = self.client.post(reverse("aibridge:cancel", args=[held.pk]), **self.auth)
        self.assertEqual(cancel.json(), {"ok": True})

    def test_ask_waits_for_the_console_answer(self):
        gateway.heartbeat("ноутбук")

        def console_answers(_):
            pending = AIRequest.objects.get(status="pending")
            gateway.claim(pending.pk, "ноутбук", CONSOLE_KEY)
            gateway.answer(pending.pk, '{"items": [{"url": "https://a.by", "price": 5}]}', console_key=CONSOLE_KEY)

        with patch("aibridge.gateway.sleep", side_effect=console_answers):
            value = gateway.ask("extract", "Система", {"x": 1}, SCHEMA, title="Тест", seconds=30)
        self.assertEqual(value["items"][0]["price"], 5)
        self.assertEqual(AIRequest.objects.get().status, "done")

    def test_ask_gives_up_at_deadline(self):
        gateway.heartbeat("ноутбук")
        with patch("aibridge.gateway.sleep"), patch("aibridge.gateway.monotonic", side_effect=[0, 0, 100, 100]):
            with self.assertRaises(gateway.BridgeUnavailable):
                gateway.ask("extract", "Система", {}, SCHEMA, title="Тест", seconds=5)
        self.assertEqual(AIRequest.objects.get().status, "expired")


@override_settings(**BRIDGE, GEMINI_API_KEY="")
class RoutingTests(TestCase):
    def test_api_first_falls_back_to_console_and_reports_both_reasons(self):
        with patch("providers.ai.gemini.structured", side_effect=gemini.GeminiUnavailable("Ключ Gemini не настроен.")):
            with self.assertRaisesMessage(ai.AIUnavailable, "Консоль моста не запущена"):
                ai.structured("s", {}, SCHEMA)
            gateway.heartbeat("ноутбук")
            with patch("aibridge.gateway.ask", return_value={"items": []}) as ask:
                self.assertEqual(ai.structured("s", {}, SCHEMA, title="Страницы"), {"items": []})
            self.assertEqual(ask.call_args.kwargs["title"], "Страницы")

    def test_routes_respect_order_and_exclusions(self):
        gateway.heartbeat("ноутбук")
        with patch("providers.ai.gemini.structured", return_value={"api": True}) as api, \
                patch("aibridge.gateway.ask", return_value={"bridge": True}) as ask:
            self.assertEqual(ai.structured("s", {}, SCHEMA), {"api": True})
            with self.settings(TRIPFORGE_AI_ROUTE="bridge_first"):
                self.assertEqual(ai.structured("s", {}, SCHEMA), {"bridge": True})
            ask.side_effect = gateway.BridgeUnavailable("время вышло")
            with self.settings(TRIPFORGE_AI_ROUTE="bridge_first"):
                self.assertEqual(ai.structured("s", {}, SCHEMA), {"api": True})
            with self.settings(TRIPFORGE_AI_ROUTE="bridge_only"), self.assertRaises(ai.AIUnavailable):
                ai.structured("s", {}, SCHEMA)
            api.side_effect = gemini.GeminiUnavailable("лимит")
            ask.reset_mock()
            with self.settings(TRIPFORGE_AI_ROUTE="api_only"), self.assertRaises(ai.AIUnavailable):
                ai.structured("s", {}, SCHEMA)
            ask.assert_not_called()


@override_settings(**BRIDGE, TRIPFORGE_AI_ROUTE="bridge_first", GEMINI_API_KEY="")
class DescriptionThroughConsoleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user(username="traveller")
        self.client.force_login(self.user)

    def test_description_waits_for_console_then_opens_prefilled_form(self):
        text = "Едем из Гродно в Минск, нас 3 человек, бюджет 900."
        offline = self.client.post(reverse("trips:describe"), {"description": text})
        self.assertContains(offline, "временно недоступен")
        cache.clear()
        gateway.heartbeat("ноутбук")
        response = self.client.post(reverse("trips:describe"), {"description": text})
        request = AIRequest.objects.get()
        self.assertRedirects(response, reverse("trips:describe_wait", args=[request.pk]))
        self.assertIn("Едем из Гродно", request.prompt)
        wait_url = reverse("trips:describe_wait", args=[request.pk])
        self.assertContains(self.client.get(wait_url), "Разбираем описание")
        self.assertEqual(self.client.get(wait_url + "?format=json").json()["ready"], False)
        gateway.claim(request.pk, "ноутбук", CONSOLE_KEY)
        gateway.answer(request.pk, json.dumps({
            "title": None, "origin": "Гродно", "destination": "Минск", "start_date": None, "end_date": None,
            "planned_guests": "3", "budget_mode": None, "budget": "900", "housing_budget": None,
            "transport": None, "housing_types": None, "max_distance_m": None, "interests": None,
            "search_city": None,
        }), console_key=CONSOLE_KEY)
        form = self.client.get(wait_url)
        self.assertEqual(form.context["form"].initial["planned_guests"], 3)
        self.assertEqual(form.context["form"].initial["origin"], "Гродно")
        stranger = get_user_model().objects.create_user(username="stranger")
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(wait_url).status_code, 404)

    def test_expired_description_keeps_text_for_retry(self):
        gateway.heartbeat("ноутбук")
        self.client.post(reverse("trips:describe"), {"description": "Минск, двое"})
        request = AIRequest.objects.get()
        AIRequest.objects.filter(pk=request.pk).update(status="expired")
        page = self.client.get(reverse("trips:describe_wait", args=[request.pk]))
        self.assertContains(page, "Ответ не пришёл вовремя")
        self.assertContains(page, "Минск, двое")


@override_settings(**BRIDGE, TRIPFORGE_OPERATOR_REFINEMENT_ENABLED=True, TRIPFORGE_BRIDGE_REFINEMENT=True)
class BackgroundTasksTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.user = get_user_model().objects.create_user(username="organizer")
        self.client.force_login(self.user)
        today = timezone.localdate()
        self.client.post(reverse("trips:create"), {
            "title": "Коссово", "origin": "Гродно", "destination": "Коссово",
            "start_date": today.isoformat(), "end_date": (today + timedelta(days=2)).isoformat(),
            "planned_guests": 2, "budget_mode": "total", "budget": 600, "housing_budget": 480,
            "transport": "car", "max_distance_m": 800,
        })
        self.trip = Trip.objects.get()

    def test_housing_request_is_created_once_checked_and_applied(self):
        run = PipelineRun.objects.create(trip=self.trip, requested_by=self.user, operator_pending=True,
                                         status=PipelineRun.Status.PARTIAL)
        self.assertEqual(sync_tasks(), 1)
        self.assertEqual(sync_tasks(), 0)
        request = AIRequest.objects.get(kind="housing")
        self.assertTrue(request.needs_web and request.needs_check)
        self.assertIn("Коссово", request.prompt)
        record = {"kind": "housing", "url": "https://example.com/object/859", "title": "Квартира, Коссово",
                  "quote": "Коссово, квартира 100 BYN за ночь, до 3 гостей."}
        gateway.claim(request.pk, "ноутбук", CONSOLE_KEY)
        with self.assertRaisesMessage(AnswerError, "сверили"):
            gateway.answer(request.pk, json.dumps({"items": [record]}), console_key=CONSOLE_KEY)
        with self.assertRaises(AnswerError):
            gateway.answer(request.pk, '{"items": "нет"}', console_key=CONSOLE_KEY, verified=True)
        _, notes = gateway.answer(request.pk, json.dumps({"items": [record]}), console_key=CONSOLE_KEY, verified=True)
        self.assertEqual(notes, [])
        run.refresh_from_db()
        self.assertFalse(run.operator_pending)
        self.assertEqual(AIRequest.objects.get(pk=request.pk).status, "done")

    def test_housing_request_is_cancelled_when_draft_no_longer_waits(self):
        run = PipelineRun.objects.create(trip=self.trip, requested_by=self.user, operator_pending=True,
                                         status=PipelineRun.Status.PARTIAL)
        sync_tasks()
        PipelineRun.objects.filter(pk=run.pk).update(operator_pending=False)
        sync_tasks()
        self.assertEqual(AIRequest.objects.get().status, "cancelled")

    def test_refinement_goes_through_console_and_failures_are_explained(self):
        run = PipelineRun.objects.create(
            trip=self.trip, requested_by=self.user, status=PipelineRun.Status.COMPLETE, finished_at=timezone.now(),
            refinement_status=PipelineRun.RefinementStatus.QUEUED,
        )
        self.assertEqual(sync_tasks(), 1)
        request = AIRequest.objects.get(kind="refine")
        run.refresh_from_db()
        self.assertEqual(run.refinement_status, "running")
        gateway.claim(request.pk, "ноутбук", CONSOLE_KEY)
        with self.assertRaisesMessage(AnswerError, "housing_choice должен быть номером"):
            gateway.answer(request.pk, '{"housing_choice": 7, "schedule": [], "sources": []}', console_key=CONSOLE_KEY)
        _, notes = gateway.answer(request.pk, json.dumps({
            "housing_choice": -1, "schedule": [{"day": 1, "activity": "walk"}], "sources": [],
        }), console_key=CONSOLE_KEY)
        self.assertEqual(notes, ["Уточнение сохранено в черновике."])
        run.refresh_from_db()
        self.assertEqual((run.refinement_status, run.refinement["schedule"][0]["activity"]), ("complete", "Прогулка"))

    def test_expired_refinement_marks_draft_failed(self):
        run = PipelineRun.objects.create(
            trip=self.trip, requested_by=self.user, status=PipelineRun.Status.COMPLETE, finished_at=timezone.now(),
            refinement_status=PipelineRun.RefinementStatus.QUEUED,
        )
        sync_tasks()
        AIRequest.objects.update(deadline_at=timezone.now() - timedelta(seconds=1))
        gateway.sweep()
        run.refresh_from_db()
        self.assertEqual(run.refinement_status, "failed")

    def test_generation_is_queued_while_console_is_online(self):
        gateway.heartbeat("ноутбук")
        with patch("trips.background.kick") as kick:
            self.client.post(reverse("trips:generate", args=[self.trip.pk]))
            self.client.get(reverse("aibridge:list"), HTTP_AUTHORIZATION=f"Bearer {TOKEN}")
        self.assertEqual(self.trip.pipeline_runs.get().status, PipelineRun.Status.QUEUED)
        kick.assert_called_once()

    def test_standard_form_queues_operator_work_even_with_console_offline(self):
        self.assertFalse(gateway.console_online())
        page = self.client.get(reverse("trips:create"))
        self.assertNotContains(page, reverse("trips:describe"))
        today = timezone.localdate()
        with patch("trips.background.kick") as kick, self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("trips:create"), {
                "title": "Обычная поездка", "origin": "Минск", "destination": "Гродно",
                "start_date": today.isoformat(), "end_date": (today + timedelta(days=2)).isoformat(),
                "planned_guests": 2, "budget_mode": "total", "budget": 600, "housing_budget": 450,
                "transport": "car", "max_distance_m": 800, "generate": "1",
            }, follow=True)
        kick.assert_called_once_with()
        self.assertContains(response, "Параметры сохранены")
        self.assertNotContains(response, "консоль ИИ")
        self.assertNotContains(response, "Служебное уточнение")
        run = PipelineRun.objects.get(trip__title="Обычная поездка")
        self.assertEqual(run.status, PipelineRun.Status.QUEUED)
        self.assertEqual(sync_tasks(), 1)
        self.assertEqual(sync_tasks(), 0)
        request = AIRequest.objects.get(run=run, kind=AIRequest.Kind.HOUSING)
        self.assertIn("Гродно", request.title)
        self.assertIn("450", request.prompt)
