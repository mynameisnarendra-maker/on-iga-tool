"""Append-only audit log (JSON Lines, one event per line, fsynced per event).

Planned actions and actual outcomes are separate events, each with run_id
and employee_id. Only identifiers, action kinds, group names and field
*names* are recorded: never HR attribute values (status, department), never
whole records, never tokens.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class AuditLog:
    def __init__(self, path: Path, run_id: str, task: str):
        self.path = Path(path)
        self.run_id = run_id
        self.task = task

    def emit(self, event: str, **fields: Any) -> None:
        rec = {"ts": utc_now(), "run_id": self.run_id, "task": self.task, "event": event, **fields}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())


def read_events(path: Path) -> list[dict[str, Any]]:
    if not Path(path).exists():
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
