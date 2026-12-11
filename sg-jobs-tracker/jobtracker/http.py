"""Tiny JSON-over-HTTP helper (stdlib only) with retries and polite pacing."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

USER_AGENT = "sg-jobs-tracker/0.1 (prototype)"


class HttpError(RuntimeError):
    def __init__(self, url: str, status: int | None, body: str = ""):
        super().__init__(f"HTTP {status} for {url}: {body[:200]}")
        self.url = url
        self.status = status


def build_url(base: str, params: dict[str, Any] | None = None) -> str:
    if not params:
        return base
    clean = {k: v for k, v in params.items() if v is not None and v != ""}
    return f"{base}?{urllib.parse.urlencode(clean, doseq=True)}"


def get_json(
    url: str,
    params: dict[str, Any] | None = None,
    *,
    retries: int = 3,
    timeout: float = 30.0,
    pause: float = 0.5,
) -> Any:
    """GET a URL and decode JSON. Retries 429/5xx and network errors with backoff."""
    full = build_url(url, params)
    req = urllib.request.Request(
        full, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if pause:
                time.sleep(pause)  # be gentle with free/public endpoints
            return data
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace") if e.fp else ""
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                last = e
            else:
                raise HttpError(full, e.code, body) from e
        except (urllib.error.URLError, TimeoutError) as e:
            last = e
            if attempt >= retries:
                raise HttpError(full, None, str(e)) from e
        time.sleep(2 ** attempt)
    raise HttpError(full, None, str(last))


def post_json(
    url: str,
    body: Any,
    params: dict[str, Any] | None = None,
    *,
    timeout: float = 30.0,
    pause: float = 0.5,
) -> Any:
    """POST a JSON body and decode the JSON reply (no retries; used as a fallback)."""
    full = build_url(url, params)
    req = urllib.request.Request(
        full,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body_txt = e.read().decode("utf-8", "replace") if e.fp else ""
        raise HttpError(full, e.code, body_txt) from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise HttpError(full, None, str(e)) from e
    if pause:
        time.sleep(pause)
    return data
