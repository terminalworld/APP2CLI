#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"
sys.path.insert(0, str(SOURCE_ROOT))

from generation_pipeline.upstream_batch import run_source_gui_batch


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--phase-b-directory", type=Path, required=True)
    parser.add_argument("--runtime-app", type=Path, required=True)
    parser.add_argument("--profile-template", type=Path, required=True)
    parser.add_argument("--probe-timeout-seconds", type=int, default=300)
    parser.add_argument("--startup-wait-seconds", type=int, default=12)
    parser.add_argument(
        "--external-writer-timeout-seconds", type=int, default=90
    )
    parser.add_argument(
        "--no-adapted-writer-creation",
        dest="adapted_writer_creation",
        action="store_false",
    )
    parser.set_defaults(adapted_writer_creation=True)
    args = parser.parse_args()
    if not args.batch_id.replace("_", "").isalnum():
        parser.error("--batch-id must contain only letters, numbers, underscores")
    batch_dir = PROJECT_ROOT / "runs" / "phase_c" / args.batch_id
    batch_dir.mkdir(parents=True, exist_ok=False)
    phase_b_directory = args.phase_b_directory.resolve()
    phase_b_summary_path = phase_b_directory / "01_phase_b_summary.json"
    phase_b_summary = json.loads(
        phase_b_summary_path.read_text(encoding="utf-8")
    )
    runtime_app = args.runtime_app.resolve()
    profile_template = args.profile_template.resolve()
    config = {
        "schema_version": 1,
        "started_at": datetime.now().astimezone().isoformat(),
        "batch_id": args.batch_id,
        "phase_b_summary": str(phase_b_summary_path),
        "runtime_app": str(runtime_app),
        "profile_template": str(profile_template),
        "probe_timeout_seconds": args.probe_timeout_seconds,
        "startup_wait_seconds": args.startup_wait_seconds,
        "external_writer_timeout_seconds": (
            args.external_writer_timeout_seconds
        ),
        "adapted_writer_creation": args.adapted_writer_creation,
        "formal_attempts_per_eligible_case": 1,
        "manual_edit_count": 0,
    }
    (batch_dir / "00_config.json").write_text(
        json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    summary = run_source_gui_batch(
        project_root=SOURCE_ROOT,
        batch_directory=batch_dir,
        phase_b_summary=phase_b_summary,
        phase_b_directory=phase_b_directory,
        runtime_app=runtime_app,
        profile_template=profile_template,
        run_prefix=args.batch_id,
        probe_timeout_seconds=args.probe_timeout_seconds,
        startup_wait_seconds=args.startup_wait_seconds,
        external_writer_timeout_seconds=(
            args.external_writer_timeout_seconds
        ),
        adapted_writer_creation=args.adapted_writer_creation,
    )
    (batch_dir / "01_phase_c_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (batch_dir / "02_manual_validation_checklist.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "status": "pending_manual_validation",
                "requirements": summary["manual_validation_checklist"],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
