"""Polite HTTP client for keyless public football pages.

Timeouts, a browser User-Agent, and a short backoff are fixed. HTTP 403/567
and other non-retryable responses fail immediately so a WAF block is not
hammered. Response bodies are not included in errors.
"""

from __future__ import annotations

import time
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_RETRY_STATUS = {429, 500, 502, 503, 504}
Transport = Callable[[str, dict[str, str], float], tuple[int, str]]


class PublicSourceError(RuntimeError):
    """A public page could not be read. The message never includes a secret or a body."""


def _default_transport(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            status = int(getattr(response, "status", 200))
            payload = response.read()
    except HTTPError as error:
        status = int(error.code)
        try:
            payload = error.read()
        except Exception:
            payload = b""
    text = payload.decode("utf-8", errors="replace")
    return status, text


def fetch_text(
    url: str,
    *,
    timeout: float = 12.0,
    attempts: int = 2,
    headers: dict[str, str] | None = None,
    transport: Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """GET ``url`` and return the response body.

    ``attempts`` includes the first try. Only timeouts and 429/5xx are retried.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    merged = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, text/csv, */*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if headers:
        merged.update(headers)
    caller = transport or _default_transport
    last_error = PublicSourceError("request failed")
    for attempt in range(attempts):
        if attempt:
            sleep(0.8 * attempt)
        try:
            status, text = caller(url, merged, timeout)
        except PublicSourceError:
            raise
        except (URLError, TimeoutError, OSError):
            last_error = PublicSourceError("request failed")
            continue
        if status in _RETRY_STATUS:
            last_error = PublicSourceError(f"HTTP {status}")
            continue
        if status != 200:
            raise PublicSourceError(f"HTTP {status}")
        return text
    raise last_error
