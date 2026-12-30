from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Mapping

from generation_pipeline.apps.libreoffice.app_registry import app_registration
from generation_pipeline.validation.source_test_oracle_replay.contracts import validate_fixed_request, validate_lifecycle


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"STOR JSON input must be an object: {path}")
    return value


def execute_payload(
    *,
    payload: Mapping[str, Any],
    lifecycle: str,
    connection_url: str,
    input_artifact: Path | None = None,
    output_artifact: Path | None = None,
    omit_command: bool = False,
) -> dict[str, Any]:
    validate_lifecycle(lifecycle)
    request = payload.get("request")
    seed = payload.get("seed", {})
    app = payload.get("app")
    if not isinstance(request, Mapping) or not isinstance(seed, Mapping):
        raise ValueError("STOR payload requires fixed request and seed objects")
    if not isinstance(app, str):
        raise ValueError("STOR payload requires app identity")
    validate_fixed_request(request)
    registration = app_registration(app)
    if request.get("capability") not in registration.capability_catalog:
        raise ValueError("fixed capability is not registered for the STOR app")
    connector = registration.connector_factory(connection_url=connection_url)
    records = [connector.connect().to_dict()]
    if lifecycle == "attached_uno_session":
        connector.document = connector.desktop.getCurrentComponent()
        connector.owns_document = False
        if connector.document is None:
            raise ValueError("attached UNO session has no current document")
    else:
        if input_artifact is None or output_artifact is None:
            raise ValueError("artifact lifecycle requires input and output paths")
        rebound_seed = dict(seed)
        rebound_seed["artifact_path"] = str(input_artifact.resolve())
        records.append(connector.reset(rebound_seed).to_dict())
    if not omit_command:
        records.append(
            connector.execute(
                str(request["capability"]), dict(request["arguments"])
            ).to_dict()
        )
    if lifecycle == "artifact_reopen_rebind":
        records.append(connector.export_artifact(output_artifact).to_dict())
        records.append(connector.teardown().to_dict())
    return {
        "status": "passed",
        "transport": (
            "external_cli_attached_uno_session"
            if lifecycle == "attached_uno_session"
            else "external_cli_artifact_reopen_rebind"
        ),
        "lifecycle": lifecycle,
        "command_omitted": omit_command,
        "command": request["command"],
        "capability": request["capability"],
        "records": records,
        "output_artifact": str(output_artifact) if output_artifact else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--payload", type=Path, required=True)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--connection-url", required=True)
    parser.add_argument(
        "--lifecycle",
        choices=("attached_uno_session", "artifact_reopen_rebind"),
        required=True,
    )
    parser.add_argument("--input-artifact", type=Path)
    parser.add_argument("--output-artifact", type=Path)
    parser.add_argument("--omit-command", action="store_true")
    args = parser.parse_args()
    result = execute_payload(
        payload=_json(args.payload),
        lifecycle=args.lifecycle,
        connection_url=args.connection_url,
        input_artifact=args.input_artifact,
        output_artifact=args.output_artifact,
        omit_command=args.omit_command,
    )
    args.result.parent.mkdir(parents=True, exist_ok=True)
    args.result.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
