#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time
from typing import Any

from generation_pipeline.apps.obs_studio.capability_registry import validate_adapter_request
from generation_pipeline.apps.obs_studio.websocket_client import OBSWebSocketClient


def read(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--password-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    raw_request = read(args.request)
    request = raw_request
    response = {}
    error = None
    execution_attempts = 0
    transient_retries = 0
    try:
        registry = read(args.registry)
        request = validate_adapter_request(raw_request, registry)
        capability = next(
            record
            for record in registry["records"]
            if record["capability_id"] == request["capability_id"]
        )
        password = args.password_file.read_text(encoding="utf-8").strip()
        max_attempts = 2 if capability.get("idempotent") is True else 1
        for attempt in range(1, max_attempts + 1):
            execution_attempts = attempt
            try:
                with OBSWebSocketClient(args.host, args.port, password) as client:
                    response = client.call(request["request_type"], request["request_data"])
                status = response.get("requestStatus", {})
                transient = status.get("result") is False and status.get("code") == 207
                if not transient or attempt == max_attempts:
                    break
            except (TimeoutError, ConnectionError, OSError):
                if attempt == max_attempts:
                    raise
            transient_retries += 1
            time.sleep(0.25)
    except Exception as exc:
        error = {"type": type(exc).__name__, "message": str(exc)}
    request_status = response.get("requestStatus", {})
    output = {
        "schema_version": "obs_cli_adapter_result_v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "pass" if error is None and request_status.get("result") is True else "rejected",
        "capability_id": request.get("capability_id"),
        "request_type": request.get("request_type"),
        "request_status": request_status,
        "response_data": response.get("responseData"),
        "error": error,
        "execution_attempts": execution_attempts,
        "transient_retries": transient_retries,
        "controls": {
            "raw_config_mutations": 0,
            "gui_inputs": 0,
            "expected_inputs": 0,
            "case_specific_rules": 0,
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0 if output["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
