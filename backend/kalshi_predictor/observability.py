from __future__ import annotations

import json
import logging
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .settings import Settings


SERVICE_NAME = "kalshi-btc-predictor"
ECS_VERSION = "8.11.0"


_RESERVED_RECORD_FIELDS = frozenset(
    logging.LogRecord(
        name="reserved",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="",
        args=(),
        exc_info=None,
    ).__dict__.keys()
) | {"message", "asctime"}


class EcsJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "@timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "ecs.version": ECS_VERSION,
            "service.name": SERVICE_NAME,
            "log.level": record.levelname.lower(),
            "log.logger": record.name,
            "message": record.getMessage(),
            "process.thread.name": record.threadName,
        }
        if record.exc_info:
            exc_type, exc_value, exc_tb = record.exc_info
            payload["error.type"] = exc_type.__name__ if exc_type else None
            payload["error.message"] = str(exc_value) if exc_value else None
            payload["error.stack_trace"] = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        for key, value in record.__dict__.items():
            if key in _RESERVED_RECORD_FIELDS or key.startswith("_"):
                continue
            payload[key] = value
        return json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))


def configure_logging(settings: Settings) -> Path | None:
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(_level(settings.log_level))

    formatter = EcsJsonFormatter() if settings.structured_logging_enabled else logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s"
    )

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    log_path: Path | None = None
    if settings.structured_logging_enabled:
        settings.log_dir.mkdir(parents=True, exist_ok=True)
        log_path = settings.log_dir / "app.jsonl"
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    logging.getLogger("kalshi_btc.observability").info(
        "structured logging configured",
        extra={
            "event.action": "observability_configured",
            "log.file.path": str(log_path) if log_path else "",
            "log.config.level": settings.log_level,
            "labels.elastic_ingest": bool(log_path),
        },
    )
    return log_path


def _level(value: str) -> int:
    return int(getattr(logging, str(value or "INFO").upper(), logging.INFO))
