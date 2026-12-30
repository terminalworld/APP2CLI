from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from generation_pipeline.content_cache import content_key


STEPS = (
    "static_census",
    "task_spec",
    "semantic_classification",
    "gui_evidence",
    "capability_resolution",
    "command_validation",
    "action_equivalence",
    "cli_test",
    "test_equivalence",
    "mutation",
    "certificate",
)

FAILURE_CODES = {
    "source_parse_failed",
    "task_spec_invalid",
    "source_anchor_invalid",
    "semantic_state_unobservable",
    "gui_execution_timeout",
    "gui_execution_failed",
    "gui_evidence_incomplete",
    "candidate_contract_rejected",
    "qualification_failed",
    "command_generation_invalid",
    "command_execution_failed",
    "command_equivalence_failed",
    "cli_test_generation_invalid",
    "cli_test_execution_failed",
    "test_equivalence_failed",
    "mutation_survived",
    "certificate_failed",
}

StepHandler = Callable[[dict[str, Any]], Mapping[str, Any]]


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _artifact_hashes(artifacts: Mapping[str, Any]) -> dict[str, str]:
    hashes = {}
    for name, raw_path in sorted(artifacts.items()):
        path = Path(str(raw_path))
        if not path.is_file():
            raise FileNotFoundError(f"step artifact does not exist: {path}")
        hashes[name] = _sha256_file(path)
    return hashes


