from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
from typing import Any

from generation_pipeline.apps.shotcut.capability_registry import CAPABILITY_REGISTRY
from generation_pipeline.apps.shotcut.profile_semantics import read_mlt_profile
from generation_pipeline.apps.shotcut.target_contract import validate_shotcut_target_request


def execute_shotcut_request(
    request: dict[str, Any],
    *,
    melt_binary: str | Path,
    mlt_root: str | Path,
) -> dict[str, Any]:
    validate_shotcut_target_request(request)
    capability = CAPABILITY_REGISTRY[request["capability"]]
    if capability["surface"] != "official_mlt_melt_cli":
        raise ValueError("capability is not mapped to the qualified Tier A surface")
    mlt_root = Path(mlt_root).resolve()
    profile = read_mlt_profile(mlt_root / "share/mlt-7/profiles", request["arguments"]["profile_name"])
    output = Path(request["output_path"])
    if output.exists():
        raise FileExistsError(f"refusing to overwrite Target output: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [
        str(Path(melt_binary).resolve()),
        "-profile", profile["profile_name"],
        "color:black", "out=0",
        "-consumer", f"xml:{output}",
    ]
    environment = dict(os.environ)
    environment.update(
        {
            "MLT_REPOSITORY": str(mlt_root / "lib/mlt-7"),
            "MLT_DATA": str(mlt_root / "share/mlt-7"),
            "MLT_PROFILES_PATH": str(mlt_root / "share/mlt-7/profiles"),
            "LD_LIBRARY_PATH": str(mlt_root / "lib") + (":" + environment["LD_LIBRARY_PATH"] if environment.get("LD_LIBRARY_PATH") else ""),
        }
    )
    completed = subprocess.run(
        command,
        env=environment,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    status = "pass" if completed.returncode == 0 and output.is_file() and output.stat().st_size > 0 else "fail"
    return {
        "schema_version": "shotcut_target_execution_v1",
        "status": status,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "request_id": request["request_id"],
        "capability": request["capability"],
        "surface": capability["surface"],
        "returncode": completed.returncode,
        "output_path": str(output),
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "controls": {
            "raw_command_passthrough": 0,
            "raw_xml_edit": 0,
            "private_handler": 0,
            "gui_expected_inputs": 0,
            "case_specific_rules": 0,
        },
    }
