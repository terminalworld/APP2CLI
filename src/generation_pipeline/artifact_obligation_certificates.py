from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

ARTIFACT_ROLES = {
    "config",
    "task_spec",
    "semantic_intents",
    "gui_evidence",
    "source_gui_test",
    "approved_command",
    "command_execution",
    "command_equivalence",
    "generated_cli_test",
    "bound_cli_test",
    "cli_test_execution",
    "test_equivalence",
    "mutation",
    "summary",
}
EXECUTION_SCOPE = "artifact_model_with_real_libreoffice_export"


class ArtifactCertificateError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inside(path: Path, root: Path) -> Path:
    result = path.expanduser().resolve()
    try:
        result.relative_to(root.resolve())
    except ValueError as error:
        raise ArtifactCertificateError(
            f"certificate artifact escapes project root: {result}"
        ) from error
    return result


def _manifest_bundle(
    manifest_path: Path, root: Path
) -> tuple[dict[str, Any], dict[str, Path]]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (
        not isinstance(manifest, dict)
        or set(manifest)
        != {
            "schema_version",
            "certificate_id",
            "task_id",
            "intent_id",
            "artifacts",
        }
        or manifest.get("schema_version") != 1
    ):
        raise ArtifactCertificateError("certificate manifest shape mismatch")
    raw = manifest["artifacts"]
    if not isinstance(raw, dict) or set(raw) != ARTIFACT_ROLES:
        raise ArtifactCertificateError("certificate artifact roles mismatch")
    paths = {}
    for role, value in raw.items():
        if not isinstance(value, str):
            raise ArtifactCertificateError(
                "certificate paths must be strings"
            )
        path = Path(value)
        if not path.is_absolute():
            path = root / path
        path = _inside(path, root)
        if not path.is_file():
            raise ArtifactCertificateError(
                f"certificate artifact is missing: {path}"
            )
        paths[role] = path
    return manifest, paths


def _read_values(
    artifacts: Mapping[str, Mapping[str, Any]],
    root: Path,
    check: Any,
) -> tuple[dict[str, Path], dict[str, dict[str, Any]]]:
    paths: dict[str, Path] = {}
    values: dict[str, dict[str, Any]] = {}
    check(
        "artifact_roles_exact",
        set(artifacts) == ARTIFACT_ROLES,
        "certificate artifact roles changed",
    )
    if set(artifacts) != ARTIFACT_ROLES:
        return paths, values
    for role in sorted(ARTIFACT_ROLES):
        record = artifacts.get(role)
        valid = (
            isinstance(record, Mapping)
            and set(record) == {"path", "sha256"}
            and isinstance(record.get("path"), str)
            and isinstance(record.get("sha256"), str)
        )
        path: Path | None = None
        if valid:
            try:
                path = _inside(root / str(record["path"]), root)
                valid = (
                    path.is_file()
                    and sha256_file(path) == record["sha256"]
                )
            except (OSError, ArtifactCertificateError):
                valid = False
        check(
            "artifact_" + role + "_hash",
            valid,
            f"{role} is missing, outside the project, or hash-mismatched",
        )
        if not valid or path is None:
            continue
        paths[role] = path
        if role == "source_gui_test":
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            check(
                "artifact_" + role + "_json",
                False,
                f"{role} is not readable JSON",
            )
            continue
        if not isinstance(value, dict):
            check(
                "artifact_" + role + "_json",
                False,
                f"{role} must contain a JSON object",
            )
            continue
        values[role] = value
    return paths, values


