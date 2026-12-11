"""HTTP link between the console and the TripForge site: plain urllib, no third-party packages."""

import json
import secrets
import urllib.error
import urllib.parse
import urllib.request

VERSION = "1.1"


class LinkError(Exception):
    def __init__(self, message, *, status=None, problems=None):
        super().__init__(message)
        self.status = status
        self.problems = problems or []


class SiteLink:
    def __init__(self, base_url, token, name, timeout=15):
        self.base = base_url.rstrip("/") + "/bridge/api"
        self.token = token
        self.name = name
        self.timeout = timeout
        self.instance_key = secrets.token_urlsafe(32)

    def call(self, method, path, body=None, query=""):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base}{path}{query}", data=data, method=method,
            headers={
                "Authorization": f"Bearer {self.token}", "Accept": "application/json",
                "Content-Type": "application/json; charset=utf-8",
                "X-Bridge-Console": urllib.parse.quote(self.name or "console", safe=""),
                "X-Bridge-Instance": self.instance_key,
                "X-Bridge-Version": VERSION,
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as error:
            try:
                payload = json.loads(error.read().decode("utf-8") or "{}")
            except ValueError:
                payload = {}
            if error.code == 404 and path in ("/requests/", "/health/"):
                message = "Сайт не нашёл API моста. Проверьте TRIPFORGE_BRIDGE_ENABLED=1 и адрес сайта."
            elif error.code == 401:
                message = "Сайт не принял ключ. Ключ консоли должен совпадать с TRIPFORGE_BRIDGE_TOKEN сайта."
            else:
                message = payload.get("error") or f"Сайт ответил кодом {error.code}."
            raise LinkError(message, status=error.code, problems=payload.get("problems")) from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise LinkError(f"Нет связи с сайтом: {getattr(error, 'reason', error)}") from None
        except ValueError:
            raise LinkError("Сайт вернул не JSON. Проверьте адрес сайта.") from None

    def health(self):
        return self.call("GET", "/health/")

    def requests(self, autopilot=False):
        return self.call("GET", "/requests/", query="?autopilot=1" if autopilot else "")

    def claim(self, request_id):
        return self.call("POST", f"/requests/{request_id}/claim/", {})

    def release(self, request_id):
        return self.call("POST", f"/requests/{request_id}/release/", {})

    def cancel(self, request_id, reason):
        return self.call("POST", f"/requests/{request_id}/cancel/", {"reason": reason})

    def answer(self, request_id, text, verified):
        return self.call("POST", f"/requests/{request_id}/answer/", {"answer": text, "verified": bool(verified)})
