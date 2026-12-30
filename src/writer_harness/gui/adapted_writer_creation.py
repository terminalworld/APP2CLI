from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import time
from typing import Any, Callable


READY_MARKER = "external_writer_observer_ready.json"
COMPLETION_RECORD = "external_writer_semantic_completion.json"
SEMANTIC_COMPLETION_CONDITIONS = [
    "writer_edit_available",
    "active_document_available",
]
ADVISORY_EVENT_SIGNALS = ["OnNew", "OnLayoutFinished"]


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def install_adapted_writer_creation(
    uitest_class: type,
    *,
    event_listener_factory: Callable[..., Any] | None = None,
) -> None:
    original = uitest_class.create_doc_in_start_center
    if event_listener_factory is None:
        from libreoffice.uno.eventlistener import EventListener

        event_listener_factory = EventListener

    @contextmanager
    def create_doc_in_start_center(instance: Any, app: str):
        if app != "writer":
            with original(instance, app) as document:
                yield document
            return

        output_dir = Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"])
        timeout_seconds = float(
            os.environ.get("GUI_CLI_EXTERNAL_WRITER_TIMEOUT_SECONDS", "90")
        )
        if timeout_seconds <= 0:
            raise RuntimeError("External Writer timeout must be positive")

        with event_listener_factory(
            instance._xContext, ["OnNew", "OnLayoutFinished"]
        ) as events:
            _write_json(
                output_dir / READY_MARKER,
                {
                    "schema_version": 1,
                    "status": "observer_ready",
                    "action": "macos_command_n",
                    "semantic_completion_conditions": (
                        SEMANTIC_COMPLETION_CONDITIONS
                    ),
                    "advisory_event_signals": ADVISORY_EVENT_SIGNALS,
                },
            )
            started = time.monotonic()
            deadline = time.monotonic() + timeout_seconds
            document = None
            writer_edit_available = False
            first_observed_seconds: dict[str, float | None] = {
                "OnNew": None,
                "OnLayoutFinished": None,
                "writer_edit_available": None,
                "active_document_available": None,
            }
            while time.monotonic() < deadline:
                elapsed = time.monotonic() - started
                for event_name in ADVISORY_EVENT_SIGNALS:
                    if (
                        first_observed_seconds[event_name] is None
                        and events.hasExecuted(event_name)
                    ):
                        first_observed_seconds[event_name] = elapsed
                try:
                    top = instance._xUITest.getTopFocusWindow()
                    writer_edit_available = (
                        "writer_edit" in top.getChildren()
                    )
                except Exception:
                    writer_edit_available = False
                if (
                    writer_edit_available
                    and first_observed_seconds["writer_edit_available"] is None
                ):
                    first_observed_seconds["writer_edit_available"] = elapsed
                if writer_edit_available:
                    try:
                        document = instance.get_component()
                    except Exception:
                        document = None
                if (
                    document is not None
                    and first_observed_seconds["active_document_available"] is None
                ):
                    first_observed_seconds["active_document_available"] = elapsed
                if writer_edit_available and document is not None:
                    break
                time.sleep(0.1)

            elapsed = time.monotonic() - started
            final_events = {
                event_name: events.hasExecuted(event_name)
                for event_name in ADVISORY_EVENT_SIGNALS
            }
            for event_name, observed in final_events.items():
                if observed and first_observed_seconds[event_name] is None:
                    first_observed_seconds[event_name] = elapsed
            completion = {
                "schema_version": 1,
                "status": "passed" if document is not None else "failed",
                "completion_basis": "semantic_post_state",
                "events": final_events,
                "writer_edit_available": writer_edit_available,
                "active_document_available": document is not None,
                "semantic_completion_conditions": (
                    SEMANTIC_COMPLETION_CONDITIONS
                ),
                "advisory_event_signals": ADVISORY_EVENT_SIGNALS,
                "first_observed_seconds": first_observed_seconds,
                "duration_seconds": time.monotonic() - started,
            }
            _write_json(output_dir / COMPLETION_RECORD, completion)
            if document is None:
                raise RuntimeError(
                    "External Writer creation did not reach semantic completion"
                )
            try:
                yield document
            finally:
                instance.close_doc()

    uitest_class.create_doc_in_start_center = create_doc_in_start_center
