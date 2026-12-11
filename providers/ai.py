"""Choose between the Gemini API and the bridge console for one structured AI request.

TRIPFORGE_AI_ROUTE decides the order:
- api_first: Gemini first; if it fails and a console is online, the console answers.
- bridge_first: the console first while it is online; Gemini after a timeout.
- api_only / bridge_only: one source only.
"""

from django.conf import settings

from . import gemini


class AIUnavailable(gemini.GeminiUnavailable):
    """Neither route produced an answer. Subclass of GeminiUnavailable so existing fallbacks keep working."""


def bridge_allowed():
    return settings.TRIPFORGE_BRIDGE_ENABLED and settings.TRIPFORGE_AI_ROUTE != "api_only"


def api_allowed():
    return settings.TRIPFORGE_AI_ROUTE != "bridge_only"


def order():
    return ("bridge", "api") if settings.TRIPFORGE_AI_ROUTE in {"bridge_first", "bridge_only"} else ("api", "bridge")


def bridge_ready():
    from aibridge import gateway

    return bridge_allowed() and gateway.console_online()


def structured(system, data, schema, *, budget=None, kind="extract", title="Запрос к ИИ", trip=None, run=None,
               seconds=None):
    from aibridge import gateway

    reasons = []
    for engine in order():
        if engine == "api" and api_allowed():
            try:
                return gemini.structured(system, data, schema, budget=budget)
            except gemini.GeminiUnavailable as error:
                reasons.append(str(error))
        elif engine == "bridge" and bridge_allowed():
            if not gateway.console_online():
                reasons.append("Консоль моста не запущена.")
                continue
            try:
                return gateway.ask(kind, system, data, schema, title=title, seconds=seconds, trip=trip, run=run)
            except gateway.BridgeUnavailable as error:
                reasons.append(str(error))
    raise AIUnavailable(" ".join(reasons) or "Источник ИИ отключён настройками.")
