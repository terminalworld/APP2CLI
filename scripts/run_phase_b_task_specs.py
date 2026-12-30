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

from generation_pipeline.upstream_batch import (
    build_execution_contexts,
    load_fixed_cohort,
    run_task_spec_batch,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument(
        "--provider", choices=("codex_cli", "openai_compatible"), default="codex_cli"
    )
    parser.add_argument("--model")
    args = parser.parse_args()
    if not args.batch_id.replace("_", "").isalnum():
        parser.error("--batch-id must contain only letters, numbers, underscores")
    batch_dir = PROJECT_ROOT / "runs" / "phase_b" / args.batch_id
    batch_dir.mkdir(parents=True, exist_ok=False)
    cohort_path = args.cohort.resolve()
    cohort = load_fixed_cohort(cohort_path, SOURCE_ROOT)
    contexts = build_execution_contexts(
        cohort, SOURCE_ROOT, batch_dir / "execution_contexts"
    )
    config = {
        "schema_version": 1,
        "started_at": datetime.now().astimezone().isoformat(),
        "batch_id": args.batch_id,
        "cohort": str(cohort_path),
        "cohort_fixed_at": cohort["fixed_at"],
        "provider": args.provider,
        "model": args.model or "",
        "cases": [item["case_id"] for item in contexts],
        "llm_calls_planned": len(contexts),
        "manual_edit_count": 0,
    }
    (batch_dir / "00_config.json").write_text(
        json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    summary = run_task_spec_batch(
        project_root=SOURCE_ROOT,
        batch_directory=batch_dir,
        contexts=contexts,
        provider=args.provider,
        model=args.model,
        run_prefix=args.batch_id,
    )
    (batch_dir / "01_phase_b_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
