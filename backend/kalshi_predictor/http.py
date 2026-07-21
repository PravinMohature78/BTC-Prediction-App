from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class HttpError(RuntimeError):
    pass


RETRY_STATUS_CODES = {429, 500, 502, 503, 504}


def get_json(url: str, params: dict[str, Any] | None = None, timeout: float = 20.0) -> Any:
    if params:
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})
        url = f"{url}?{query}"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "kalshi-btc-predictor/1.0",
        },
    )
    return _request_json(req, timeout=timeout, label=f"GET {url}")


def post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None, timeout: float = 30.0) -> Any:
    body = json.dumps(payload).encode("utf-8")
    req_headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": "kalshi-btc-predictor/1.0",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
    return _request_json(req, timeout=timeout, label=f"POST {url}")


def _request_json(req: urllib.request.Request, timeout: float, label: str) -> Any:
    started = time.time()
    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                payload = response.read().decode("utf-8")
                return json.loads(payload)
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            last_error = exc
            if exc.code not in RETRY_STATUS_CODES or attempt >= 3:
                raise HttpError(f"{label} failed with {exc.code}: {body[:500]}") from exc
            _retry_sleep(attempt)
        except urllib.error.URLError as exc:
            last_error = exc
            if attempt >= 3:
                elapsed = time.time() - started
                raise HttpError(f"{label} failed after {elapsed:.1f}s: {exc.reason}") from exc
            _retry_sleep(attempt)
    elapsed = time.time() - started
    raise HttpError(f"{label} failed after {elapsed:.1f}s: {last_error}")


def _retry_sleep(attempt: int) -> None:
    time.sleep(min(2.0, 0.25 * (2 ** (attempt - 1))))
