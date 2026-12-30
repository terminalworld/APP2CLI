from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys
from types import FrameType
from typing import Any


_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _source_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _frame_symbol(frame: FrameType) -> str:
    instance = frame.f_locals.get("self")
    if instance is None:
        return frame.f_code.co_name
    return f"{type(instance).__name__}.{frame.f_code.co_name}"


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return {
        "type": f"{type(value).__module__}.{type(value).__name__}",
        "repr": repr(value),
    }


def _control_state(control: Any) -> dict[str, Any]:
    properties = control.getState()
    return {
        str(item.Name): _jsonable(item.Value)
        for item in properties
    }


def validate_control_diagnostic_plan(
    raw: dict[str, Any], *, plan_path: Path | None = None
) -> dict[str, Any]:
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ValueError("control diagnostic plan must use schema_version 1")
    source_path = Path(str(raw.get("source_path", ""))).resolve()
    if not source_path.is_file():
        raise ValueError(f"control diagnostic source does not exist: {source_path}")
    source_sha256 = raw.get("source_sha256")
    if source_sha256 != _source_sha256(source_path):
        raise ValueError("control diagnostic source hash does not match")
    symbol = raw.get("symbol")
    if not isinstance(symbol, str) or not symbol:
        raise ValueError("control diagnostic symbol must be non-empty")
    captures = raw.get("captures")
    if not isinstance(captures, list) or not captures:
        raise ValueError("control diagnostic captures must be non-empty")

    normalized = []
    capture_ids: set[str] = set()
    for item in captures:
        if not isinstance(item, dict):
            raise ValueError("control diagnostic capture must be an object")
        capture_id = item.get("capture_id")
        if (
            not isinstance(capture_id, str)
            or not _IDENTIFIER.fullmatch(capture_id)
            or capture_id in capture_ids
        ):
            raise ValueError("control diagnostic capture_id is invalid or repeated")
        line = item.get("line")
        if not isinstance(line, int) or line <= 0:
            raise ValueError("control diagnostic line must be a positive integer")
        occurrence = item.get("occurrence", 1)
        if not isinstance(occurrence, int) or occurrence <= 0:
            raise ValueError(
                "control diagnostic occurrence must be a positive integer"
            )
        variables = item.get("variables")
        if (
            not isinstance(variables, list)
            or not variables
            or any(
                not isinstance(name, str)
                or not _IDENTIFIER.fullmatch(name)
                for name in variables
            )
        ):
            raise ValueError(
                "control diagnostic variables must be Python identifiers"
            )
        capture_ids.add(capture_id)
        normalized.append(
            {
                "capture_id": capture_id,
                "line": line,
                "occurrence": occurrence,
                "variables": list(dict.fromkeys(variables)),
            }
        )

    return {
        "schema_version": 1,
        "plan_path": str(plan_path.resolve()) if plan_path else None,
        "source_path": str(source_path),
        "source_sha256": source_sha256,
        "symbol": symbol,
        "captures": normalized,
    }


class UIControlStateDiagnostic:
    def __init__(self, plan: dict[str, Any], *, journal_path: Path) -> None:
        self.plan = validate_control_diagnostic_plan(plan)
        self.source_path = Path(self.plan["source_path"])
        self.journal_path = journal_path
        self.events: list[dict[str, Any]] = []
        self._captured: set[str] = set()
        self._occurrences: dict[str, int] = {}
        self._previous_trace: Any = None

    def _is_target_frame(self, frame: FrameType) -> bool:
        return (
            Path(frame.f_code.co_filename).resolve() == self.source_path
            and _frame_symbol(frame) == self.plan["symbol"]
        )

    def _capture_line(self, frame: FrameType) -> None:
        for item in self.plan["captures"]:
            capture_id = item["capture_id"]
            if capture_id in self._captured or frame.f_lineno != item["line"]:
                continue
            occurrence = self._occurrences.get(capture_id, 0) + 1
            self._occurrences[capture_id] = occurrence
            if occurrence != item["occurrence"]:
                continue
            self._captured.add(capture_id)
            variables = []
            for name in item["variables"]:
                if name not in frame.f_locals:
                    variables.append(
                        {
                            "name": name,
                            "status": "local_not_available",
                            "state": None,
                            "error": "",
                        }
                    )
                    continue
                try:
                    state = _control_state(frame.f_locals[name])
                    status = "captured"
                    error = ""
                except Exception as exc:
                    state = None
                    status = "capture_failed"
                    error = f"{type(exc).__name__}: {exc}"
                variables.append(
                    {
                        "name": name,
                        "status": status,
                        "state": state,
                        "error": error,
                    }
                )
            self.events.append(
                {
                    "capture_id": capture_id,
                    "occurrence": occurrence,
                    "source_line": frame.f_lineno,
                    "source_symbol": _frame_symbol(frame),
                    "variables": variables,
                }
            )
            self.write_result()

    def _trace_target_frame(self, frame: FrameType, event: str, arg: Any) -> Any:
        del arg
        if not self._is_target_frame(frame):
            return None
        if event == "line":
            self._capture_line(frame)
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
        expected = [item["capture_id"] for item in self.plan["captures"]]
        missing = [item for item in expected if item not in self._captured]
        failed_variables = [
            variable["name"]
            for event in self.events
            for variable in event["variables"]
            if variable["status"] != "captured"
        ]
        return {
            "schema_version": 1,
            "source_path": self.plan["source_path"],
            "source_sha256": self.plan["source_sha256"],
            "symbol": self.plan["symbol"],
            "expected_capture_ids": expected,
            "events": self.events,
            "missing_capture_ids": missing,
            "failed_variables": failed_variables,
            "complete": not missing and not failed_variables,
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
