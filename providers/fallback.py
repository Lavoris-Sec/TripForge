"""Spend fallback attempts only on gaps, within a shared time and request budget."""

from time import monotonic

from .http import ProviderResponseError, provider_deadline


class FallbackManager:
    def __init__(self, *, attempts=4, seconds=12):
        self.deadline = monotonic() + seconds
        self.remaining = attempts
        self.outcomes = []
        self.results = {}

    def attempt(self, gap, provider, lookup, *, usable=bool, errors=(ProviderResponseError,)):
        key = (gap, provider)
        if key in self.results:
            return self.results[key]
        if self.remaining <= 0 or monotonic() >= self.deadline:
            return None
        # Claim before invoking an adapter, including if it calls back into this workflow.
        self.results[key] = None
        self.remaining -= 1
        previous = provider_deadline.get()
        token = provider_deadline.set(min(previous, self.deadline) if previous is not None else self.deadline)
        try:
            result = lookup()
        except errors:
            self.outcomes.append((gap, provider, "unavailable"))
            return None
        finally:
            provider_deadline.reset(token)
        if monotonic() < self.deadline and usable(result):
            self.results[key] = result
            self.outcomes.append((gap, provider, "ok"))
            return result
        self.outcomes.append((gap, provider, "insufficient"))
        return None
