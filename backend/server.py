from __future__ import annotations

import base64
import hmac
import json
import logging
import mimetypes
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .kalshi_predictor.http import HttpError
from .kalshi_predictor.metrics_collector import collect_all as collect_metrics
from .kalshi_predictor.observability import configure_logging
from .kalshi_predictor.service import PredictorService
from .kalshi_predictor.settings import load_settings


ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
SETTINGS = load_settings()
configure_logging(SETTINGS)
LOGGER = logging.getLogger("kalshi_btc.server")
SERVICE = PredictorService(SETTINGS)
SERVER_STARTED_AT = time.time()
METRICS_CACHE_SECONDS = 30
METRICS_STARTUP_GRACE_SECONDS = 45
_METRICS_CACHE: dict[str, object] = {"created": 0.0, "payload": ""}
_METRICS_REFRESHING = False
_METRICS_LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = "KalshiBTCPredictor/1.0"

    def do_GET(self) -> None:
        started_ns = time.perf_counter_ns()
        parsed = urlparse(self.path)
        self._response_status = 200
        if not self._authorized():
            self._log_request(parsed, started_ns)
            return
        try:
            try:
                if parsed.path == "/api/health":
                    self._json(SERVICE.health())
                elif parsed.path == "/metrics":
                    self._text(self._metrics_payload())
                elif parsed.path == "/api/markets":
                    self._json(SERVICE.markets())
                elif parsed.path == "/api/predict":
                    params = parse_qs(parsed.query)
                    force = params.get("force", ["0"])[0] in {"1", "true", "yes"}
                    self._json(SERVICE.predict(force=force))
                elif parsed.path == "/api/spot":
                    self._json(SERVICE.spot())
                elif parsed.path == "/api/performance":
                    params = parse_qs(parsed.query)
                    refresh = params.get("refresh", ["0"])[0] in {"1", "true", "yes"}
                    page = int(params.get("page", ["1"])[0] or 1)
                    page_size = int(params.get("pageSize", params.get("page_size", ["100"]))[0] or 100)
                    filters = {
                        "horizon": params.get("horizon", ["all"])[0] or "all",
                        "volatility": params.get("volatility", ["all"])[0] or "all",
                        "status": params.get("status", ["all"])[0] or "all",
                        "call": params.get("call", ["all"])[0] or "all",
                        "search": params.get("search", [""])[0] or "",
                        "dateFromTs": params.get("dateFromTs", [""])[0] or "",
                        "dateToTs": params.get("dateToTs", [""])[0] or "",
                        "timeFromMinutes": params.get("timeFromMinutes", [""])[0] or "",
                        "timeToMinutes": params.get("timeToMinutes", [""])[0] or "",
                        "tzOffsetMinutes": params.get("tzOffsetMinutes", ["0"])[0] or "0",
                    }
                    self._json(SERVICE.performance(refresh=refresh, page=page, page_size=page_size, filters=filters))
                elif parsed.path == "/api/database":
                    self._json(SERVICE.database())
                elif parsed.path == "/api/backfill":
                    params = parse_qs(parsed.query)
                    run = params.get("run", ["0"])[0] in {"1", "true", "yes"}
                    days = int(params.get("days", ["30"])[0] or 30)
                    max_events_value = params.get("max_events_per_series", params.get("maxEventsPerSeries", [""]))[0]
                    max_events = int(max_events_value) if max_events_value else None
                    self._json(SERVICE.backfill(days=days, run=run, max_events_per_series=max_events))
                elif parsed.path == "/api/ask":
                    params = parse_qs(parsed.query)
                    query = params.get("q", [""])[0]
                    self._json(SERVICE.ask(query))
                else:
                    self._static(parsed.path)
            except (HttpError, ValueError, RuntimeError) as exc:
                LOGGER.warning(
                    "request failed",
                    extra={"event.action": "http_request_failed", "error.type": type(exc).__name__, "url.path": parsed.path},
                )
                self._json({"error": str(exc)}, status=502)
            except Exception as exc:  # noqa: BLE001
                LOGGER.exception(
                    "unexpected request error",
                    extra={"event.action": "http_request_exception", "error.type": type(exc).__name__, "url.path": parsed.path},
                )
                self._json({"error": f"Unexpected server error: {exc}"}, status=500)
        finally:
            self._log_request(parsed, started_ns)

    def log_message(self, fmt: str, *args: object) -> None:
        LOGGER.debug(
            fmt % args,
            extra={
                "event.action": "http_server_message",
                "client.address": self.address_string(),
            },
        )

    def _metrics_payload(self) -> str:
        global _METRICS_REFRESHING
        now = time.time()
        cached_payload = str(_METRICS_CACHE.get("payload") or "")
        cached_at = float(_METRICS_CACHE.get("created") or 0.0)
        if cached_payload and now - cached_at < METRICS_CACHE_SECONDS:
            return cached_payload
        if not cached_payload and now - SERVER_STARTED_AT < METRICS_STARTUP_GRACE_SECONDS:
            return self._startup_metrics_payload()
        if cached_payload:
            with _METRICS_LOCK:
                if not _METRICS_REFRESHING:
                    _METRICS_REFRESHING = True
                    thread = threading.Thread(target=self._refresh_metrics_cache, daemon=True, name="kalshi-btc-metrics-refresh")
                    thread.start()
            return cached_payload
        return self._refresh_metrics_cache()

    @staticmethod
    def _startup_metrics_payload() -> str:
        status = SERVICE.background_status()
        lines = [
            "# HELP btc_app_starting App is inside startup grace period; heavy metrics scrape deferred.",
            "# TYPE btc_app_starting gauge",
            "btc_app_starting 1",
            "# HELP btc_background_running Background collector running state.",
            "# TYPE btc_background_running gauge",
            f"btc_background_running {1 if status.get('running') else 0}",
        ]
        return "\n".join(lines) + "\n"

    @staticmethod
    def _refresh_metrics_cache() -> str:
        global _METRICS_REFRESHING
        try:
            payload = collect_metrics(
                SETTINGS.database_path,
                cache_dir=str(SETTINGS.cache_dir),
                event_fee_dollars=SETTINGS.event_fee_dollars,
                background=SERVICE.background_status(),
            )
            _METRICS_CACHE["created"] = time.time()
            _METRICS_CACHE["payload"] = payload
            return payload
        finally:
            with _METRICS_LOCK:
                _METRICS_REFRESHING = False

    def _authorized(self) -> bool:
        if not SETTINGS.access_password:
            return True
        header = self.headers.get("Authorization", "")
        if not header.startswith("Basic "):
            self._auth_required()
            return False
        try:
            decoded = base64.b64decode(header.removeprefix("Basic ").strip(), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            self._auth_required()
            return False
        username, separator, password = decoded.partition(":")
        if (
            separator
            and hmac.compare_digest(username, SETTINGS.access_username)
            and hmac.compare_digest(password, SETTINGS.access_password)
        ):
            return True
        self._auth_required()
        return False

    def _auth_required(self) -> None:
        self._response_status = 401
        body = b"Authentication required"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Kalshi BTC Predictor", charset="UTF-8"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: object, status: int = 200) -> None:
        self._response_status = status
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _text(self, payload: str, status: int = 200) -> None:
        self._response_status = status
        body = payload.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _static(self, path: str) -> None:
        clean_path = path.split("?", 1)[0]
        if path in ("", "/"):
            clean_path = "/index.html"
        elif clean_path in {"/prediction", "/prediction/"}:
            clean_path = "/index.html"
        elif clean_path in {"/dashboard", "/dashboard/"}:
            clean_path = "/dashboard.html"
        elif clean_path in {"/ask", "/ask/"}:
            clean_path = "/ask.html"
        target = (FRONTEND / clean_path.lstrip("/")).resolve()
        if not str(target).startswith(str(FRONTEND.resolve())) or not target.exists() or not target.is_file():
            self._response_status = 404
            self.send_error(404)
            return
        mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        body = target.read_bytes()
        self._response_status = 200
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _log_request(self, parsed, started_ns: int) -> None:
        duration_ns = max(0, time.perf_counter_ns() - started_ns)
        LOGGER.info(
            "request completed",
            extra={
                "event.action": "http_request_completed",
                "event.duration": duration_ns,
                "http.request.method": self.command,
                "http.response.status_code": int(getattr(self, "_response_status", 0) or 0),
                "url.path": parsed.path,
                "url.query": parsed.query,
                "client.address": self.client_address[0] if self.client_address else "",
            },
        )


def main() -> None:
    server = ThreadingHTTPServer((SETTINGS.host, SETTINGS.port), Handler)
    LOGGER.info(
        "serving Kalshi BTC Predictor",
        extra={
            "event.action": "app_started",
            "server.address": SETTINGS.host,
            "server.port": SETTINGS.port,
        },
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
