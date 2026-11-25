"""Run files and the cumulative execution log. Every write is atomic (temp file + replace)."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from . import ROOT

LOG_DIR = ROOT / "logs"
RUN_DIR = LOG_DIR / "runs"
EXEC_LOG = LOG_DIR / "execution-log.json"

STATUSES = ("Pending", "Sent", "Failed", "Skipped", "Uncertain")


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def new_run_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def run_path(run_id: str) -> Path:
    return RUN_DIR / f"{run_id}.json"


def stop_path(run_id: str) -> Path:
    return RUN_DIR / f"{run_id}.STOP"


def save_run(run: dict) -> None:
    _write_json(run_path(run["run_id"]), run)


def load_run(run_id: str | None) -> dict:
    if not run_id or run_id == "latest":
        runs = sorted(RUN_DIR.glob("*.json"))
        if not runs:
            raise SystemExit("No runs yet. Use `wa prepare` first.")
        return _read_json(runs[-1], None)
    path = run_path(run_id)
    if not path.exists():
        raise SystemExit(f"Run {run_id} not found in {RUN_DIR}")
    return _read_json(path, None)


def event(run: dict, index: int | None, what: str, detail: str | None = None) -> None:
    run.setdefault("events", []).append({"ts": now(), "contact": index, "event": what, "detail": detail})


def update_record(run: dict, index: int, **fields) -> None:
    """Change one contact's record, then persist the run and the cumulative log immediately."""
    rec = run["records"][index]
    rec.update(fields)
    rec["timestamp"] = now()
    save_run(run)
    _upsert_exec_log(run["run_id"], index, rec)


def _upsert_exec_log(run_id: str, index: int, rec: dict) -> None:
    log = _read_json(EXEC_LOG, [])
    row = {
        "run_id": run_id,
        "index": index,
        "name": rec["name"],
        "phone": rec["phone"] or rec["phone_input"],
        "message": rec["message"],
        "status": rec["status"],
        "timestamp": rec["timestamp"],
        "error": rec["error"],
        "delivery": rec.get("delivery"),
        "verified_by": rec.get("verified_by"),
    }
    for i, existing in enumerate(log):
        if existing.get("run_id") == run_id and existing.get("index") == index:
            log[i] = row
            break
    else:
        log.append(row)
    _write_json(EXEC_LOG, log)


def previously_sent(phone: str, message: str, exclude_run: str) -> dict | None:
    """A Sent row for this exact number + message in an earlier run, if any."""
    for row in _read_json(EXEC_LOG, []):
        if row.get("run_id") != exclude_run and row.get("status") == "Sent" and row.get("phone") == phone and row.get("message") == message:
            return row
    return None


def summary(run: dict) -> dict:
    recs = run["records"]
    count = lambda s: sum(1 for r in recs if r["status"] == s)  # noqa: E731
    return {
        "total_supplied": len(recs),
        "sent": count("Sent"),
        "failed": count("Failed"),
        "skipped": count("Skipped"),
        "uncertain": count("Uncertain"),
        "pending": count("Pending"),
        "duplicates_detected": sum(1 for r in recs if r.get("duplicate_of_line")),
        "needs_manual_attention": [
            {"line": r["line"], "name": r["name"], "phone": r["phone"] or r["phone_input"], "status": r["status"], "reason": r["error"]}
            for r in recs
            if r["status"] in ("Failed", "Uncertain") or (r["status"] == "Skipped" and not r.get("duplicate_of_line"))
        ],
    }
