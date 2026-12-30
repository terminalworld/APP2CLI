from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import linecache
from pathlib import Path
import sys
import time
from types import FrameType
from typing import Any


def _frame_symbol(frame: FrameType) -> str:
    instance = frame.f_locals.get("self")
    if instance is None:
        return frame.f_code.co_name
    return f"{type(instance).__name__}.{frame.f_code.co_name}"


class SourceProgressJournal:
    def __init__(
        self,
        *,
        source_path: Path,
        symbol: str,
        journal_path: Path,
        max_events: int = 256,
    ) -> None:
        self.source_path = source_path.resolve()
        self.source_sha256 = hashlib.sha256(
            self.source_path.read_bytes()
        ).hexdigest()
        self.symbol = symbol
        self.journal_path = journal_path
        self.max_events = max_events
        self.started = time.monotonic()
        self.total_events = 0
        self.events: list[dict[str, Any]] = []
        self.completed = False
        self._previous_trace: Any = None
        self._last_event: dict[str, Any] | None = None
        self._longest_gap: dict[str, Any] | None = None

    def _is_target_frame(self, frame: FrameType) -> bool:
        return (
            Path(frame.f_code.co_filename).resolve() == self.source_path
            and _frame_symbol(frame) == self.symbol
        )

    def _record(self, frame: FrameType, event: str, arg: Any) -> None:
        elapsed = time.monotonic() - self.started
        record: dict[str, Any] = {
            "event_index": self.total_events,
            "event": event,
            "elapsed_seconds": elapsed,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "source_line": frame.f_lineno,
            "source_text": linecache.getline(
                str(self.source_path), frame.f_lineno
            ).strip(),
        }
        if event == "exception" and isinstance(arg, tuple) and arg:
            record["exception_type"] = getattr(arg[0], "__name__", str(arg[0]))
        if self._last_event is not None:
            gap = elapsed - float(self._last_event["elapsed_seconds"])
            if (
                self._longest_gap is None
                or gap > float(self._longest_gap["duration_seconds"])
            ):
                self._longest_gap = {
                    "duration_seconds": gap,
                    "before_event": self._last_event,
                    "after_event": record,
                }
        self._last_event = record
        self.total_events += 1
        self.events.append(record)
        if len(self.events) > self.max_events:
            self.events.pop(0)
        if event == "return":
            self.completed = True
        self.write_result()

    def _trace_target_frame(self, frame: FrameType, event: str, arg: Any) -> Any:
        if not self._is_target_frame(frame):
            return None
        if event in {"line", "exception", "return"}:
            self._record(frame, event, arg)
        return self._trace_target_frame

    def trace(self, frame: FrameType, event: str, arg: Any) -> Any:
        del arg
        if event != "call" or not self._is_target_frame(frame):
            return None
        return self._trace_target_frame

    def install(self) -> None:
        self._previous_trace = sys.gettrace()
        self.write_result()
        sys.settrace(self.trace)

    def uninstall(self) -> None:
        sys.settrace(self._previous_trace)

    def result(self) -> dict[str, Any]:
        last_line = next(
            (
                event
                for event in reversed(self.events)
                if event["event"] == "line"
            ),
            None,
        )
        return {
            "schema_version": 1,
            "source_path": str(self.source_path),
            "source_sha256": self.source_sha256,
            "symbol": self.symbol,
            "completed": self.completed,
            "total_events": self.total_events,
            "retained_events": self.events,
            "last_line_event": last_line,
            "longest_observed_gap": self._longest_gap,
            "read_only": True,
            "locals_inspected": False,
        }

    def write_result(self) -> None:
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.journal_path.with_suffix(
            self.journal_path.suffix + ".tmp"
        )
        temporary.write_text(
            json.dumps(self.result(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.journal_path)

