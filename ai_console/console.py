"""TripForge AI console: a small local window that carries AI prompts between the site and any AI chat.

Run:  python -m ai_console            (from the TripForge folder)
It needs only the Python standard library. The optional autopilot needs Playwright (see README).
"""

import argparse
import json
import os
import secrets
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .link import LinkError, SiteLink, VERSION

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
POLL_SECONDS = 2.5
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml",
                 ".woff2": "font/woff2"}
KEYS = ("TRIPFORGE_SITE_URL", "TRIPFORGE_BRIDGE_TOKEN", "CONSOLE_NAME", "CONSOLE_PORT", "AUTOPILOT_SITE",
        "AUTOPILOT_CDP_URL", "AUTOPILOT_PROFILE_DIR", "AUTOPILOT_BROWSER_CHANNEL", "AUTOPILOT_AUTO_SEND")


def read_env(path):
    values = {}
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_settings(env_file=None):
    """Console settings: environment, then ai_console/console.env, then the site's .env for the shared token."""
    merged = {}
    for source in (read_env(HERE.parent / ".env"), read_env(env_file or HERE / "console.env"), os.environ):
        for key in KEYS:
            if source.get(key):
                merged[key] = source[key]
    port = os.environ.get("TRIPFORGE_PORT") or read_env(HERE.parent / ".env").get("TRIPFORGE_PORT") or "8000"
    merged.setdefault("TRIPFORGE_SITE_URL", f"http://127.0.0.1:{port}")
    merged.setdefault("CONSOLE_NAME", os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "консоль")
    merged.setdefault("CONSOLE_PORT", "8765")
    merged.setdefault("AUTOPILOT_SITE", "gemini")
    return merged


class ConsoleState:
    """Shared between the poller, the local web server and the optional autopilot."""

    def __init__(self, link):
        self.link = link
        self.lock = threading.Lock()
        self.requests, self.recent = [], []
        self.connected, self.error, self.checked_at = False, "", 0.0
        self.autopilot = None
        self.log = []

    def note(self, text):
        with self.lock:
            self.log = [{"at": time.strftime("%H:%M:%S"), "text": text}, *self.log][:40]

    def refresh(self):
        try:
            data = self.link.requests(autopilot=bool(self.autopilot and self.autopilot.enabled))
        except LinkError as error:
            with self.lock:
                self.connected, self.error = False, str(error)
            return
        with self.lock:
            self.connected, self.error = True, ""
            self.requests, self.recent = data.get("requests", []), data.get("recent", [])
            self.checked_at = time.time()

    def snapshot(self):
        with self.lock:
            return {
                "connected": self.connected, "error": self.error, "requests": self.requests, "recent": self.recent,
                "checked_at": self.checked_at, "console": self.link.name, "site": self.link.base[:-len("/bridge/api")],
                "version": VERSION, "log": self.log,
                "autopilot": self.autopilot.status() if self.autopilot else {"available": False},
            }


def poller(state, stop):
    while not stop.is_set():
        state.refresh()
        stop.wait(POLL_SECONDS)


