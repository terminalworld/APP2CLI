from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time


def _write_stage(path: Path, stage: str) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(
                {"pid": os.getpid(), "schema_version": 1, "stage": stage},
                sort_keys=True,
            )
            + "\n"
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", type=Path, required=True)
    args = parser.parse_args()
    request = json.loads(args.request.read_text(encoding="utf-8"))
    operation = request.get("operation", "hold")
    marker_key = (
        "started_marker"
        if operation in {"execute_action", "close_document"}
        else "marker"
    )
    marker = Path(request[marker_key])
    marker.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pid": os.getpid(),
                "parent_pid": os.getppid(),
                "executable": sys.executable,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    if operation == "hold":
        hold_seconds = float(request.get("hold_seconds", 30.0))
        if hold_seconds <= 0:
            parser.error("request hold_seconds must be positive")
        time.sleep(hold_seconds)
        return
    if operation not in {"execute_action", "close_document"}:
        parser.error(f"unsupported request operation: {operation!r}")

    stages = Path(request["stages_journal"])
    owner = None
    try:
        from disposable_uno_bridge import DisposableUnoBridge

        import uno

        _write_stage(stages, "imports_complete")
        owner = DisposableUnoBridge.connect("pipe,name=" + request["pipe_name"])
        _write_stage(stages, "bridge_connected")
        if operation == "close_document":
            desktop = owner.context.ServiceManager.createInstanceWithContext(
                "com.sun.star.frame.Desktop", owner.context
            )
            frame = desktop.getActiveFrame()
            if frame is None:
                raise RuntimeError("active document frame unavailable")
            component = frame.getController().getModel()
            if component is None:
                raise RuntimeError("active document model unavailable")
            _write_stage(stages, "target_resolved")
            _write_stage(stages, "action_dispatch_started")
            component.dispose()
        else:
            target = owner.target(request["control_path"])
            _write_stage(stages, "target_resolved")
            values = []
            for name, value in request.get("parameters", {}).items():
                item = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
                item.Name = name
                item.Value = value
                values.append(item)
            _write_stage(stages, "action_dispatch_started")
            target.executeAction(request["action"], tuple(values))
        _write_stage(stages, "action_dispatch_returned")
        Path(request["returned_marker"]).write_text(
            json.dumps(
                {"schema_version": 1, "pid": os.getpid(), "returned": True},
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    except BaseException as error:
        Path(request["error_marker"]).write_text(
            json.dumps(
                {
                    "error": f"{type(error).__name__}: {error}",
                    "pid": os.getpid(),
                    "schema_version": 1,
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        raise
    finally:
        if owner is not None:
            owner.dispose()


if __name__ == "__main__":
    main()
