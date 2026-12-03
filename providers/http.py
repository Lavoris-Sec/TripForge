"""Bounded JSON transport for configured provider endpoints."""

import json
from contextvars import ContextVar
from time import monotonic

import httpx

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
provider_deadline = ContextVar("provider_deadline", default=None)


class ProviderResponseError(Exception):
    """Transport failure with optional HTTP status and no request data."""

    def __init__(self, status=None, reason="invalid_response", *, retry_after=None):
        self.status = status
        self.reason = reason
        self.retry_after = retry_after
        super().__init__(f"HTTP {status}" if status is not None else "Provider unavailable")


def fetch_json(method, url, *, timeout, params=None, headers=None, form=None, payload=None, retries=1):
    deadline = provider_deadline.get()
    if deadline is not None:
        timeout = min(timeout, deadline - monotonic())
        retries = 0
        if timeout <= 0:
            raise ProviderResponseError(reason="timeout")
    try:
        transport = httpx.HTTPTransport(retries=retries)
        with httpx.Client(transport=transport, timeout=timeout, follow_redirects=False) as client:
            with client.stream(method, url, params=params, headers=headers, data=form, json=payload) as response:
                response.raise_for_status()
                content = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    if deadline is not None and monotonic() >= deadline:
                        raise ProviderResponseError(reason="timeout")
                    if len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise ProviderResponseError
                    content.extend(chunk)
        return json.loads(content)
    except httpx.HTTPStatusError as error:
        delay = error.response.headers.get("Retry-After", "")
        raise ProviderResponseError(error.response.status_code,
                                    retry_after=int(delay) if delay.isascii() and delay.isdigit()
                                    and len(delay) < 6 else None) from None
    except httpx.TimeoutException:
        raise ProviderResponseError(reason="timeout") from None
    except httpx.RequestError:
        raise ProviderResponseError(reason="network") from None
    except (ValueError, RecursionError):
        raise ProviderResponseError from None
