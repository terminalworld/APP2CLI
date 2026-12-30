#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from generation_pipeline.apps.obs_studio.websocket_client import OBSWebSocketClient


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--password-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--deadline-seconds", type=float, default=45.0)
    args = parser.parse_args()
    password = args.password_file.read_text(encoding="utf-8").strip()
    deadline = time.monotonic() + args.deadline_seconds
    attempts = 0
    last_error = None
    response_data = None
    while time.monotonic() < deadline:
        attempts += 1
        try:
            with OBSWebSocketClient(args.host, args.port, password, timeout=3.0) as client:
                version = client.call("GetVersion", {})
                inputs = client.call("GetInputList", {})
            if (
                version.get("requestStatus", {}).get("result") is True
                and inputs.get("requestStatus", {}).get("result") is True
                and isinstance(inputs.get("responseData", {}).get("inputs"), list)
            ):
                response_data = {
                    "obs_web_socket_version": version.get("responseData", {}).get("obsWebSocketVersion"),
                    "rpc_version": version.get("responseData", {}).get("rpcVersion"),
                    "input_count": len(inputs["responseData"]["inputs"]),
                }
                break
            last_error = {"type": "NotReady", "message": str(inputs.get("requestStatus"))}
        except Exception as exc:
            last_error = {"type": type(exc).__name__, "message": str(exc)}
        time.sleep(0.25)
    status = "pass" if response_data is not None else "fail"
    output = {
        "schema_version": "obs_target_readiness_v1",
        "status": status,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "attempts": attempts,
        "response": response_data,
        "last_error": last_error,
        "controls": {"mutations": 0, "expected_inputs": 0, "case_specific_rules": 0},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0 if status == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