def verify_artifact_obligation_certificate(
    certificate: Mapping[str, Any], project_root: Path
) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    rejections: list[dict[str, str]] = []

    def check(name: str, condition: Any, detail: str) -> None:
        passed = condition is True
        checks[name] = passed
        if not passed:
            rejections.append({"code": name, "detail": detail})

    check(
        "certificate_shape",
        set(certificate)
        == {
            "schema_version",
            "certificate_id",
            "task_id",
            "intent_id",
            "claim_scope",
            "artifacts",
            "verification",
        }
        and certificate.get("schema_version") == 1,
        "certificate keys or schema version changed",
    )
    claim = certificate.get("claim_scope")
    check(
        "claim_scope_honest",
        claim
        == {
            "equivalence": "observation_contract_relative",
            "execution_scope": EXECUTION_SCOPE,
            "global_gui_cli_equivalence_claimed": False,
        },
        "claim scope overstates generated-command evidence",
    )
    raw_artifacts = certificate.get("artifacts")
    check(
        "artifacts_present",
        isinstance(raw_artifacts, Mapping),
        "artifacts must be an object",
    )
    if not isinstance(raw_artifacts, Mapping):
        return {
            "passed": False,
            "checks": checks,
            "rejections": rejections,
        }
    paths, values = _read_values(raw_artifacts, project_root, check)
    if set(paths) != ARTIFACT_ROLES or set(values) != (
        ARTIFACT_ROLES - {"source_gui_test"}
    ):
        return {
            "passed": False,
            "checks": checks,
            "rejections": rejections,
        }

    task_id = certificate.get("task_id")
    intent_id = certificate.get("intent_id")
    task_spec = values["task_spec"]
    semantic = values["semantic_intents"]
    intents = [
        item
        for item in semantic.get("intents", [])
        if isinstance(item, dict) and item.get("intent_id") == intent_id
    ]
    intent = intents[0] if len(intents) == 1 else {}
    checkpoint_ids = list(intent.get("checkpoint_ids", []))
    check(
        "identity_exact",
        isinstance(task_id, str)
        and isinstance(intent_id, str)
        and task_spec.get("task_id") == task_id
        and semantic.get("task_id") == task_id
        and len(intents) == 1,
        "task or intent identity is inconsistent",
    )

    config = values["config"]
    gui = values["gui_evidence"]
    source_hash = sha256_file(paths["source_gui_test"])
    gui_intents = [
        item
        for item in gui.get("intents", [])
        if isinstance(item, dict) and item.get("intent_id") == intent_id
    ]
    gui_intent = gui_intents[0] if len(gui_intents) == 1 else {}
    check(
        "source_gui_evidence_exact",
        config.get("source_gui_test_sha256") == source_hash
        and gui.get("source_sha256") == source_hash
        and gui.get("source_test_unchanged") is True
        and len(gui_intents) == 1
        and gui_intent.get("status") == "evidence_complete"
        and gui_intent.get("delta", {}).get("status") == "complete",
        "source hash or GUI boundary evidence is incomplete",
    )

    implementation = values["approved_command"]
    check(
        "generated_command_exact",
        implementation.get("status") == "generated"
        and implementation.get("task_id") == task_id
        and implementation.get("intent_id") == intent_id,
        "approved generated implementation is not bound to this intent",
    )
    command_execution = values["command_execution"]
    command_equivalence = values["command_equivalence"]
    command_checks = command_equivalence.get("checks")
    check(
        "command_equivalence_complete",
        command_execution.get("passed") is True
        and command_execution.get("task_id") == task_id
        and command_execution.get("intent_id") == intent_id
        and command_execution.get("action_equivalence")
        == command_equivalence
        and command_equivalence.get("equivalent") is True
        and isinstance(command_checks, Mapping)
        and bool(command_checks)
        and all(command_checks.values()),
        "generated command did not preserve the GUI action transition",
    )

    generated_test = values["generated_cli_test"]
    bound_test = values["bound_cli_test"]
    generated_actions = generated_test.get("actions", [])
    generated_action = (
        generated_actions[0]
        if isinstance(generated_actions, list) and len(generated_actions) == 1
        else {}
    )
    action_argv = generated_action.get("argv", [])
    declared_flags = [
        "--" + str(parameter.get("name", "")).replace("_", "-")
        for parameter in implementation.get("parameters", [])
    ]
    actual_flags = action_argv[1::2] if isinstance(action_argv, list) else []
    expected_checkpoints = [
        {"checkpoint_id": checkpoint_id, "expected": True}
        for checkpoint_id in checkpoint_ids
    ]
    check(
        "cli_test_contract_exact",
        generated_test == bound_test
        and generated_test.get("task_id") == task_id
        and generated_action.get("action_id") == intent_id
        and generated_action.get("runner") == "generated_implementation"
        and isinstance(action_argv, list)
        and bool(action_argv)
        and action_argv[0] == implementation.get("command_name")
        and len(action_argv) == 1 + 2 * len(declared_flags)
        and actual_flags == declared_flags
        and bool(checkpoint_ids)
        and generated_test.get("checkpoints") == expected_checkpoints,
        "CLI Test changed its approved action or checkpoint coverage",
    )
    cli_execution = values["cli_test_execution"]
    executed_actions = [
        command
        for command in cli_execution.get("commands", [])
        if command.get("action_id") == intent_id
    ]
    executed_argv = (
        executed_actions[0].get("argv", [])
        if len(executed_actions) == 1
        else []
    )
    check(
        "cli_test_execution_complete",
        cli_execution.get("task_id") == task_id
        and cli_execution.get("passed") is True
        and len(executed_actions) == 1
        and len(executed_argv) >= len(action_argv)
        and executed_argv[-len(action_argv) :] == action_argv
        and [
            item.get("checkpoint_id")
            for item in cli_execution.get("checkpoints", [])
        ]
        == checkpoint_ids
        and all(
            item.get("actual") is True
            and item.get("expected") is True
            for item in cli_execution.get("checkpoints", [])
        ),
        "executed CLI Test did not pass the exact source checkpoints",
    )
    test_equivalence = values["test_equivalence"]
    baseline_checks = test_equivalence.get("baseline", {}).get("checks")
    check(
        "test_equivalence_complete",
        isinstance(baseline_checks, Mapping)
        and bool(baseline_checks)
        and all(baseline_checks.values()),
        "GUI Test and CLI Test baseline states or oracles differ",
    )
    mutation = values["mutation"]
    command_mutation_checks = mutation.get("mutation", {}).get("checks")
    assertion_mutation_checks = (
        mutation.get("oracle_weakening", {}).get("checks")
    )
    check(
        "mutation_complete",
        isinstance(command_mutation_checks, Mapping)
        and bool(command_mutation_checks)
        and all(command_mutation_checks.values())
        and isinstance(assertion_mutation_checks, Mapping)
        and bool(assertion_mutation_checks)
        and all(assertion_mutation_checks.values()),
        "command/output or assertion mutants survived",
    )
    summary = values["summary"]
    check(
        "summary_scope_honest",
        summary.get("passed") is True
        and summary.get("execution_scope") == EXECUTION_SCOPE
        and summary.get("source_gui_test_unchanged") is True
        and summary.get("gui_repeats") == 0
        and summary.get("manual_generated_artifact_edits") == 0
        and summary.get("case_specific_repairs") == 0,
        "summary does not preserve the fixed research controls",
    )
    return {
        "passed": not rejections,
        "checks": checks,
        "rejections": rejections,
    }


