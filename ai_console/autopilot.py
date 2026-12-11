"""Optional autopilot: types the prompt into an AI chat in a real browser window and brings the answer back.

It needs Playwright (pip install -r ai_console/requirements-autopilot.txt). Without it the console works
in manual mode, which is always available. The autopilot never ticks "сверено с первоисточниками":
answers that need that check stay as drafts for a person.
"""

import importlib.util
import json
import queue
import threading
import time
from pathlib import Path

from .link import LinkError

HERE = Path(__file__).resolve().parent
STABLE_SECONDS = 4
ANSWER_SECONDS = 300
LOGIN_SECONDS = 180


def load_sites():
    try:
        data = json.loads((HERE / "sites.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in data.items() if not key.startswith("_") and isinstance(value, dict)}


def playwright_installed():
    return importlib.util.find_spec("playwright") is not None


class Autopilot:
    def __init__(self, state, settings):
        self.state = state
        self.sites = load_sites()
        self.site = settings.get("AUTOPILOT_SITE", "gemini")
        if self.site not in self.sites and self.sites:
            self.site = next(iter(self.sites))
        self.cdp_url = settings.get("AUTOPILOT_CDP_URL", "")
        self.profile = settings.get("AUTOPILOT_PROFILE_DIR") or str(HERE / ".autopilot-profile")
        self.channel = settings.get("AUTOPILOT_BROWSER_CHANNEL", "")
        self.enabled = False
        self.auto_take = False
        self.auto_send = settings.get("AUTOPILOT_AUTO_SEND") == "1"
        self.phase = "выключен"
        self.current = ""
        self.drafts = {}
        self.jobs = queue.Queue()
        self.stop = threading.Event()
        self.thread = None
        self.failed = set()

    def status(self):
        return {
            "available": playwright_installed(), "enabled": self.enabled, "auto_take": self.auto_take,
            "auto_send": self.auto_send, "site": self.site, "phase": self.phase, "current": self.current,
            "sites": {key: value.get("label", key) for key, value in self.sites.items()},
            "mode": "подключение к вашему Chrome" if self.cdp_url else "отдельное окно браузера",
            "drafts": self.drafts,
        }

    def configure(self, body):
        if "site" in body and body["site"] in self.sites:
            self.site = body["site"]
        for name in ("auto_take", "auto_send"):
            if name in body:
                setattr(self, name, bool(body[name]))
        if body.get("forget_draft"):
            self.drafts.pop(str(body["forget_draft"]), None)
        if "enabled" in body:
            wanted = bool(body["enabled"])
            if wanted and not playwright_installed():
                self.phase = "Playwright не установлен: автопилот недоступен, ручной режим работает"
                return
            self.enabled = wanted
            if wanted and (self.thread is None or not self.thread.is_alive()):
                self.stop.clear()
                self.thread = threading.Thread(target=self._run, daemon=True, name="autopilot")
                self.thread.start()
            if not wanted:
                self.phase = "выключен"

    def enqueue(self, request_id):
        self.failed.discard(request_id)
        self.jobs.put(request_id)

    def shutdown(self):
        self.stop.set()
        self.enabled = False

    # The worker thread owns every Playwright object: the sync API is not thread-safe.
    def _run(self):
        from playwright.sync_api import Error as PlaywrightError, sync_playwright

        self.phase = "запускаю браузер"
        try:
            with sync_playwright() as playwright:
                if self.cdp_url:
                    browser = playwright.chromium.connect_over_cdp(self.cdp_url)
                    context = browser.contexts[0] if browser.contexts else browser.new_context()
                else:
                    context = playwright.chromium.launch_persistent_context(
                        self.profile, headless=False, channel=self.channel or None, no_viewport=True,
                    )
                self.phase = "ждёт запросы"
                while self.enabled and not self.stop.is_set():
                    request_id = self._next_job()
                    if request_id is None:
                        continue
                    try:
                        self._handle(context, request_id)
                    except (PlaywrightError, LinkError, TimeoutError) as error:
                        self.failed.add(request_id)
                        self.state.note(f"Автопилот не справился: {str(error).splitlines()[0][:160]}. "
                                        "Запрос вернулся в ручную очередь.")
                        self._release(request_id)
                    finally:
                        self.current = ""
                        if self.enabled:
                            self.phase = "ждёт запросы"
                if not self.cdp_url:
                    context.close()
        except Exception as error:  # Browser closed by the person, missing channel, etc.
            self.state.note(f"Автопилот остановлен: {str(error).splitlines()[0][:200]}")
        self.enabled = False
        self.phase = "выключен"

    def _next_job(self):
        try:
            return self.jobs.get(timeout=1.5)
        except queue.Empty:
            pass
        if not self.auto_take:
            return None
        with self.state.lock:
            waiting = [item for item in self.state.requests
                       if item["status"] == "pending" and item["id"] not in self.failed and item["id"] not in self.drafts]
        return waiting[0]["id"] if waiting else None

    def _release(self, request_id):
        try:
            self.state.link.release(request_id)
        except LinkError:
            pass

    def _handle(self, context, request_id):
        detail = self.state.link.claim(request_id)
        site = self.sites[self.site]
        self.current = detail["title"]
        self.phase = f"открываю {site.get('label', self.site)}"
        page = context.new_page()
        try:
            page.goto(site["url"], wait_until="domcontentloaded")
            box = page.locator(site["input"]).first
            self.phase = "жду поле ввода (если нужно, войдите в аккаунт в окне браузера)"
            box.wait_for(state="visible", timeout=LOGIN_SECONDS * 1000)
            answer = self._ask(page, site, detail["prompt"], request_id)
            for attempt in range(2):
                if detail["needs_check"] or not self.auto_send:
                    self.drafts[request_id] = answer
                    self.state.note(f"Ответ для «{detail['title']}» готов: проверьте и отправьте.")
                    return
                self.phase = "отправляю ответ на сайт"
                try:
                    self.state.link.answer(request_id, answer, False)
                    self.state.note(f"Автопилот отправил ответ: «{detail['title']}».")
                    return
                except LinkError as error:
                    if not error.problems or attempt:
                        self.drafts[request_id] = answer
                        self.state.note("Сайт не принял ответ автопилота. Он оставлен в окне для правки.")
                        return
                    self.phase = "прошу ИИ исправить ответ"
                    fix = ("Ответ не прошёл проверку:\n- " + "\n- ".join(error.problems[:6])
                           + "\nПришли исправленный JSON целиком, без пояснений.")
                    answer = self._ask(page, site, fix, request_id)
        finally:
            if not page.is_closed():
                page.close()

    def _ask(self, page, site, text, request_id):
        detail = self.state.link.claim(request_id)
        started = time.monotonic()
        finish = started + min(ANSWER_SECONDS, detail["seconds_left"])
        renew_at = started + 60
        if started >= finish:
            raise TimeoutError("срок ответа истёк")
        responses = page.locator(site["response"])
        before = responses.count()
        box = page.locator(site["input"]).first
        box.click()
        try:
            box.fill(text)
        except Exception:
            page.keyboard.insert_text(text)
        time.sleep(0.4)
        if site.get("send"):
            button = page.locator(site["send"]).first
            button.wait_for(state="visible", timeout=15000)
            button.click()
        else:
            page.keyboard.press("Enter")
        self.phase = "жду ответ ИИ"
        last, stable_since = "", time.monotonic()
        while time.monotonic() < finish:
            if not self.enabled:
                raise TimeoutError("автопилот выключен")
            if time.monotonic() >= renew_at:
                self.state.link.claim(request_id)
                renew_at = time.monotonic() + 60
            time.sleep(1)
            if responses.count() <= before:
                continue
            current = responses.last.inner_text()
            busy = bool(site.get("busy")) and page.locator(site["busy"]).count() > 0
            if current != last:
                last, stable_since = current, time.monotonic()
            elif last.strip() and not busy and time.monotonic() - stable_since >= STABLE_SECONDS and "{" in last:
                return last
        raise TimeoutError("ИИ не ответил вовремя")
