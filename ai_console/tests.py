"""The console talks to a real running site here, the way it does on a laptop."""

import json
import threading
import urllib.error
import urllib.request
from datetime import timedelta
from http.server import ThreadingHTTPServer

from django.test import LiveServerTestCase, SimpleTestCase, override_settings
from django.utils import timezone

from aibridge import gateway, prompting
from aibridge.models import AIRequest

from .console import ConsoleState, make_handler, read_env
from .link import LinkError, SiteLink

TOKEN = "console-test-token-0123456789abcdef"
SCHEMA = {"type": "object", "properties": {"destination": {"type": ["string", "null"]}},
          "required": ["destination"], "additionalProperties": False}


@override_settings(TRIPFORGE_BRIDGE_ENABLED=True, TRIPFORGE_BRIDGE_TOKEN=TOKEN, SECURE_SSL_REDIRECT=False)
class ConsoleAgainstSiteTests(LiveServerTestCase):
    def test_full_cycle_with_cyrillic_console_name(self):
        link = SiteLink(self.live_server_url, TOKEN, "ноутбук Фури")
        self.assertTrue(link.health()["ok"])
        request = gateway.submit(AIRequest.Kind.DESCRIBE, prompting.render("Разбери.", {}, SCHEMA),
                                 title="Разбор описания", schema=SCHEMA, seconds=300)
        listed = link.requests()["requests"]
        self.assertEqual([item["id"] for item in listed], [str(request.pk)])
        detail = link.claim(request.pk)
        self.assertEqual(detail["claimed_by"], "ноутбук Фури")
        with self.assertRaises(LinkError) as caught:
            link.answer(request.pk, '{"destination": 5}', None)
        self.assertEqual(caught.exception.problems, ["ответ.destination: ожидается строка или null"])
        self.assertTrue(link.answer(request.pk, 'Ответ:\n```json\n{"destination": "Казань"}\n```', None)["ok"])
        request.refresh_from_db()
        self.assertEqual(request.status, AIRequest.Status.ANSWERED)

    def test_wrong_token_is_explained(self):
        with self.assertRaises(LinkError) as caught:
            SiteLink(self.live_server_url, "wrong-token-wrong-token-wrong", "x").health()
        self.assertIn("ключ", str(caught.exception).lower())

    def test_only_the_current_console_can_finish_or_return_a_request(self):
        first = SiteLink(self.live_server_url, TOKEN, "ноутбук")
        second = SiteLink(self.live_server_url, TOKEN, "ноутбук")
        request = gateway.submit(AIRequest.Kind.DESCRIBE, "Промпт", title="Разбор", schema=SCHEMA, seconds=300)
        answer = '{"destination": "Гродно"}'
        first.claim(request.pk)

        for action, args in [(second.answer, (answer, False)), (second.release, ()), (second.cancel, ("Причина",))]:
            with self.subTest(action=action.__name__), self.assertRaises(LinkError):
                action(request.pk, *args)

        AIRequest.objects.filter(pk=request.pk).update(lease_until=timezone.now() - timedelta(seconds=1))
        with self.assertRaises(LinkError):
            first.answer(request.pk, answer, False)
        second.claim(request.pk)
        with self.assertRaises(LinkError):
            first.cancel(request.pk, "Причина")
        self.assertTrue(second.release(request.pk)["ok"])
        first.claim(request.pk)
        self.assertTrue(first.answer(request.pk, answer, False)["ok"])


class LocalWindowTests(SimpleTestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), None)
        port = self.server.server_address[1]
        state = ConsoleState(SiteLink("http://127.0.0.1:9", TOKEN, "test"))
        self.server.RequestHandlerClass = make_handler(state, "local-key", port)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def fetch(self, path, headers=None, data=None):
        request = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        try:
            with self.opener.open(request, timeout=5) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    def test_page_carries_key_and_api_requires_it(self):
        status, body = self.fetch("/")
        self.assertEqual(status, 200)
        self.assertIn(b'content="local-key"', body)
        self.assertEqual(self.fetch("/api/state")[0], 403)
        status, body = self.fetch("/api/state", {"X-Console-Key": "local-key"})
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)["connected"])

    def test_other_sites_cannot_drive_the_console(self):
        # DNS rebinding arrives with a foreign Host header; a cross-site form cannot set the key header.
        self.assertEqual(self.fetch("/", {"Host": "evil.example"})[0], 403)
        self.assertEqual(self.fetch("/api/refresh", data=b"{}")[0], 403)
        self.assertEqual(self.fetch("/static/../console.py")[0], 404)

    def test_reads_env_files_without_exporting_them(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "console.env"
            path.write_text('# comment\nCONSOLE_NAME="ноутбук"\nTRIPFORGE_BRIDGE_TOKEN=abc\n', encoding="utf-8")
            self.assertEqual(read_env(path), {"CONSOLE_NAME": "ноутбук", "TRIPFORGE_BRIDGE_TOKEN": "abc"})