def build_artifact_obligation_certificate(
    *, manifest_path: Path, project_root: Path
) -> dict[str, Any]:
    manifest, paths = _manifest_bundle(manifest_path, project_root)
    certificate = {
        "schema_version": 1,
        "certificate_id": manifest["certificate_id"],
        "task_id": manifest["task_id"],
        "intent_id": manifest["intent_id"],
        "claim_scope": {
            "equivalence": "observation_contract_relative",
            "execution_scope": EXECUTION_SCOPE,
            "global_gui_cli_equivalence_claimed": False,
        },
        "artifacts": {
            role: {
                "path": str(path.relative_to(project_root.resolve())),
                "sha256": sha256_file(path),
            }
            for role, path in sorted(paths.items())
        },
        "verification": {},
    }
    report = verify_artifact_obligation_certificate(
        certificate, project_root
    )
    if report["passed"] is not True:
        raise ArtifactCertificateError(
            "artifact Obligation Certificate verification failed: "
            + ", ".join(item["code"] for item in report["rejections"])
        )
    certificate["verification"] = deepcopy(report)
    final = verify_artifact_obligation_certificate(
        certificate, project_root
    )
    if final["passed"] is not True:
        raise ArtifactCertificateError(
            "issued artifact Obligation Certificate did not re-verify"
        )
    return certificate


__all__ = [
    "ARTIFACT_ROLES",
    "EXECUTION_SCOPE",
    "ArtifactCertificateError",
    "build_artifact_obligation_certificate",
    "verify_artifact_obligation_certificate",
]
