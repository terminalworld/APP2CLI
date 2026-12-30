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

from generation_pipeline.catalog import CLICatalogAgent
from generation_pipeline.config import PipelineConfig
from generation_pipeline.upstream_gates import (
    build_phase_e_summary,
    run_obligation_routed_generation_summary,
)
from generation_pipeline.providers import ReplayProvider, build_provider


def write_json(path: Path, value) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--phase-b-directory", type=Path, required=True)
    parser.add_argument("--phase-c-directory", type=Path, required=True)
    parser.add_argument(
        "--provider",
        choices=("codex_cli", "openai_compatible", "replay"),
    )
    parser.add_argument("--model")
    parser.add_argument("--replay-dir", type=Path)
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "pipeline_config.json",
    )
    args = parser.parse_args()
    if not args.batch_id.replace("_", "").isalnum():
        parser.error("--batch-id must contain only letters, numbers, underscores")

    batch_dir = PROJECT_ROOT / "runs" / "batch_generation" / args.batch_id
    batch_dir.mkdir(parents=True, exist_ok=False)
    phase_b_path = args.phase_b_directory.resolve() / "01_phase_b_summary.json"
    phase_c_path = args.phase_c_directory.resolve() / "01_phase_c_summary.json"
    phase_b = json.loads(phase_b_path.read_text(encoding="utf-8"))
    phase_c = json.loads(phase_c_path.read_text(encoding="utf-8"))
    config = PipelineConfig.load(
        args.config,
        provider=args.provider,
        model=args.model,
    )
    write_json(
        batch_dir / "00_config.json",
        {
            "schema_version": 1,
            "started_at": datetime.now().astimezone().isoformat(),
            "batch_id": args.batch_id,
            "phase_b_summary": str(phase_b_path),
            "phase_c_summary": str(phase_c_path),
            "policy": "precheck_routes_missing_capabilities_to_provider_neutral_generation",
            "provider": config.provider,
            "model": config.model,
            "manual_edit_count": 0,
        },
    )
    catalog = CLICatalogAgent(
        python_executable=config.python_executable,
        harness_root=config.harness_root,
        working_directory=PROJECT_ROOT,
        timeout_seconds=config.timeout_seconds,
    ).run()
    write_json(batch_dir / "01_cli_catalog.json", catalog)
    if config.provider == "replay":
        if args.replay_dir is None:
            parser.error("--provider replay requires --replay-dir")
        provider = ReplayProvider(args.replay_dir.resolve())
    else:
        provider = build_provider(config, PROJECT_ROOT)
    phase_d = run_obligation_routed_generation_summary(
        phase_b_summary=phase_b,
        phase_c_summary=phase_c,
        cli_catalog=catalog,
        provider=provider,
        config=config,
        output_directory=batch_dir,
        synthetic_fixture=(
            SOURCE_ROOT
            / "writer_harness/synthetic_command_cases.json"
        ),
    )
    write_json(batch_dir / "02_phase_d_summary.json", phase_d)
    phase_e = build_phase_e_summary(phase_d)
    write_json(batch_dir / "03_phase_e_summary.json", phase_e)
    print(json.dumps({"phase_d": phase_d, "phase_e": phase_e}, indent=2))


if __name__ == "__main__":
    main()
