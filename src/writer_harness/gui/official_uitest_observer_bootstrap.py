#!/usr/bin/env python3

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from generation_pipeline.intent_observation import RestrictedLineObserver


def main() -> None:
    if len(sys.argv) < 2:
        raise RuntimeError("official UITest bootstrap requires test_main.py")
    test_main = Path(sys.argv[1]).resolve()
    if not test_main.is_file():
        raise FileNotFoundError(test_main)
    plan_path = Path(os.environ["GUI_CLI_INTENT_OBSERVATION_PLAN"]).resolve()
    output_dir = Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"]).resolve()
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    observer = RestrictedLineObserver(
        plan,
        journal_path=output_dir / "intent_gui_observations.json",
        artifact_directory=output_dir / "intent_artifacts",
        artifact_phases=("pre",),
    )
    sys.argv = [str(test_main), *sys.argv[2:]]
    namespace = {
        "__name__": "__main__",
        "__file__": str(test_main),
        "__package__": None,
    }
    observer.install()
    try:
        source = test_main.read_text(encoding="utf-8")
        exec(compile(source, str(test_main), "exec"), namespace, namespace)
    finally:
        observer.uninstall()
        observer.write_result(output_dir / "intent_gui_observations.json")


if __name__ == "__main__":
    main()
