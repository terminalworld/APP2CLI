from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

from generation_pipeline.validation.source_test_oracle_replay.runner import (
    classify_omission_variant,
    run_derived_source_test,
)


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_").lower()


def _unique_run_prefix(value: str, *, max_length: int = 68) -> str:
    slug = _slug(value)
    digest = hashlib.sha256(slug.encode("utf-8")).hexdigest()[:10]
    head = slug[: max_length - len(digest) - 1].rstrip("_")
    return f"{head}_{digest}"


def _safe_run(**options: Any) -> dict[str, Any]:
    try:
        return run_derived_source_test(**options)
    except Exception as error:
        return {
            "passed": False,
            "execution_exception": f"{type(error).__name__}: {error}",
            "run_id": options.get("run_id"),
        }


def execute_stor_wave(
    *,
    project_root: Path,
    records: Iterable[Mapping[str, Any]],
    wave_id: str,
    state_path: Path,
    lo_app: Path,
    source_root: Path,
    profile_template: Path,
    common_definitions: Iterable[str] = (),
    baseline_cache_path: Path | None = None,
) -> dict[str, Any]:
    records = list(records)
    state = (
        json.loads(state_path.read_text(encoding="utf-8"))
        if state_path.is_file()
        else {
            "schema_version": 1,
            "wave_id": wave_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "records": {},
        }
    )
    if state.get("wave_id") != wave_id:
        raise ValueError("STOR resume state belongs to a different wave")
    baseline_cache = (
        json.loads(baseline_cache_path.read_text(encoding="utf-8"))
        if baseline_cache_path is not None and baseline_cache_path.is_file()
        else {}
    )
    for record in records:
        if record.get("status") != "fixed":
            raise ValueError("STOR wave contains an unfixed record")
        key = f"{record['source_id']}:{record['intent_id']}"
        existing = state["records"].get(key, {})
        if existing.get("terminal") is True:
            continue
        attempt = int(existing.get("attempt", 0)) + 1
        entry = {
            "source_id": record["source_id"],
            "intent_id": record["intent_id"],
            "module": record["module"],
            "lifecycle": record["lifecycle"],
            "attempt": attempt,
            "phase": "baseline",
            "terminal": False,
        }
        state["records"][key] = entry
        _write(state_path, state)
        prefix = _unique_run_prefix(f"stor_{wave_id}_{key}_a{attempt}")
        source_test = source_root / str(record["source_repo_relpath"])
        common = dict(
            project_root=project_root,
            record=record,
            lo_app=lo_app,
            source_root=source_root,
            profile_template=profile_template,
            extra_definitions=tuple(common_definitions),
        )
        baseline_key = f"{record['source_id']}:{record['source_method_sha256']}"
        baseline = baseline_cache.get(baseline_key)
        if not isinstance(baseline, Mapping) or baseline.get("passed") is not True:
            baseline = _safe_run(
                **common,
                run_id=prefix + "_baseline",
                omit_command=False,
                evidence_test=source_test,
            )
            if baseline["passed"] is True and baseline_cache_path is not None:
                baseline_cache[baseline_key] = baseline
                _write(baseline_cache_path, baseline_cache)
        else:
            baseline = {**baseline, "reused_from_baseline_cache": True}
        entry["baseline"] = baseline
        if baseline["passed"] is not True:
            entry.update(
                phase="terminal",
                terminal=True,
                status="stor_failed",
                reason_code="source_baseline_failed",
            )
            _write(state_path, state)
            continue
        entry["phase"] = "cli"
        _write(state_path, state)
        cli = _safe_run(
            **common, run_id=prefix + "_cli", omit_command=False
        )
        entry["cli"] = cli
        if cli["passed"] is not True:
            entry.update(
                phase="terminal",
                terminal=True,
                status="stor_failed",
                reason_code="stor_runtime_failed",
            )
            _write(state_path, state)
            continue
        entry["phase"] = "omission"
        _write(state_path, state)
        omission = _safe_run(
            **common, run_id=prefix + "_omission", omit_command=True
        )
        strength, strength_reason = classify_omission_variant(
            project_root=project_root,
            run=omission,
            oracle_evaluation_lines=record["transformation"][
                "oracle_evaluation_lines"
            ],
        )
        entry.update(
            phase="terminal",
            terminal=True,
            status="stor_pass",
            reason_code="",
            omission=omission,
            oracle_strength=strength,
            oracle_strength_reason=strength_reason,
            certificate={
                "baseline_passed": True,
                "external_cli_passed": True,
                "assertions_preserved": record["transformation"][
                    "assertion_preserved"
                ]
                is True,
                "request_preserved": True,
                "expected_or_post_state_used_for_request": False,
            },
        )
        _write(state_path, state)
    state["completed_at"] = datetime.now(timezone.utc).isoformat()
    state["complete"] = all(
        item.get("terminal") is True for item in state["records"].values()
    ) and len(state["records"]) == len(records)
    _write(state_path, state)
    return state


__all__ = ["execute_stor_wave"]
