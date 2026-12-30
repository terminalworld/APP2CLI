from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from generation_pipeline.validation.source_test_oracle_replay.contracts import STORContractError, validate_lifecycle


_FILTERS = {
    "libreoffice_writer": (".odt", "writer8"),
    "libreoffice_impress": (".odp", "impress8"),
    "libreoffice_calc": (".ods", "calc8"),
}


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise STORContractError(f"STOR runtime environment omitted {name}")
    return value


def _property(uno: Any, name: str, value: Any) -> Any:
    item = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
    item.Name = name
    item.Value = value
    return item


def _store(document: Any, path: Path, filter_name: str) -> None:
    import uno

    path.parent.mkdir(parents=True, exist_ok=True)
    document.storeToURL(
        uno.systemPathToFileUrl(str(path.resolve())),
        (_property(uno, "FilterName", filter_name), _property(uno, "Overwrite", True)),
    )


def _close(document: Any) -> None:
    close = getattr(document, "close", None)
    if callable(close):
        close(True)
    else:
        document.dispose()


def _reopen(path: Path, connection_url: str) -> Any:
    import uno

    local_context = uno.getComponentContext()
    resolver = local_context.ServiceManager.createInstanceWithContext(
        "com.sun.star.bridge.UnoUrlResolver", local_context
    )
    remote_context = resolver.resolve(connection_url)
    desktop = remote_context.ServiceManager.createInstanceWithContext(
        "com.sun.star.frame.Desktop", remote_context
    )
    document = desktop.loadComponentFromURL(
        uno.systemPathToFileUrl(str(path.resolve())), "_blank", 0, ()
    )
    if document is None:
        raise STORContractError("STOR could not reopen CLI output artifact")
    return document


def _current_document(connection_url: str) -> Any:
    import uno

    local_context = uno.getComponentContext()
    resolver = local_context.ServiceManager.createInstanceWithContext(
        "com.sun.star.bridge.UnoUrlResolver", local_context
    )
    remote_context = resolver.resolve(connection_url)
    desktop = remote_context.ServiceManager.createInstanceWithContext(
        "com.sun.star.frame.Desktop", remote_context
    )
    document = desktop.getCurrentComponent()
    if document is None:
        raise STORContractError("STOR UNO session has no current document")
    return document


def stor_execute_fixed_action(*, document: Any, lifecycle: str) -> Any:
    validate_lifecycle(lifecycle)
    payload_path = Path(_required_environment("GUI_CLI_STOR_PAYLOAD"))
    output_dir = Path(_required_environment("GUI_CLI_ACTION_OUTPUT_DIR")) / "stor"
    output_dir.mkdir(parents=True, exist_ok=True)
    pipe_name = _required_environment("GUI_CLI_ACTION_PIPE")
    connection_url = (
        f"uno:pipe,name={pipe_name};urp;StarOffice.ComponentContext"
    )
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    app = payload.get("app")
    if app not in _FILTERS:
        raise STORContractError(f"unregistered STOR app: {app}")
    suffix, filter_name = _FILTERS[app]
    result_path = output_dir / "external_cli_result.json"
    command = [
        sys.executable,
        "-m",
        "generation_pipeline.validation.source_test_oracle_replay.cli",
        "--payload",
        str(payload_path),
        "--result",
        str(result_path),
        "--connection-url",
        connection_url,
        "--lifecycle",
        lifecycle,
    ]
    omit = os.environ.get("GUI_CLI_STOR_OMIT_COMMAND") == "1"
    if omit:
        command.append("--omit-command")
    output_artifact = None
    if lifecycle == "artifact_reopen_rebind":
        if document is None:
            document = _current_document(connection_url)
        input_artifact = output_dir / ("pre" + suffix)
        output_artifact = output_dir / ("post" + suffix)
        _store(document, input_artifact, filter_name)
        _close(document)
        command.extend(
            [
                "--input-artifact",
                str(input_artifact),
                "--output-artifact",
                str(output_artifact),
            ]
        )
    completed = subprocess.run(
        command, text=True, capture_output=True, timeout=90, check=False
    )
    (output_dir / "external_cli_process.json").write_text(
        json.dumps(
            {
                "argv": command,
                "returncode": completed.returncode,
                "stdout": completed.stdout,
                "stderr": completed.stderr,
                "command_omitted": omit,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    if completed.returncode != 0 or not result_path.is_file():
        raise STORContractError(
            "external STOR CLI failed: " + completed.stderr.strip()
        )
    if output_artifact is not None:
        return _reopen(output_artifact, connection_url)
    return document


__all__ = ["stor_execute_fixed_action"]
