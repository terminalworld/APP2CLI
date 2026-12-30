from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys


PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT))


def mark(output_dir: Path, name: str, **details: object) -> None:
    path = output_dir / f"{name}.json"
    path.write_text(
        json.dumps(
            {
                "stage": name,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                **details,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    output_dir = args.output_dir.resolve()

    mark(output_dir, "python_started", executable=sys.executable)
    mark(output_dir, "uno_import_started")
    import uno

    mark(output_dir, "uno_imported", module_file=getattr(uno, "__file__", None))
    mark(output_dir, "uno_context_started")
    context = uno.getComponentContext()
    details: dict[str, object] = {"context_type": type(context).__name__}
    if os.environ.get("GUI_CLI_PROBE_SCRIPT_PROVIDER") == "1":
        import_available = False
        import_error = None
        try:
            from com.sun.star.script.provider import (
                theMasterScriptProviderFactory,
            )

            del theMasterScriptProviderFactory
            import_available = True
        except Exception as error:
            import_error = f"{type(error).__name__}: {error}"

        singleton_available = False
        singleton_error = None
        singleton_type = None
        try:
            singleton = context.getValueByName(
                "/singletons/com.sun.star.script.provider."
                "theMasterScriptProviderFactory"
            )
            singleton_available = singleton is not None
            singleton_type = type(singleton).__name__
        except Exception as error:
            singleton_error = f"{type(error).__name__}: {error}"
        constant_import_available = False
        constant_import_error = None
        try:
            from com.sun.star.awt.FontSlant import ITALIC

            del ITALIC
            constant_import_available = True
        except Exception as error:
            constant_import_error = f"{type(error).__name__}: {error}"
        details["script_provider_probe"] = {
            "dynamic_import_available": import_available,
            "dynamic_import_error": import_error,
            "constant_import_available": constant_import_available,
            "constant_import_error": constant_import_error,
            "context_singleton_available": singleton_available,
            "context_singleton_error": singleton_error,
            "context_singleton_type": singleton_type,
        }
    mark(output_dir, "uno_context_created", **details)

    connector_request = os.environ.get("GUI_CLI_CONNECTOR_REQUEST")
    if connector_request:
        from generation_pipeline.apps.libreoffice.app_registry import (
            WRITER_APP,
            create_connector,
        )
        from generation_pipeline.same_app_execution import execute_request

        request_path = Path(connector_request).resolve()
        payload = json.loads(request_path.read_text(encoding="utf-8"))
        request = payload["request"]
        seed = payload.get("seed")
        export_path = payload.get("export_path")
        mark(
            output_dir,
            "same_app_connector_started",
            backend=request.get("backend"),
            capability=request.get("capability"),
        )
        pipe_name = os.environ.get("GUI_CLI_ACTION_PIPE")
        connection_url = (
            f"uno:pipe,name={pipe_name};urp;StarOffice.ComponentContext"
            if pipe_name
            else None
        )
        result = execute_request(
            create_connector(
                str(request.get("app", WRITER_APP)),
                uno_module=uno,
                connection_url=connection_url,
            ),
            request,
            seed=seed,
            export_path=Path(export_path) if export_path else None,
        )
        result["execution_process"] = {
            "entrypoint": str(Path(__file__).resolve()),
            "python_executable": sys.executable,
            "application_context": "live_libreoffice_uno",
        }
        mark(output_dir, "same_app_connector_complete", result=result)


if __name__ == "__main__":
    main()
