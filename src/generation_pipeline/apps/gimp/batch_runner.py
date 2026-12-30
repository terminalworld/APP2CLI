from __future__ import annotations

from pathlib import Path
import subprocess
from typing import Any

from generation_pipeline.apps.gimp.environment_check import runtime_environment


def run_gimp_batch(
    *,
    binary: str | Path,
    install_root: str | Path,
    deps_root: str | Path,
    profile_root: str | Path,
    script_path: str | Path,
    variables: dict[str, str],
    extra_environment: dict[str, str] | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    script = Path(script_path).read_text(encoding="utf-8")
    environment = runtime_environment(
        install_root=install_root,
        deps_root=deps_root,
        profile_root=profile_root,
    )
    environment.update({key: str(value) for key, value in variables.items()})
    if extra_environment:
        environment.update({key: str(value) for key, value in extra_environment.items()})
    completed = subprocess.run(
        [
            str(Path(binary).resolve()),
            "--no-interface",
            "--no-splash",
            "--no-data",
            "--no-fonts",
            "--new-instance",
            "--batch-interpreter=python-fu-eval",
            "--batch=-",
            "--quit",
        ],
        env=environment,
        input=script,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    return {
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }
