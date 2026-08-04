from __future__ import annotations

import argparse
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.kalshi_predictor.database import TenDayStore
from backend.kalshi_predictor.settings import load_settings


def _quick_check(db_path: Path, *, limit: int = 20) -> list[str]:
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        rows = conn.execute("PRAGMA quick_check").fetchmany(limit)
        return [str(row[0]) for row in rows]
    finally:
        conn.close()


def _checkpoint(db_path: Path) -> str:
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        return str(tuple(row) if row else "ok")
    finally:
        conn.close()


def _run_sqlite_recover(sqlite_bin: str, source: Path, target: Path) -> dict[str, Any]:
    recover = subprocess.Popen(
        [sqlite_bin, str(source)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    restore = subprocess.Popen(
        [sqlite_bin, str(target)],
        stdin=recover.stdout,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if recover.stdout:
        recover.stdout.close()
    if recover.stdin is None:
        raise RuntimeError("sqlite3 recover process did not expose stdin")
    recover.stdin.write(".recover\n")
    recover.stdin.close()
    restore_stdout, restore_stderr = restore.communicate()
    recover_stderr = recover.stderr.read() if recover.stderr else ""
    recover_code = recover.wait()
    if recover_code != 0 or restore.returncode != 0:
        raise RuntimeError(
            "SQLite recover failed "
            f"(recover={recover_code}, restore={restore.returncode}): "
            f"{recover_stderr.strip()} {restore_stderr.strip()}".strip()
        )
    return {
        "recoverReturnCode": recover_code,
        "restoreReturnCode": restore.returncode,
        "recoverStderr": recover_stderr.strip(),
        "restoreStdout": restore_stdout.strip(),
        "restoreStderr": restore_stderr.strip(),
    }


def _archive_existing(db_path: Path, stamp: str) -> dict[str, str]:
    archived: dict[str, str] = {}
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{db_path}{suffix}")
        if not candidate.exists():
            continue
        backup = candidate.with_name(f"{candidate.name}.pre_repair_{stamp}")
        candidate.rename(backup)
        archived[str(candidate)] = str(backup)
    return archived


def repair_database(db_path: Path, retention_days: int, *, apply: bool) -> dict[str, Any]:
    db_path = db_path.expanduser().resolve()
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")

    sqlite_bin = shutil.which("sqlite3")
    if not sqlite_bin:
        raise RuntimeError("sqlite3 CLI is required because repair uses the .recover command")

    before_check = _quick_check(db_path)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target = db_path.with_name(f".{db_path.name}.recovered_{stamp}")
    if target.exists():
        raise FileExistsError(f"Repair target already exists: {target}")

    checkpoint_result = ""
    try:
        checkpoint_result = _checkpoint(db_path)
    except sqlite3.DatabaseError as exc:
        checkpoint_result = f"checkpoint skipped: {exc}"

    recover_result = _run_sqlite_recover(sqlite_bin, db_path, target)

    store = TenDayStore(target, retention_days)
    outcome_result = store.backfill_forecast_outcomes()
    _checkpoint(target)
    with sqlite3.connect(str(target), timeout=60, isolation_level=None) as conn:
        conn.execute("REINDEX")
        conn.execute("VACUUM")
    _checkpoint(target)
    after_check = _quick_check(target)
    ok = after_check == ["ok"]
    if not ok:
        return {
            "applied": False,
            "ok": False,
            "databasePath": str(db_path),
            "recoveredPath": str(target),
            "beforeQuickCheck": before_check,
            "afterQuickCheck": after_check,
            "checkpoint": checkpoint_result,
            "recover": recover_result,
            "outcomes": outcome_result,
            "reason": "Recovered database did not pass PRAGMA quick_check; original database was left untouched.",
        }

    archived: dict[str, str] = {}
    if apply:
        archived = _archive_existing(db_path, stamp)
        target.rename(db_path)
        for suffix in ("-wal", "-shm"):
            temp_sidecar = Path(f"{target}{suffix}")
            if temp_sidecar.exists():
                temp_sidecar.unlink()
    return {
        "applied": apply,
        "ok": True,
        "databasePath": str(db_path),
        "recoveredPath": str(target if not apply else db_path),
        "archived": archived,
        "beforeQuickCheck": before_check,
        "afterQuickCheck": after_check,
        "checkpoint": checkpoint_result,
        "recover": recover_result,
        "outcomes": outcome_result,
    }


def main() -> int:
    settings = load_settings()
    parser = argparse.ArgumentParser(description="Recover and rebuild the local Kalshi BTC SQLite database.")
    parser.add_argument("--database", default=settings.database_path, help="SQLite database path. Defaults to DATABASE_PATH.")
    parser.add_argument("--retention-days", type=int, default=settings.data_retention_days, help="Retention window for schema maintenance.")
    parser.add_argument("--apply", action="store_true", help="Swap the repaired database into place after quick_check passes.")
    args = parser.parse_args()

    result = repair_database(Path(args.database), args.retention_days, apply=args.apply)
    for key, value in result.items():
        print(f"{key}: {value}")
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