class BatchManifestRunner:
    def __init__(
        self,
        *,
        manifest_path: Path,
        handlers: Mapping[str, StepHandler],
        runner_revision: str,
    ):
        unknown = sorted(set(handlers) - set(STEPS))
        if unknown:
            raise ValueError(f"unknown batch steps: {unknown}")
        self.manifest_path = manifest_path.resolve()
        self.handlers = dict(handlers)
        self.runner_revision = runner_revision
        self.manifest = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.manifest_path.is_file():
            return {
                "schema_version": 1,
                "runner_revision": self.runner_revision,
                "step_order": list(STEPS),
                "cases": {},
            }
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        if (
            manifest.get("schema_version") != 1
            or manifest.get("step_order") != list(STEPS)
        ):
            raise ValueError("batch manifest contract mismatch")
        return manifest

    def _write(self) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.manifest_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                self.manifest,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.manifest_path)

    def _step_input_hash(
        self,
        *,
        step: str,
        case_input: Mapping[str, Any],
        steps: Mapping[str, Any],
    ) -> str:
        step_index = STEPS.index(step)
        upstream = {
            name: steps[name].get("artifact_sha256", {})
            for name in STEPS[:step_index]
            if name in steps
        }
        return content_key(
            {
                "runner_revision": self.runner_revision,
                "step": step,
                "case_input": dict(case_input),
                "upstream_artifacts": upstream,
            }
        )

    def run_case(
        self,
        *,
        case_id: str,
        case_input: Mapping[str, Any],
    ) -> dict[str, Any]:
        if not case_id:
            raise ValueError("case_id must be non-empty")
        case = self.manifest["cases"].setdefault(
            case_id,
            {
                "case_id": case_id,
                "status": "pending",
                "earliest_stop": None,
                "failure_code": None,
                "steps": {},
            },
        )
        case["case_input_sha256"] = content_key(case_input)
        steps = case["steps"]
        for step_index, step in enumerate(STEPS):
            handler = self.handlers.get(step)
            if handler is None:
                case["status"] = "pending"
                break
            input_sha256 = self._step_input_hash(
                step=step,
                case_input=case_input,
                steps=steps,
            )
            previous = steps.get(step)
            if (
                isinstance(previous, Mapping)
                and previous.get("status") == "passed"
                and previous.get("input_sha256") == input_sha256
            ):
                continue
            for downstream in STEPS[step_index:]:
                steps.pop(downstream, None)
            context = {
                "case_id": case_id,
                "case_input": dict(case_input),
                "step": step,
                "completed_steps": {
                    name: steps[name]
                    for name in STEPS[:step_index]
                    if name in steps
                },
            }
            started_at = datetime.now(timezone.utc).isoformat()
            steps[step] = {
                "status": "running",
                "failure_code": None,
                "reason": "",
                "started_at": started_at,
                "finished_at": None,
                "duration_seconds": None,
                "input_sha256": input_sha256,
                "artifacts": {},
                "artifact_sha256": {},
                "metrics": {},
            }
            case["status"] = "running"
            self._write()
            try:
                raw = dict(handler(context))
                status = raw.get("status")
                if status not in {"passed", "failed", "not_applicable"}:
                    raise ValueError(
                        f"{step} handler returned invalid status: {status!r}"
                    )
                failure_code = raw.get("failure_code")
                if status == "failed" and failure_code not in FAILURE_CODES:
                    raise ValueError(
                        f"{step} handler returned invalid failure code: "
                        f"{failure_code!r}"
                    )
                if status != "failed" and failure_code is not None:
                    raise ValueError(
                        f"{step} non-failure cannot have failure_code"
                    )
                artifacts = raw.get("artifacts", {})
                metrics = raw.get("metrics", {})
                if not isinstance(artifacts, Mapping) or not isinstance(
                    metrics, Mapping
                ):
                    raise ValueError(
                        f"{step} artifacts and metrics must be mappings"
                    )
                record = {
                    "status": (
                        "passed" if status == "passed" else "stopped"
                    ),
                    "failure_code": failure_code,
                    "reason": str(raw.get("reason", "")),
                    "started_at": started_at,
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "duration_seconds": (
                        datetime.now(timezone.utc)
                        - datetime.fromisoformat(started_at)
                    ).total_seconds(),
                    "input_sha256": input_sha256,
                    "artifacts": dict(artifacts),
                    "artifact_sha256": _artifact_hashes(artifacts),
                    "metrics": dict(metrics),
                }
            except Exception as error:
                default_code = {
                    "static_census": "source_parse_failed",
                    "task_spec": "task_spec_invalid",
                    "semantic_classification": "semantic_state_unobservable",
                    "gui_evidence": "gui_execution_failed",
                    "capability_resolution": "command_generation_invalid",
                    "command_validation": "command_execution_failed",
                    "action_equivalence": "command_equivalence_failed",
                    "cli_test": "cli_test_execution_failed",
                    "test_equivalence": "test_equivalence_failed",
                    "mutation": "mutation_survived",
                    "certificate": "certificate_failed",
                }[step]
                record = {
                    "status": "stopped",
                    "failure_code": default_code,
                    "reason": f"{type(error).__name__}: {error}",
                    "started_at": started_at,
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "duration_seconds": (
                        datetime.now(timezone.utc)
                        - datetime.fromisoformat(started_at)
                    ).total_seconds(),
                    "input_sha256": input_sha256,
                    "artifacts": {},
                    "artifact_sha256": {},
                    "metrics": {},
                }
            steps[step] = record
            if record["status"] == "stopped" and record["failure_code"] is not None:
                case["status"] = "stopped"
                case["earliest_stop"] = step
                case["failure_code"] = record["failure_code"]
                self._write()
                return case
            if record["status"] == "stopped":
                case["status"] = "gui_specific_only"
                case["earliest_stop"] = step
                case["failure_code"] = None
                self._write()
                return case
            self._write()
        else:
            case["status"] = "passed"
            case["earliest_stop"] = None
            case["failure_code"] = None
        self._write()
        return case

    def summary(self) -> dict[str, Any]:
        cases = list(self.manifest["cases"].values())
        return {
            "schema_version": 1,
            "cases": len(cases),
            "passed": sum(case["status"] == "passed" for case in cases),
            "stopped": sum(case["status"] == "stopped" for case in cases),
            "pending": sum(case["status"] == "pending" for case in cases),
            "gui_specific_only": sum(
                case["status"] == "gui_specific_only" for case in cases
            ),
            "earliest_stop": {
                step: sum(
                    case["earliest_stop"] == step for case in cases
                )
                for step in STEPS
            },
            "failure_codes": {
                code: sum(case["failure_code"] == code for case in cases)
                for code in sorted(FAILURE_CODES)
            },
        }