def make_handler(state, key, port):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "TripForgeConsole/" + VERSION

        def log_message(self, *args):
            pass

        def _send(self, status, body, content_type="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                             "connect-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def _trusted(self):
            # Another page in the browser must not drive the console (DNS rebinding, cross-site POST).
            return self.headers.get("Host") in allowed_hosts

        def do_GET(self):
            if not self._trusted():
                return self._send(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
            path = urlsplit(self.path).path
            if path == "/":
                html = (STATIC / "index.html").read_text(encoding="utf-8").replace("{{CONSOLE_KEY}}", key)
                return self._send(HTTPStatus.OK, html.encode("utf-8"), CONTENT_TYPES[".html"])
            if path.startswith("/static/"):
                target = (STATIC / path.removeprefix("/static/")).resolve()
                if target.parent == STATIC and target.suffix in CONTENT_TYPES and target.is_file():
                    return self._send(HTTPStatus.OK, target.read_bytes(), CONTENT_TYPES[target.suffix])
                return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
            if self.headers.get("X-Console-Key") != key:
                return self._send(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
            if path == "/api/state":
                return self._send(HTTPStatus.OK, state.snapshot())
            return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})

        def do_POST(self):
            if not self._trusted() or self.headers.get("X-Console-Key") != key:
                return self._send(HTTPStatus.FORBIDDEN, {"error": "forbidden"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > 100_000:
                return self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Слишком длинный ответ."})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._send(HTTPStatus.BAD_REQUEST, {"error": "Нужен JSON."})
            parts = urlsplit(self.path).path.strip("/").split("/")
            try:
                if parts == ["api", "refresh"]:
                    state.refresh()
                    return self._send(HTTPStatus.OK, state.snapshot())
                if parts == ["api", "autopilot"] and state.autopilot:
                    state.autopilot.configure(body)
                    return self._send(HTTPStatus.OK, state.autopilot.status())
                if len(parts) == 4 and parts[:2] == ["api", "requests"]:
                    request_id, action = parts[2], parts[3]
                    if action == "claim":
                        result = state.link.claim(request_id)
                    elif action == "release":
                        result = state.link.release(request_id)
                    elif action == "cancel":
                        result = state.link.cancel(request_id, str(body.get("reason") or "Отменено в консоли."))
                    elif action == "answer":
                        result = state.link.answer(request_id, str(body.get("answer") or ""), body.get("verified"))
                        state.note("Ответ принят сайтом.")
                    elif action == "autopilot" and state.autopilot:
                        state.autopilot.enqueue(request_id)
                        result = {"ok": True}
                    else:
                        return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})
                    state.refresh()
                    return self._send(HTTPStatus.OK, result)
            except LinkError as error:
                return self._send(HTTPStatus.OK, {"ok": False, "error": str(error), "problems": error.problems,
                                                  "status": error.status})
            return self._send(HTTPStatus.NOT_FOUND, {"error": "not found"})

    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(description="Консоль ИИ для TripForge")
    parser.add_argument("--env", help="файл настроек консоли (по умолчанию ai_console/console.env)")
    parser.add_argument("--site", help="адрес сайта TripForge, например http://127.0.0.1:8000")
    parser.add_argument("--port", type=int, help="порт окна консоли (по умолчанию 8765)")
    parser.add_argument("--no-browser", action="store_true", help="не открывать окно автоматически")
    args = parser.parse_args(argv)
    settings = load_settings(args.env)
    if args.site:
        settings["TRIPFORGE_SITE_URL"] = args.site
    port = args.port or int(settings["CONSOLE_PORT"])
    token = settings.get("TRIPFORGE_BRIDGE_TOKEN", "")
    if len(token) < 24:
        raise SystemExit("Укажите TRIPFORGE_BRIDGE_TOKEN (не короче 24 символов) в ai_console/console.env "
                         "или в .env сайта. Значение должно совпадать с ключом на сайте.")
    link = SiteLink(settings["TRIPFORGE_SITE_URL"], token, settings["CONSOLE_NAME"])
    state = ConsoleState(link)
    from .autopilot import Autopilot

    state.autopilot = Autopilot(state, settings)
    key = secrets.token_urlsafe(24)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(state, key, port))
    stop = threading.Event()
    threading.Thread(target=poller, args=(state, stop), daemon=True, name="poller").start()
    address = f"http://127.0.0.1:{port}/"
    print(f"Консоль ИИ TripForge: {address}")
    print(f"Сайт: {settings['TRIPFORGE_SITE_URL']}. Остановить: Ctrl+C.")
    if not args.no_browser:
        threading.Timer(0.6, webbrowser.open, args=(address,)).start()
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nКонсоль остановлена.")
    finally:
        stop.set()
        state.autopilot.shutdown()
        server.server_close()
