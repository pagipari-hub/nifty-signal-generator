"""Append-only JSONL decision audit logging for Bank Nifty research."""
from __future__ import annotations

import datetime as dt
import json
import os
from typing import Any, Mapping


def append_decision_event(path: str, decision: Mapping[str, Any]) -> dict[str, str]:
    """Append one complete decision/search audit as a JSONL record."""
    if not path or not str(path).strip():
        raise ValueError("A non-empty decision log path is required")
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    record = {
        "recorded_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds"),
        **dict(decision),
    }
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True, separators=(",", ":"), default=str))
        handle.write("\n")
        handle.flush()
    return {
        "status": "APPENDED",
        "path": path,
        "event": str(decision.get("event", "UNKNOWN")),
    }
