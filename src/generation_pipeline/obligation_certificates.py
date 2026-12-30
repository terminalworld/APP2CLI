from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

from generation_pipeline.app_connectors import ConnectorError
from generation_pipeline.contracts import ContractError
from generation_pipeline.gui_observer_contract import (
    bind_intent_observer_channel,
    materialize_checkpoint_observer_channel,
    normalize_gui_observer_channel,
    normalize_gui_observer_value,
)
from generation_pipeline.apps.libreoffice.app_registry import (
    CALC_APP,
    IMPRESS_APP,
    WRITER_APP,
    app_registration,
)
from generation_pipeline.obligations import validate_obligation_analysis
from .same_app_cli_test import (
    connector_reported_no_effect,
    normalize_connector_result,
    normalize_connector_state,
)
from generation_pipeline.same_app_execution import OPERATION_RESULT_VERIFICATION


CERTIFICATE_SCHEMA_VERSION = 1
APP_CERTIFICATE_SCHEMA_VERSION = 2
VERIFIER_VERSION = 1

REQUIRED_RUN_ARTIFACTS = {
    "config",
    "approved_command",
    "command_execution",
    "command_equivalence",
    "bound_cli_test",
    "cli_test_execution",
    "test_equivalence",
    "mutation",
    "summary",
}
CONFIG_ARTIFACTS = {
    "task_spec": ("task_spec", "task_spec_sha256"),
    "semantic_intents": ("semantic_intents", "semantic_intents_sha256"),
    "gui_evidence": ("gui_evidence", "gui_evidence_sha256"),
    "source_gui_test": ("source_gui_test", "source_gui_test_sha256"),
}
OPTIONAL_RUN_ARTIFACTS = {"shared_implementation_faults"}


class CertificateError(ContractError):
    pass


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise CertificateError(f"{label} is not readable JSON: {path}") from error
    if not isinstance(value, dict):
        raise CertificateError(f"{label} must contain a JSON object")
    return value


def _inside_root(path: Path, project_root: Path) -> Path:
    resolved = path.expanduser().resolve()
    root = project_root.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise CertificateError(
            f"evidence path escapes the project root: {resolved}"
        ) from error
    return resolved


def _resolve_path(raw_path: str, project_root: Path) -> Path:
    path = Path(raw_path)
    if not path.is_absolute():
        path = project_root / path
    return _inside_root(path, project_root)


def _relative_path(path: Path, project_root: Path) -> str:
    return str(_inside_root(path, project_root).relative_to(project_root.resolve()))


def _select_one(
    items: Any,
    *,
    key: str,
    expected: str,
    label: str,
) -> dict[str, Any]:
    if not isinstance(items, list):
        raise CertificateError(f"{label} must be an array")
    matches = [
        item
        for item in items
        if isinstance(item, dict) and item.get(key) == expected
    ]
    if len(matches) != 1:
        raise CertificateError(
            f"{label} must contain exactly one {key}={expected!r}"
        )
    return matches[0]


def _connector_transition(
    connector: Mapping[str, Any],
) -> dict[str, Any] | None:
    request = connector.get("request")
    pre_observation = connector.get("pre_observation")
    post_observation = connector.get("post_observation")
    if (
        not isinstance(request, Mapping)
        or not isinstance(pre_observation, Mapping)
        or not isinstance(post_observation, Mapping)
        or not isinstance(pre_observation.get("details"), Mapping)
        or not isinstance(post_observation.get("details"), Mapping)
    ):
        return None
    try:
        pre_state = normalize_connector_state(
            request, pre_observation["details"]
        )
        post_state = normalize_connector_state(
            request, post_observation["details"]
        )
    except (ConnectorError, ContractError, KeyError, TypeError, ValueError):
        return None
    keys = sorted(set(pre_state) | set(post_state))
    return {
        "pre_state": pre_state,
        "post_state": post_state,
        "delta": {
            key: {
                "before": pre_state.get(key),
                "after": post_state.get(key),
                "changed": pre_state.get(key) != post_state.get(key),
            }
            for key in keys
        },
    }


def _execution_excerpt(execution: Mapping[str, Any]) -> dict[str, Any]:
    invocation = execution.get("invocation")
    probe_result = invocation.get("probe_result") if isinstance(invocation, dict) else None
    cleanup = probe_result.get("cleanup") if isinstance(probe_result, dict) else None
    connector = execution.get("connector_result")
    return {
        "backend": deepcopy(execution.get("backend")),
        "provenance": deepcopy(execution.get("provenance")),
        "passed": deepcopy(execution.get("passed")),
        "semantic_state": deepcopy(execution.get("semantic_state")),
        "checkpoints": deepcopy(execution.get("checkpoints")),
        "connector_result": deepcopy(connector),
        "transition": (
            _connector_transition(connector)
            if isinstance(connector, Mapping)
            else None
        ),
        "cleanup": deepcopy(cleanup),
    }


def _channel_value(
    channel: Mapping[str, Any], projection: str
) -> tuple[bool, Any]:
    state = channel.get("state")
    if not isinstance(state, Mapping):
        return False, None
    if projection in state:
        return True, normalize_gui_observer_value(
            {
                "observer": channel.get("observer"),
                "projection": projection,
                "arguments": deepcopy(channel.get("arguments", [])),
            },
            state[projection],
        )
    canonical_channel = normalize_gui_observer_channel(
        {
            "observer": channel.get("observer"),
            "projection": projection,
            "arguments": deepcopy(channel.get("arguments", [])),
        }
    )
    canonical_projection = canonical_channel["projection"]
    if canonical_projection != projection and canonical_projection in state:
        return True, normalize_gui_observer_value(
            canonical_channel, state[canonical_projection]
        )
    arguments = channel.get("arguments")
    argument_names = {
        item.get("name")
        for item in arguments
        if isinstance(item, Mapping) and isinstance(item.get("name"), str)
    } if isinstance(arguments, list) else set()
    candidates = [
        value for key, value in state.items() if key not in argument_names
    ]
    if len(candidates) == 1:
        return True, candidates[0]
    if channel.get("projection") == projection:
        return True, dict(state)
    return False, None


def _gui_transition(
    intent: Mapping[str, Any], gui_intent: Mapping[str, Any]
) -> dict[str, Any] | None:
    checkpoints = intent.get("source_checkpoints")
    pre = gui_intent.get("pre_state")
    post = gui_intent.get("post_state")
    if (
        not isinstance(checkpoints, list)
        or not isinstance(pre, Mapping)
        or not isinstance(post, Mapping)
        or not isinstance(pre.get("channels"), list)
        or not isinstance(post.get("channels"), list)
    ):
        return None
    pre_channels = {
        item.get("checkpoint_id"): item
        for item in pre["channels"]
        if isinstance(item, Mapping)
    }
    post_channels = {
        item.get("checkpoint_id"): item
        for item in post["channels"]
        if isinstance(item, Mapping)
    }
    pre_vector: dict[str, Any] = {}
    post_vector: dict[str, Any] = {}
    absent_pre_state: list[str] = []
    for checkpoint in checkpoints:
        if not isinstance(checkpoint, Mapping):
            return None
        checkpoint_id = checkpoint.get("checkpoint_id")
        oracle = checkpoint.get("oracle")
        if (
            not isinstance(checkpoint_id, str)
            or not isinstance(oracle, Mapping)
            or not isinstance(oracle.get("projection"), str)
            or not isinstance(pre_channels.get(checkpoint_id), Mapping)
            or not isinstance(post_channels.get(checkpoint_id), Mapping)
        ):
            return None
        pre_present, pre_value = _channel_value(
            pre_channels[checkpoint_id], oracle["projection"]
        )
        post_present, post_value = _channel_value(
            post_channels[checkpoint_id], oracle["projection"]
        )
        if not pre_present or not post_present:
            return None
        pre_vector[checkpoint_id] = pre_value
        post_vector[checkpoint_id] = post_value
        pre_channel_state = pre_channels[checkpoint_id].get("state")
        if (
            isinstance(pre_channel_state, Mapping)
            and pre_channel_state.get("exists") is False
        ):
            absent_pre_state.append(checkpoint_id)
    result = {
        "pre_state": pre_vector,
        "post_state": post_vector,
        "delta": {
            checkpoint_id: {
                "before": pre_vector[checkpoint_id],
                "after": post_vector[checkpoint_id],
                "changed": (
                    pre_vector[checkpoint_id] != post_vector[checkpoint_id]
                ),
            }
            for checkpoint_id in pre_vector
        },
    }
    if absent_pre_state:
        result["absent_pre_state_checkpoint_ids"] = absent_pre_state
    return result


def _cli_transition(
    intent: Mapping[str, Any], connector: Mapping[str, Any]
) -> dict[str, Any] | None:
    normalized = _connector_transition(connector)
    checkpoints = intent.get("source_checkpoints")
    if not isinstance(normalized, Mapping) or not isinstance(checkpoints, list):
        return None
    pre_vector: dict[str, Any] = {}
    post_vector: dict[str, Any] = {}
    for checkpoint in checkpoints:
        if not isinstance(checkpoint, Mapping):
            return None
        checkpoint_id = checkpoint.get("checkpoint_id")
        oracle = checkpoint.get("oracle")
        projection = oracle.get("projection") if isinstance(oracle, Mapping) else None
        checkpoint_states_before = normalized["pre_state"].get(
            "__checkpoint_states__"
        )
        checkpoint_states_after = normalized["post_state"].get(
            "__checkpoint_states__"
        )
        if isinstance(checkpoint_states_before, Mapping) and isinstance(
            checkpoint_states_after, Mapping
        ):
            before = checkpoint_states_before.get(checkpoint_id, {})
            after = checkpoint_states_after.get(checkpoint_id, {})
            if (
                not isinstance(before, Mapping)
                or not isinstance(after, Mapping)
                or projection not in before
                or projection not in after
            ):
                return None
            pre_vector[checkpoint_id] = before[projection]
            post_vector[checkpoint_id] = after[projection]
            continue
        if (
            not isinstance(checkpoint_id, str)
            or not isinstance(projection, str)
            or projection not in normalized["pre_state"]
            or projection not in normalized["post_state"]
        ):
            return None
        pre_vector[checkpoint_id] = normalized["pre_state"][projection]
        post_vector[checkpoint_id] = normalized["post_state"][projection]
    return {
        "pre_state": pre_vector,
        "post_state": post_vector,
        "delta": {
            checkpoint_id: {
                "before": pre_vector[checkpoint_id],
                "after": post_vector[checkpoint_id],
                "changed": (
                    pre_vector[checkpoint_id] != post_vector[checkpoint_id]
                ),
            }
            for checkpoint_id in pre_vector
        },
    }


def compare_observed_transitions(
    *,
    intent: Mapping[str, Any],
    gui_intent: Mapping[str, Any],
    connector_result: Mapping[str, Any],
) -> dict[str, Any]:
    gui = _gui_transition(intent, gui_intent)
    cli = _cli_transition(intent, connector_result)
    absent_pre_state = set(
        gui.get("absent_pre_state_checkpoint_ids", [])
        if isinstance(gui, Mapping)
        else []
    )
    request = connector_result.get("request")
    request_arguments = request.get("arguments") if isinstance(request, Mapping) else None
    explicit_history_roundtrip = bool(
        isinstance(request, Mapping)
        and request.get("capability") == "writer.history.redo"
        and isinstance(request.get("history_replay"), list)
        and request.get("history_replay")
        and isinstance(request_arguments, Mapping)
        and isinstance(request_arguments.get("prepare_undo_count"), int)
        and request_arguments.get("prepare_undo_count") > 0
    )
    comparable_pre_state = (
        {
            checkpoint_id: value
            for checkpoint_id, value in gui["pre_state"].items()
            if checkpoint_id not in absent_pre_state
        }
        if isinstance(gui, Mapping)
        else None
    )
    comparable_cli_pre_state = (
        {
            checkpoint_id: value
            for checkpoint_id, value in cli["pre_state"].items()
            if checkpoint_id not in absent_pre_state
        }
        if isinstance(cli, Mapping)
        else None
    )
    semantic_delta_equal = False
    if isinstance(gui, Mapping) and isinstance(cli, Mapping):
        semantic_delta_equal = all(
            (
                gui["delta"][checkpoint_id]["after"]
                == cli["delta"][checkpoint_id]["after"]
                and (
                    cli["delta"][checkpoint_id]["changed"] is False
                    if explicit_history_roundtrip
                    else (
                        gui["delta"][checkpoint_id]["changed"] is True
                        and cli["delta"][checkpoint_id]["changed"] is True
                    )
                )
            )
            if checkpoint_id in absent_pre_state
            else gui["delta"][checkpoint_id] == cli["delta"][checkpoint_id]
            for checkpoint_id in gui["delta"]
        ) and set(gui["delta"]) == set(cli["delta"])
    checks = {
        "gui_transition_complete": gui is not None,
        "cli_transition_complete": cli is not None,
        "pre_state_equal": (
            gui is not None
            and cli is not None
            and comparable_pre_state == comparable_cli_pre_state
        ),
        "post_state_equal": (
            gui is not None
            and cli is not None
            and gui["post_state"] == cli["post_state"]
        ),
        "semantic_delta_equal": (
            gui is not None and cli is not None and semantic_delta_equal
        ),
    }
    return {
        "schema_version": 1,
        "gui": gui,
        "cli": cli,
        "checks": checks,
        "passed": all(checks.values()),
    }


def _gui_operation_result(
    intent: Mapping[str, Any], gui_intent: Mapping[str, Any]
) -> dict[str, Any] | None:
    checkpoints = intent.get("source_checkpoints")
    post = gui_intent.get("post_state")
    if (
        not isinstance(checkpoints, list)
        or not isinstance(post, Mapping)
        or not isinstance(post.get("channels"), list)
    ):
        return None
    channels = {
        item.get("checkpoint_id"): item
        for item in post["channels"]
        if isinstance(item, Mapping)
    }
    result: dict[str, Any] = {}
    for checkpoint in checkpoints:
        if not isinstance(checkpoint, Mapping):
            return None
        checkpoint_id = checkpoint.get("checkpoint_id")
        oracle = checkpoint.get("oracle")
        if (
            not isinstance(checkpoint_id, str)
            or not isinstance(oracle, Mapping)
            or not isinstance(oracle.get("projection"), str)
            or not isinstance(channels.get(checkpoint_id), Mapping)
        ):
            return None
        present, value = _channel_value(
            channels[checkpoint_id], oracle["projection"]
        )
        if not present:
            return None
        result[checkpoint_id] = value
    return result


def _cli_operation_result(
    intent: Mapping[str, Any], connector: Mapping[str, Any]
) -> dict[str, Any] | None:
    request = connector.get("request")
    command_result = connector.get("command_result")
    details = (
        command_result.get("details")
        if isinstance(command_result, Mapping)
        else None
    )
    checkpoints = intent.get("source_checkpoints")
    if (
        not isinstance(request, Mapping)
        or not isinstance(details, Mapping)
        or not isinstance(checkpoints, list)
    ):
        return None
    try:
        normalized = normalize_connector_result(request, details)
    except (ConnectorError, ContractError, KeyError, TypeError, ValueError):
        return None
    result: dict[str, Any] = {}
    for checkpoint in checkpoints:
        if not isinstance(checkpoint, Mapping):
            return None
        checkpoint_id = checkpoint.get("checkpoint_id")
        oracle = checkpoint.get("oracle")
        projection = (
            oracle.get("projection") if isinstance(oracle, Mapping) else None
        )
        if (
            not isinstance(checkpoint_id, str)
            or not isinstance(projection, str)
            or projection not in normalized
        ):
            return None
        result[checkpoint_id] = normalized[projection]
    return result


def compare_observed_contract(
    *,
    intent: Mapping[str, Any],
    gui_intent: Mapping[str, Any],
    connector_result: Mapping[str, Any],
) -> dict[str, Any]:
    request = connector_result.get("request")
    mode = (
        request.get("verification_mode")
        if isinstance(request, Mapping)
        else None
    )
    if mode != OPERATION_RESULT_VERIFICATION:
        return compare_observed_transitions(
            intent=intent,
            gui_intent=gui_intent,
            connector_result=connector_result,
        )
    gui = _gui_operation_result(intent, gui_intent)
    cli = _cli_operation_result(intent, connector_result)
    command_result = connector_result.get("command_result")
    checks = {
        "gui_result_complete": gui is not None,
        "cli_result_complete": cli is not None,
        "operation_result_equal": (
            gui is not None and cli is not None and gui == cli
        ),
        "observer_free_execution": (
            isinstance(request, Mapping)
            and request.get("observer") is None
            and request.get("observer_arguments") in ({}, None)
            and connector_result.get("pre_observation") is None
            and connector_result.get("post_observation") is None
            and isinstance(command_result, Mapping)
            and command_result.get("passed") is True
        ),
    }
    return {
        "schema_version": 1,
        "verification_mode": OPERATION_RESULT_VERIFICATION,
        "gui": gui,
        "cli": cli,
        "checks": checks,
        "passed": all(checks.values()),
    }


def _normalized_obligations(intent: Mapping[str, Any]) -> list[dict[str, Any]]:
    checkpoints = intent.get("source_checkpoints")
    obligations = intent.get("source_obligations")
    if not isinstance(checkpoints, list) or not isinstance(obligations, list):
        raise CertificateError(
            "Semantic Intent must contain source_checkpoints and source_obligations"
        )
    checkpoint_by_id = {
        item.get("checkpoint_id"): item
        for item in checkpoints
        if isinstance(item, dict)
    }
    result = []
    for obligation in obligations:
        if not isinstance(obligation, dict):
            raise CertificateError("source_obligations must contain objects")
        checkpoint_id = obligation.get("checkpoint_id")
        checkpoint = checkpoint_by_id.get(checkpoint_id)
        if not isinstance(checkpoint, dict):
            raise CertificateError(
                f"Semantic obligation references missing checkpoint: {checkpoint_id}"
            )
        result.append(
            {
                "obligation_id": obligation.get("obligation_id"),
                "checkpoint_id": checkpoint_id,
                "kind": obligation.get("kind"),
                "temporal_role": obligation.get(
                    "temporal_role", "after_action"
                ),
                "action_ids": deepcopy(obligation.get("action_ids")),
                "predicate": {
                    "oracle": deepcopy(checkpoint.get("oracle")),
                    "source_assertion": deepcopy(checkpoint.get("source_assertion")),
                    "source_evidence": deepcopy(checkpoint.get("source_evidence")),
                },
            }
        )
    return result


def build_temporal_obligation_ledger(
    *,
    task_spec: dict[str, Any],
    obligation_analysis: dict[str, Any],
    temporal_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    validate_obligation_analysis(
        obligation_analysis,
        task_spec,
        temporal_evidence=temporal_evidence,
    )
    checkpoints = {
        item["checkpoint_id"]: item for item in task_spec["checkpoints"]
    }
    records = []
    for obligation in obligation_analysis["obligations"]:
        temporal_role = obligation.get("temporal_role", "after_action")
        kind = obligation["kind"]
        records.append(
            {
                "obligation_id": obligation["obligation_id"],
                "checkpoint_id": obligation["checkpoint_id"],
                "kind": kind,
                "temporal_role": temporal_role,
                "action_ids": deepcopy(obligation["action_ids"]),
                "command_generation_target": (
                    kind == "semantic_obligation"
                    and temporal_role == "after_action"
                ),
                "checkpoint": deepcopy(
                    checkpoints[obligation["checkpoint_id"]]
                ),
            }
        )
    return {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "obligations": records,
        "metrics": {
            "obligations": len(records),
            "semantic_before_action": sum(
                item["kind"] == "semantic_obligation"
                and item["temporal_role"] == "before_action"
                for item in records
            ),
            "semantic_after_action": sum(
                item["kind"] == "semantic_obligation"
                and item["temporal_role"] == "after_action"
                for item in records
            ),
            "gui_specific": sum(
                item["kind"] == "gui_specific_obligation"
                for item in records
            ),
            "command_generation_targets": sum(
                item["command_generation_target"] for item in records
            ),
        },
    }


def _diagnostic_mutation_excerpt(mutation: Mapping[str, Any]) -> dict[str, Any]:
    command_mutants = mutation.get("command_mutants")
    assertion_mutants = mutation.get("assertion_mutants")
    if not isinstance(command_mutants, list) or not isinstance(assertion_mutants, list):
        raise CertificateError(
            "mutation evidence must contain command_mutants and assertion_mutants"
        )
    excerpt = {
        "fault_domain": "generated_command_and_test_contract_only",
        "supports_shared_implementation_fault_claim": False,
        "passed": mutation.get("passed"),
        "metrics": deepcopy(mutation.get("metrics")),
        "command_mutants": [
            {
                "mutant_id": item.get("mutant_id"),
                "class": item.get("class"),
                "killed": item.get("killed"),
                "failed_checkpoint_ids": deepcopy(
                    item.get("failed_checkpoint_ids")
                ),
            }
            for item in command_mutants
            if isinstance(item, dict)
        ],
        "assertion_mutants": [
            {
                "mutant_id": item.get("mutant_id"),
                "class": item.get("class"),
                "rejected": item.get("rejected"),
                "removed_checkpoint": item.get("removed_checkpoint"),
            }
            for item in assertion_mutants
            if isinstance(item, dict)
        ],
    }
    if "command_mutation_status" in mutation:
        excerpt["command_mutation_status"] = mutation[
            "command_mutation_status"
        ]
    return excerpt


def _load_manifest_bundle(
    manifest_path: Path, project_root: Path
) -> tuple[dict[str, Any], dict[str, Path], dict[str, dict[str, Any]]]:
    manifest = _read_json(manifest_path, "certificate manifest")
    base_manifest_keys = {
        "schema_version",
        "certificate_id",
        "intent_id",
        "run_artifacts",
    }
    schema_version = manifest.get("schema_version")
    required_manifest_keys = (
        base_manifest_keys
        if schema_version == CERTIFICATE_SCHEMA_VERSION
        else base_manifest_keys | {"app"}
    )
    if set(manifest) != required_manifest_keys:
        raise CertificateError("certificate manifest keys mismatch")
    if schema_version == CERTIFICATE_SCHEMA_VERSION:
        manifest_app = WRITER_APP
    elif schema_version == APP_CERTIFICATE_SCHEMA_VERSION:
        manifest_app = manifest.get("app")
        if manifest_app not in {CALC_APP, IMPRESS_APP}:
            raise CertificateError(
                "certificate manifest V2 requires a Calc or Impress app identity"
            )
        app_registration(str(manifest_app))
    else:
        raise CertificateError("certificate manifest schema_version is unsupported")
    if not isinstance(manifest.get("certificate_id"), str) or not manifest[
        "certificate_id"
    ]:
        raise CertificateError("certificate_id must be a non-empty string")
    if not isinstance(manifest.get("intent_id"), str) or not manifest["intent_id"]:
        raise CertificateError("intent_id must be a non-empty string")

    run_artifacts = manifest.get("run_artifacts")
    if not isinstance(run_artifacts, dict):
        raise CertificateError("run_artifacts must be an object")
    roles = set(run_artifacts)
    if not REQUIRED_RUN_ARTIFACTS.issubset(roles):
        missing = sorted(REQUIRED_RUN_ARTIFACTS - roles)
        raise CertificateError(f"run_artifacts missing required roles: {missing}")
    if not roles.issubset(REQUIRED_RUN_ARTIFACTS | OPTIONAL_RUN_ARTIFACTS):
        extra = sorted(roles - REQUIRED_RUN_ARTIFACTS - OPTIONAL_RUN_ARTIFACTS)
        raise CertificateError(f"run_artifacts contains unknown roles: {extra}")

    paths = {
        role: _resolve_path(raw_path, project_root)
        for role, raw_path in run_artifacts.items()
        if isinstance(raw_path, str)
    }
    if set(paths) != roles:
        raise CertificateError("all run_artifact paths must be strings")
    config = _read_json(paths["config"], "config")
    for role, (path_key, _) in CONFIG_ARTIFACTS.items():
        raw_path = config.get(path_key)
        if not isinstance(raw_path, str):
            raise CertificateError(f"config.{path_key} must be a path string")
        paths[role] = _resolve_path(raw_path, project_root)

    json_values: dict[str, dict[str, Any]] = {}
    for role, path in paths.items():
        if role != "source_gui_test":
            json_values[role] = _read_json(path, role)
    return manifest, paths, json_values


def build_obligation_certificate(
    *,
    manifest_path: Path,
    project_root: Path,
    generated_at: str | None = None,
) -> dict[str, Any]:
    manifest, paths, values = _load_manifest_bundle(manifest_path, project_root)
    config = values["config"]
    task_spec = values["task_spec"]
    task_app = task_spec.get("app", WRITER_APP)
    manifest_app = manifest.get("app", WRITER_APP)
    if task_app != manifest_app:
        raise CertificateError(
            "certificate manifest app differs from the bound Task Spec"
        )
    semantic_intents = values["semantic_intents"]
    gui_evidence = values["gui_evidence"]
    intent_id = manifest["intent_id"]
    intent = _select_one(
        semantic_intents.get("intents"),
        key="intent_id",
        expected=intent_id,
        label="semantic_intents.intents",
    )
    gui_intent = _select_one(
        gui_evidence.get("intents"),
        key="intent_id",
        expected=intent_id,
        label="gui_evidence.intents",
    )
    obligations = _normalized_obligations(intent)

    input_artifacts = {
        role: {
            "path": _relative_path(path, project_root),
            "sha256": sha256_file(path),
        }
        for role, path in sorted(paths.items())
    }
    source_symbols = sorted(
        {
            item["predicate"]["source_evidence"].get("symbol")
            for item in obligations
            if isinstance(item["predicate"].get("source_evidence"), dict)
            and isinstance(item["predicate"]["source_evidence"].get("symbol"), str)
        }
    )
    approved_command = values["approved_command"]
    command_execution = values["command_execution"]
    cli_test_execution = values["cli_test_execution"]
    mutation = values["mutation"]
    command_excerpt = _execution_excerpt(command_execution)
    cli_test_excerpt = _execution_excerpt(cli_test_execution)
    command_contract = compare_observed_contract(
        intent=intent,
        gui_intent=gui_intent,
        connector_result=command_execution.get("connector_result", {}),
    )
    cli_test_contract = compare_observed_contract(
        intent=intent,
        gui_intent=gui_intent,
        connector_result=cli_test_execution.get("connector_result", {}),
    )
    command_contract_key = (
        "result_equivalence"
        if command_contract.get("verification_mode")
        == OPERATION_RESULT_VERIFICATION
        else "transition_equivalence"
    )
    cli_test_contract_key = (
        "result_equivalence"
        if cli_test_contract.get("verification_mode")
        == OPERATION_RESULT_VERIFICATION
        else "transition_equivalence"
    )

    shared_faults = (
        deepcopy(values["shared_implementation_faults"])
        if "shared_implementation_faults" in values
        else {"status": "not_evaluated", "mutants": []}
    )
    certificate_level = (
        "fault_certified"
        if shared_faults.get("status") == "complete"
        else "oracle_certified"
    )
    now = generated_at or datetime.now(timezone.utc).isoformat()
    certificate: dict[str, Any] = {
        "schema_version": (
            CERTIFICATE_SCHEMA_VERSION
            if task_app == WRITER_APP
            else APP_CERTIFICATE_SCHEMA_VERSION
        ),
        "certificate_id": manifest["certificate_id"],
        "generated_at": now,
        "task_id": task_spec.get("task_id"),
        "intent_id": intent_id,
        "claim_scope": {
            "equivalence": (
                "core_semantics_without_session_dialog_persistence"
                if config.get("acceptance_scope")
                == "core_semantics_without_session_dialog_persistence"
                else "observation_contract_relative"
            ),
            "certificate_level": certificate_level,
            "global_gui_cli_equivalence_claimed": False,
        },
        "ledger": {
            "kind": "semantic",
            "observer_status": "registered",
            "evidence_status": "complete",
            "terminal_status": certificate_level,
        },
        "input_artifacts": input_artifacts,
        "source_provenance": {
            "gui_test_path": input_artifacts["source_gui_test"]["path"],
            "gui_test_sha256": input_artifacts["source_gui_test"]["sha256"],
            "source_test_unchanged": gui_evidence.get("source_test_unchanged"),
            "symbols": source_symbols,
            "task_spec_sha256": input_artifacts["task_spec"]["sha256"],
            "semantic_intents_sha256": input_artifacts["semantic_intents"][
                "sha256"
            ],
        },
        "obligations": obligations,
        "observation_contracts": [
            {
                "obligation_id": item["obligation_id"],
                "checkpoint_id": item["checkpoint_id"],
                **deepcopy(item["predicate"]),
            }
            for item in obligations
        ],
        "gui_evidence": {
            "source_test_unchanged": gui_evidence.get("source_test_unchanged"),
            "intent": deepcopy(gui_intent),
        },
        "command_evidence": {
            "request": deepcopy(approved_command),
            "execution": command_excerpt,
            "equivalence": deepcopy(values["command_equivalence"]),
            command_contract_key: command_contract,
        },
        "cli_test_evidence": {
            "spec": deepcopy(values["bound_cli_test"]),
            "execution": cli_test_excerpt,
            "equivalence": deepcopy(values["test_equivalence"]),
            cli_test_contract_key: cli_test_contract,
        },
        "diagnostic_mutations": _diagnostic_mutation_excerpt(mutation),
        "shared_implementation_faults": shared_faults,
        "verification": {},
    }
    if task_app != WRITER_APP:
        certificate["app"] = task_app
    report = _verify_payload(certificate, project_root)
    if not report["passed"]:
        details = "; ".join(item["code"] for item in report["rejections"])
        raise CertificateError(
            f"cannot issue certificate because verification failed: {details}"
        )
    certificate["verification"] = report
    final_report = verify_obligation_certificate(certificate, project_root)
    if not final_report["passed"]:
        raise CertificateError("issued certificate did not pass final verification")
    return certificate


class _Checks:
    def __init__(self) -> None:
        self.values: dict[str, bool] = {}
        self.rejections: list[dict[str, str]] = []

    def check(self, code: str, condition: Any, detail: str) -> None:
        passed = condition is True
        self.values[code] = passed
        if not passed:
            self.rejections.append({"code": code, "detail": detail})

    def report(self, certificate: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "verifier_version": VERIFIER_VERSION,
            "certificate_id": certificate.get("certificate_id"),
            "passed": not self.rejections,
            "checks": self.values,
            "rejections": self.rejections,
        }


def _artifact_values_from_certificate(
    certificate: Mapping[str, Any],
    project_root: Path,
    checks: _Checks,
) -> dict[str, dict[str, Any]]:
    inputs = certificate.get("input_artifacts")
    checks.check(
        "input_artifacts_present",
        isinstance(inputs, dict),
        "input_artifacts must be an object",
    )
    if not isinstance(inputs, dict):
        return {}
    expected_roles = REQUIRED_RUN_ARTIFACTS | set(CONFIG_ARTIFACTS)
    actual_roles = set(inputs)
    optional_roles = OPTIONAL_RUN_ARTIFACTS
    checks.check(
        "input_artifact_roles_exact",
        expected_roles.issubset(actual_roles)
        and actual_roles.issubset(expected_roles | optional_roles),
        "required evidence roles are missing or unknown roles were added",
    )
    values: dict[str, dict[str, Any]] = {}
    for role, record in inputs.items():
        if not isinstance(record, dict) or set(record) != {"path", "sha256"}:
            checks.check(
                f"artifact_{role}_record_shape",
                False,
                f"{role} must contain only path and sha256",
            )
            continue
        try:
            path = _resolve_path(record.get("path"), project_root)
            actual_hash = sha256_file(path)
        except (CertificateError, OSError, TypeError) as error:
            checks.check(
                f"artifact_{role}_readable",
                False,
                f"{role} is not readable inside project root: {error}",
            )
            continue
        checks.check(
            f"artifact_{role}_hash",
            actual_hash == record.get("sha256"),
            f"{role} hash differs from the certificate",
        )
        if role != "source_gui_test":
            try:
                values[role] = _read_json(path, role)
            except CertificateError as error:
                checks.check(
                    f"artifact_{role}_json",
                    False,
                    str(error),
                )
    return values


def _verify_payload(
    certificate: Mapping[str, Any], project_root: Path
) -> dict[str, Any]:
    checks = _Checks()
    base_top_keys = {
        "schema_version",
        "certificate_id",
        "generated_at",
        "task_id",
        "intent_id",
        "claim_scope",
        "ledger",
        "input_artifacts",
        "source_provenance",
        "obligations",
        "observation_contracts",
        "gui_evidence",
        "command_evidence",
        "cli_test_evidence",
        "diagnostic_mutations",
        "shared_implementation_faults",
        "verification",
    }
    schema_version = certificate.get("schema_version")
    certificate_app = certificate.get("app", WRITER_APP)
    app_schema_valid = (
        schema_version == CERTIFICATE_SCHEMA_VERSION
        and certificate_app == WRITER_APP
        and "app" not in certificate
    ) or (
        schema_version == APP_CERTIFICATE_SCHEMA_VERSION
        and certificate_app in {CALC_APP, IMPRESS_APP}
    )
    required_top_keys = (
        base_top_keys
        if schema_version == CERTIFICATE_SCHEMA_VERSION
        else base_top_keys | {"app"}
    )
    checks.check(
        "certificate_keys_exact",
        set(certificate) == required_top_keys,
        "certificate top-level keys do not match its schema",
    )
    checks.check(
        "schema_version",
        app_schema_valid,
        "schema_version and app identity are inconsistent",
    )
    checks.check(
        "certificate_identity_present",
        isinstance(certificate.get("certificate_id"), str)
        and bool(certificate.get("certificate_id"))
        and isinstance(certificate.get("generated_at"), str)
        and bool(certificate.get("generated_at")),
        "certificate_id and generated_at must be non-empty strings",
    )
    claim_scope = certificate.get("claim_scope")
    ledger = certificate.get("ledger")
    checks.check(
        "claim_scope_shape",
        isinstance(claim_scope, dict)
        and set(claim_scope)
        == {
            "equivalence",
            "certificate_level",
            "global_gui_cli_equivalence_claimed",
        },
        "claim_scope keys mismatch",
    )
    checks.check(
        "claim_is_contract_relative",
        isinstance(claim_scope, dict)
        and claim_scope.get("equivalence")
        in {
            "observation_contract_relative",
            "core_semantics_without_session_dialog_persistence",
        }
        and claim_scope.get("global_gui_cli_equivalence_claimed") is False,
        "certificate must not claim global GUI/CLI equivalence",
    )
    level = claim_scope.get("certificate_level") if isinstance(claim_scope, dict) else None
    checks.check(
        "ledger_shape",
        isinstance(ledger, dict)
        and set(ledger)
        == {
            "kind",
            "observer_status",
            "evidence_status",
            "terminal_status",
        },
        "ledger keys mismatch",
    )
    checks.check(
        "semantic_complete_ledger",
        isinstance(ledger, dict)
        and ledger.get("kind") == "semantic"
        and ledger.get("observer_status") == "registered"
        and ledger.get("evidence_status") == "complete"
        and ledger.get("terminal_status") == level,
        "certificate ledger does not describe complete semantic evidence",
    )

    values = _artifact_values_from_certificate(certificate, project_root, checks)
    needed = REQUIRED_RUN_ARTIFACTS | set(CONFIG_ARTIFACTS)
    if not needed.issubset(values.keys() | {"source_gui_test"}):
        return checks.report(certificate)
    config = values["config"]
    summary_value = values["summary"]
    core_semantic_scope = (
        isinstance(claim_scope, dict)
        and claim_scope.get("equivalence")
        == "core_semantics_without_session_dialog_persistence"
    )
    expected_acceptance_scope = (
        "core_semantics_without_session_dialog_persistence"
        if core_semantic_scope
        else "strict_persisted_equivalence"
    )
    legacy_strict_scope = (
        not core_semantic_scope
        and "acceptance_scope" not in config
        and "acceptance_scope" not in summary_value
    )
    checks.check(
        "acceptance_scope_exact",
        legacy_strict_scope
        or (
            config.get("acceptance_scope") == expected_acceptance_scope
            and summary_value.get("acceptance_scope")
            == expected_acceptance_scope
            and summary_value.get("strict_persisted_equivalent")
            is (not core_semantic_scope)
            and summary_value.get("core_semantic_equivalent") is True
        ),
        "certificate claim scope differs from independently bound run evidence",
    )
    task_spec = values["task_spec"]
    semantic_intents = values["semantic_intents"]
    gui_source = values["gui_evidence"]
    command_execution_source = values["command_execution"]
    cli_execution_source = values["cli_test_execution"]

    bound_app_values = [task_spec.get("app", WRITER_APP)]
    if certificate_app != WRITER_APP:
        command_request = values["approved_command"]
        bound_cli_test = values["bound_cli_test"]
        command_connector = command_execution_source.get("connector_result")
        cli_connector = cli_execution_source.get("connector_result")
        command_connector_request = (
            command_connector.get("request")
            if isinstance(command_connector, Mapping)
            else None
        )
        cli_connector_request = (
            cli_connector.get("request")
            if isinstance(cli_connector, Mapping)
            else None
        )
        bound_app_values.extend(
            [
                command_request.get("app"),
                bound_cli_test.get("app"),
                (
                    command_connector_request.get("app")
                    if isinstance(command_connector_request, Mapping)
                    else None
                ),
                (
                    cli_connector_request.get("app")
                    if isinstance(cli_connector_request, Mapping)
                    else None
                ),
            ]
        )
    checks.check(
        "app_identity_exact",
        all(value == certificate_app for value in bound_app_values),
        "app identity drifted across the evidence chain",
    )

    inputs = certificate["input_artifacts"]
    for role, (configured_path_key, configured_hash_key) in CONFIG_ARTIFACTS.items():
        try:
            configured_path = _resolve_path(
                config.get(configured_path_key), project_root
            )
            bound_path = _resolve_path(inputs[role]["path"], project_root)
            same_path = configured_path == bound_path
        except (CertificateError, TypeError):
            same_path = False
        checks.check(
            f"config_{role}_path",
            same_path,
            f"config path for {role} does not match the bound artifact",
        )
        checks.check(
            f"config_{role}_hash",
            config.get(configured_hash_key) == inputs[role]["sha256"],
            f"config hash for {role} does not match the bound artifact",
        )

    task_id = certificate.get("task_id")
    intent_id = certificate.get("intent_id")
    task_sources = [
        task_spec.get("task_id"),
        semantic_intents.get("task_id"),
        gui_source.get("task_id"),
        command_execution_source.get("task_id"),
        values["command_equivalence"].get("task_id"),
        values["bound_cli_test"].get("task_id"),
        cli_execution_source.get("task_id"),
        values["test_equivalence"].get("task_id"),
        values["summary"].get("case_id"),
    ]
    checks.check(
        "task_identity_exact",
        bool(task_id) and all(value == task_id for value in task_sources),
        "task_id drifted across the evidence chain",
    )
    try:
        intent = _select_one(
            semantic_intents.get("intents"),
            key="intent_id",
            expected=intent_id,
            label="semantic_intents.intents",
        )
        gui_intent = _select_one(
            gui_source.get("intents"),
            key="intent_id",
            expected=intent_id,
            label="gui_evidence.intents",
        )
    except CertificateError as error:
        checks.check("intent_identity_exact", False, str(error))
        return checks.report(certificate)
    intent_sources = [
        values["approved_command"].get("intent_id"),
        values["command_equivalence"].get("intent_id"),
        values["test_equivalence"].get("intent_id"),
        values["summary"].get("intent_id"),
    ]
    checks.check(
        "intent_identity_exact",
        bool(intent_id) and all(value == intent_id for value in intent_sources),
        "intent_id drifted across the evidence chain",
    )

    expected_obligations = _normalized_obligations(intent)
    task_checkpoint_by_id = {
        item.get("checkpoint_id"): item
        for item in task_spec.get("checkpoints", [])
        if isinstance(item, dict)
    }
    source_checkpoints = intent.get("source_checkpoints")
    source_checkpoint_ids = [
        item.get("checkpoint_id")
        for item in source_checkpoints
        if isinstance(item, dict)
    ] if isinstance(source_checkpoints, list) else []
    checks.check(
        "intent_predicates_match_task_spec",
        source_checkpoint_ids == intent.get("checkpoint_ids")
        and all(
            task_checkpoint_by_id.get(item.get("checkpoint_id")) == item
            for item in source_checkpoints or []
            if isinstance(item, dict)
        )
        and len(source_checkpoint_ids) == len(set(source_checkpoint_ids))
        and all(item.get("kind") == "semantic_obligation" for item in expected_obligations)
        and len(
            {item.get("obligation_id") for item in expected_obligations}
        )
        == len(expected_obligations),
        "Semantic Intent predicates differ from the source Task Spec",
    )
    checks.check(
        "obligations_exact",
        certificate.get("obligations") == expected_obligations,
        "obligation deletion, addition, or predicate drift detected",
    )
    expected_contracts = [
        {
            "obligation_id": item["obligation_id"],
            "checkpoint_id": item["checkpoint_id"],
            **deepcopy(item["predicate"]),
        }
        for item in expected_obligations
    ]
    checks.check(
        "observation_contracts_exact",
        certificate.get("observation_contracts") == expected_contracts,
        "observation contract changed from the source predicate",
    )

    source_provenance = certificate.get("source_provenance")
    expected_source = {
        "gui_test_path": inputs["source_gui_test"]["path"],
        "gui_test_sha256": inputs["source_gui_test"]["sha256"],
        "source_test_unchanged": gui_source.get("source_test_unchanged"),
        "symbols": sorted(
            {
                item["predicate"]["source_evidence"].get("symbol")
                for item in expected_obligations
                if isinstance(item["predicate"].get("source_evidence"), dict)
                and isinstance(
                    item["predicate"]["source_evidence"].get("symbol"), str
                )
            }
        ),
        "task_spec_sha256": inputs["task_spec"]["sha256"],
        "semantic_intents_sha256": inputs["semantic_intents"]["sha256"],
    }
    checks.check(
        "source_provenance_exact",
        source_provenance == expected_source
        and gui_source.get("source_test_unchanged") is True,
        "source test provenance is incomplete or changed",
    )
    try:
        gui_source_path = _resolve_path(gui_source.get("source_path"), project_root)
        bound_source_path = _resolve_path(
            inputs["source_gui_test"]["path"], project_root
        )
        gui_source_binding = (
            gui_source_path == bound_source_path
            and gui_source.get("source_sha256")
            == inputs["source_gui_test"]["sha256"]
        )
    except (CertificateError, TypeError):
        gui_source_binding = False
    checks.check(
        "gui_source_binding_exact",
        gui_source_binding,
        "GUI evidence does not bind to the certified source test",
    )

    expected_checkpoint_ids = [
        item["checkpoint_id"] for item in expected_obligations
    ]
    expected_obligation_ids = [
        item["obligation_id"] for item in expected_obligations
    ]
    gui_evidence = certificate.get("gui_evidence")
    checks.check(
        "gui_evidence_exact",
        gui_evidence
        == {
            "source_test_unchanged": gui_source.get("source_test_unchanged"),
            "intent": gui_intent,
        },
        "GUI intent evidence was altered",
    )
    pre_state = gui_intent.get("pre_state")
    post_state = gui_intent.get("post_state")
    pre_channels = pre_state.get("channels") if isinstance(pre_state, dict) else None
    post_channels = (
        post_state.get("channels") if isinstance(post_state, dict) else None
    )
    checks.check(
        "gui_boundary_evidence_complete",
        gui_intent.get("status") == "evidence_complete"
        and (
            gui_intent.get("evidence_gaps") == []
            or (
                "evidence_gaps" not in gui_intent
                and gui_intent.get("failure_reason", "") == ""
            )
        )
        and isinstance(pre_channels, list)
        and isinstance(post_channels, list)
        and [item.get("checkpoint_id") for item in pre_channels]
        == expected_checkpoint_ids
        and [item.get("checkpoint_id") for item in post_channels]
        == expected_checkpoint_ids
        and all(item.get("status") == "observed" for item in pre_channels)
        and all(item.get("status") == "observed" for item in post_channels),
        "GUI pre/post evidence is missing or does not cover every checkpoint",
    )
    anchors = gui_intent.get("anchor_diagnostics")
    delta = gui_intent.get("delta")
    legacy_events = [
        item
        for item in gui_source.get("events", [])
        if isinstance(item, dict)
        and item.get("intent_id") == intent_id
        and item.get("status") == "captured"
    ]
    legacy_phases = {item.get("phase") for item in legacy_events}
    anchors_complete = (
        isinstance(anchors, dict)
        and isinstance(anchors.get("pre"), dict)
        and isinstance(anchors.get("post"), dict)
        and anchors["pre"].get("status") == "captured"
        and anchors["post"].get("status") == "captured"
    ) or legacy_phases == {"pre", "post"}
    checks.check(
        "gui_boundary_anchors_and_delta_complete",
        anchors_complete
        and isinstance(delta, dict)
        and delta.get("status") == "complete"
        and [
            item.get("checkpoint_id")
            for item in delta.get("channels", [])
            if isinstance(item, dict)
        ]
        == expected_checkpoint_ids
        and all(
            item.get("status") == "compared"
            for item in delta.get("channels", [])
            if isinstance(item, dict)
        ),
        "GUI action boundary anchors or state delta are incomplete",
    )
    expected_checkpoint_by_id = {
        item["checkpoint_id"]: item for item in intent["source_checkpoints"]
    }
    channel_contracts_ok = True
    for channel in (pre_channels or []) + (post_channels or []):
        source_checkpoint = expected_checkpoint_by_id.get(channel.get("checkpoint_id"))
        oracle = (
            source_checkpoint.get("oracle")
            if isinstance(source_checkpoint, dict)
            else None
        )
        try:
            expected_channel = bind_intent_observer_channel(
                materialize_checkpoint_observer_channel(
                    str(channel.get("checkpoint_id", "")), oracle
                ),
                intent,
            )
        except Exception:
            expected_channel = None
        if not isinstance(expected_channel, dict) or any(
            channel.get(field) != expected_channel.get(field)
            for field in ("checkpoint_id", "observer", "projection", "arguments")
        ):
            channel_contracts_ok = False
    checks.check(
        "gui_channels_match_contracts",
        channel_contracts_ok,
        "GUI observer channel differs from the source observation contract",
    )

    approved = values["approved_command"]
    command_evidence = certificate.get("command_evidence")
    command_execution = _execution_excerpt(command_execution_source)
    embedded_command_execution = (
        command_evidence.get("execution")
        if isinstance(command_evidence, dict)
        and isinstance(command_evidence.get("execution"), dict)
        else {}
    )
    checks.check(
        "command_request_exact",
        isinstance(command_evidence, dict)
        and command_evidence.get("request") == approved
        and command_execution.get("connector_result", {}).get("request") == approved
        and embedded_command_execution.get("connector_result", {}).get("request")
        == approved,
        "approved command request changed before or during execution",
    )
    checks.check(
        "command_execution_exact",
        isinstance(command_evidence, dict)
        and command_evidence.get("execution") == command_execution,
        "command execution evidence was altered",
    )
    expected_command_transition = compare_observed_contract(
        intent=intent,
        gui_intent=gui_intent,
        connector_result=command_execution_source.get("connector_result", {}),
    )
    command_contract_is_result = (
        expected_command_transition.get("verification_mode")
        == OPERATION_RESULT_VERIFICATION
    )
    command_contract_key = (
        "result_equivalence"
        if command_contract_is_result
        else "transition_equivalence"
    )
    checks.check(
        (
            "command_result_equivalence_exact"
            if command_contract_is_result
            else "command_transition_equivalence_exact"
        ),
        isinstance(command_evidence, dict)
        and command_evidence.get(command_contract_key)
        == expected_command_transition
        and (
            expected_command_transition.get("passed") is True
            or core_semantic_scope
        ),
        "GUI action and CLI command verification contracts differ",
    )
    checks.check(
        "command_live_same_app",
        embedded_command_execution.get("passed") is True
        and embedded_command_execution.get("provenance")
        == "live_same_app_cli_test"
        and embedded_command_execution.get("connector_result", {}).get("passed")
        is True,
        "command was not executed successfully against the live same app",
    )
    command_execution_checkpoints = embedded_command_execution.get("checkpoints")
    checks.check(
        "command_execution_obligations_exact",
        isinstance(command_execution_checkpoints, list)
        and [item.get("checkpoint_id") for item in command_execution_checkpoints]
        == expected_checkpoint_ids
        and [
            item.get("semantic_obligation_id")
            for item in command_execution_checkpoints
        ]
        == expected_obligation_ids
        and all(item.get("passed") is True for item in command_execution_checkpoints),
        "command execution did not satisfy every certified obligation",
    )
    command_equivalence = values["command_equivalence"]
    command_core_checks = command_equivalence.get("checks", {})
    checks.check(
        "command_equivalence_exact",
        isinstance(command_evidence, dict)
        and command_evidence.get("equivalence") == command_equivalence
        and command_equivalence.get("equivalent") is True
        and (
            all(command_equivalence.get("checks", {}).values())
            if not core_semantic_scope
            else command_equivalence.get("core_semantic_equivalent") is True
            and all(
                command_core_checks.get(name) is True
                for name in (
                    "gui_source_test_unchanged",
                    "gui_intent_evidence_complete",
                    "checkpoint_ids_exact",
                    "semantic_obligation_ids_exact",
                    "cli_all_checkpoints_pass",
                )
            )
        ),
        "GUI action and command equivalence evidence is incomplete",
    )

    bound_test = values["bound_cli_test"]
    cli_evidence = certificate.get("cli_test_evidence")
    cli_execution = _execution_excerpt(cli_execution_source)
    embedded_cli_execution = (
        cli_evidence.get("execution")
        if isinstance(cli_evidence, dict)
        and isinstance(cli_evidence.get("execution"), dict)
        else {}
    )
    checks.check(
        "cli_test_spec_exact",
        isinstance(cli_evidence, dict)
        and cli_evidence.get("spec") == bound_test,
        "bound CLI Test was altered",
    )
    bound_checkpoint_ids = [
        item.get("checkpoint_id") for item in bound_test.get("checkpoints", [])
    ]
    bound_obligation_ids = [
        item.get("semantic_obligation_id")
        for item in bound_test.get("checkpoints", [])
    ]
    bound_predicates = [
        {
            "obligation_id": item.get("semantic_obligation_id"),
            "checkpoint_id": item.get("checkpoint_id"),
            "oracle": item.get("oracle"),
            "source_assertion": item.get("source_assertion"),
        }
        for item in bound_test.get("checkpoints", [])
    ]
    source_predicates = [
        {
            "obligation_id": item["obligation_id"],
            "checkpoint_id": item["checkpoint_id"],
            "oracle": item["predicate"]["oracle"],
            "source_assertion": item["predicate"]["source_assertion"],
        }
        for item in expected_obligations
    ]
    checks.check(
        "cli_test_exact_obligation_coverage",
        bound_checkpoint_ids == expected_checkpoint_ids
        and bound_obligation_ids == expected_obligation_ids
        and bound_predicates == source_predicates,
        "CLI Test omitted or weakened a source semantic predicate",
    )
    bound_actions = bound_test.get("actions")
    identity_zero_action = (
        approved.get("execution_mode") == "identity_zero_action"
    )
    if identity_zero_action:
        bound_action_matches = bound_actions == []
    else:
        bound_request = (
            bound_actions[0].get("request")
            if isinstance(bound_actions, list)
            and len(bound_actions) == 1
            and isinstance(bound_actions[0], dict)
            else None
        )
        bound_action_matches = bound_request == approved
    checks.check(
        "cli_test_request_exact",
        bound_action_matches
        and cli_execution.get("connector_result", {}).get("request") == approved
        and embedded_cli_execution.get("connector_result", {}).get("request")
        == approved,
        "CLI Test action differs from the approved command",
    )
    checks.check(
        "cli_test_execution_exact",
        isinstance(cli_evidence, dict)
        and cli_evidence.get("execution") == cli_execution,
        "CLI Test execution evidence was altered",
    )
    expected_cli_test_transition = compare_observed_contract(
        intent=intent,
        gui_intent=gui_intent,
        connector_result=cli_execution_source.get("connector_result", {}),
    )
    cli_contract_is_result = (
        expected_cli_test_transition.get("verification_mode")
        == OPERATION_RESULT_VERIFICATION
    )
    cli_contract_key = (
        "result_equivalence"
        if cli_contract_is_result
        else "transition_equivalence"
    )
    checks.check(
        (
            "cli_test_result_equivalence_exact"
            if cli_contract_is_result
            else "cli_test_transition_equivalence_exact"
        ),
        isinstance(cli_evidence, dict)
        and cli_evidence.get(cli_contract_key)
        == expected_cli_test_transition
        and (
            expected_cli_test_transition.get("passed") is True
            or core_semantic_scope
        ),
        "GUI Test and CLI Test verification contracts differ",
    )
    checks.check(
        "cli_test_live_same_app",
        embedded_cli_execution.get("passed") is True
        and embedded_cli_execution.get("provenance") == "live_same_app_cli_test"
        and embedded_cli_execution.get("connector_result", {}).get("passed")
        is True,
        "CLI Test was not executed successfully against the live same app",
    )
    cli_execution_checkpoints = embedded_cli_execution.get("checkpoints")
    checks.check(
        "cli_test_execution_obligations_exact",
        isinstance(cli_execution_checkpoints, list)
        and [item.get("checkpoint_id") for item in cli_execution_checkpoints]
        == expected_checkpoint_ids
        and [
            item.get("semantic_obligation_id")
            for item in cli_execution_checkpoints
        ]
        == expected_obligation_ids
        and all(item.get("passed") is True for item in cli_execution_checkpoints),
        "CLI Test execution did not satisfy every certified obligation",
    )
    test_equivalence = values["test_equivalence"]
    test_core_checks = test_equivalence.get("checks", {})
    checks.check(
        "gui_cli_test_equivalence_exact",
        isinstance(cli_evidence, dict)
        and cli_evidence.get("equivalence") == test_equivalence
        and test_equivalence.get("passed") is True
        and (
            all(test_equivalence.get("checks", {}).values())
            if not core_semantic_scope
            else test_equivalence.get("core_semantic_equivalent") is True
            and all(
                test_core_checks.get(name) is True
                for name in (
                    "gui_source_test_unchanged",
                    "gui_intent_evidence_complete",
                    "checkpoint_ids_exact",
                    "semantic_obligation_ids_exact",
                    "cli_all_checkpoints_pass",
                )
            )
        )
        and test_equivalence.get("semantic_obligation_ids")
        == expected_obligation_ids,
        "GUI Test and CLI Test obligation vectors are not equivalent",
    )
    command_vector = command_equivalence.get("gui_checkpoint_vector")
    cli_command_vector = command_equivalence.get("cli_checkpoint_vector")
    gui_test_vector = test_equivalence.get("gui_checkpoint_vector")
    cli_test_vector = test_equivalence.get("cli_checkpoint_vector")
    checks.check(
        "cross_step_checkpoint_vectors_exact",
        (
            command_vector
            == cli_command_vector
            == gui_test_vector
            == cli_test_vector
            and [item.get("checkpoint_id") for item in command_vector or []]
            == expected_checkpoint_ids
            and all(item.get("passed") is True for item in command_vector or [])
        )
        if not core_semantic_scope
        else (
            cli_command_vector == cli_test_vector
            and [
                item.get("checkpoint_id")
                for item in cli_command_vector or []
            ]
            == expected_checkpoint_ids
            and all(
                item.get("passed") is True
                for item in cli_command_vector or []
            )
        ),
        "checkpoint value vectors drifted across command and test validation",
    )

    for label, execution in (
        ("command", embedded_command_execution),
        ("cli_test", embedded_cli_execution),
    ):
        cleanup = execution.get("cleanup")
        target_pids = cleanup.get("target_pids") if isinstance(cleanup, dict) else None
        handled = (
            set(cleanup.get("terminate_sent", []) + cleanup.get("kill_sent", []))
            if isinstance(cleanup, dict)
            else set()
        )
        checks.check(
            f"{label}_cleanup_complete",
            isinstance(target_pids, list)
            and bool(target_pids)
            and cleanup.get("remaining") == []
            and set(target_pids).issubset(handled),
            f"{label} process cleanup is missing or incomplete",
        )

    diagnostic = certificate.get("diagnostic_mutations")
    expected_diagnostic = _diagnostic_mutation_excerpt(values["mutation"])
    checks.check(
        "diagnostic_mutations_exact",
        diagnostic == expected_diagnostic
        and expected_diagnostic.get("passed") is True
        and expected_diagnostic.get("supports_shared_implementation_fault_claim")
        is False,
        "diagnostic mutation evidence was altered or overclaimed",
    )
    command_mutants = (
        diagnostic.get("command_mutants") if isinstance(diagnostic, dict) else None
    )
    assertion_mutants = (
        diagnostic.get("assertion_mutants") if isinstance(diagnostic, dict) else None
    )
    mutation_metrics = (
        diagnostic.get("metrics") if isinstance(diagnostic, dict) else None
    )
    mutation_metrics_map = (
        mutation_metrics if isinstance(mutation_metrics, dict) else {}
    )
    verified_no_effect_action = connector_reported_no_effect(
        embedded_command_execution
    )
    command_mutation_status = (
        diagnostic.get("command_mutation_status")
        if isinstance(diagnostic, dict)
        else None
    )
    checks.check(
        "diagnostic_mutations_effective",
        isinstance(command_mutants, list)
        and (
            (
                identity_zero_action
                and command_mutants == []
                and mutation_metrics_map.get("command_mutants") == 0
                and mutation_metrics_map.get("command_mutants_killed") == 0
            )
            or (
                verified_no_effect_action
                and command_mutation_status
                == "not_applicable_verified_no_effect"
                and command_mutants == []
                and mutation_metrics_map.get("command_mutants") == 0
                and mutation_metrics_map.get("command_mutants_killed") == 0
            )
            or (
                not identity_zero_action
                and bool(command_mutants)
                and all(item.get("killed") is True for item in command_mutants)
            )
        )
        and isinstance(assertion_mutants, list)
        and bool(assertion_mutants)
        and all(item.get("rejected") is True for item in assertion_mutants)
        and isinstance(mutation_metrics, dict)
        and mutation_metrics_map.get("command_mutants") == len(command_mutants)
        and mutation_metrics_map.get("command_mutants_killed") == len(command_mutants)
        and mutation_metrics_map.get("assertion_mutants") == len(assertion_mutants)
        and mutation_metrics_map.get("assertion_mutants_rejected")
        == len(assertion_mutants),
        "diagnostic mutations were not all killed/rejected",
    )

    shared_faults = certificate.get("shared_implementation_faults")
    has_shared_artifact = "shared_implementation_faults" in values
    if level == "fault_certified":
        mutants = (
            shared_faults.get("mutants") if isinstance(shared_faults, dict) else None
        )
        checks.check(
            "shared_fault_evidence_complete",
            has_shared_artifact
            and shared_faults == values["shared_implementation_faults"]
            and shared_faults.get("status") == "complete"
            and isinstance(mutants, list)
            and bool(mutants)
            and all(item.get("killed") is True for item in mutants),
            "fault_certified requires bound, non-empty shared implementation faults",
        )
    else:
        checks.check(
            "oracle_level_not_overclaimed",
            level == "oracle_certified"
            and isinstance(shared_faults, dict)
            and shared_faults == {"status": "not_evaluated", "mutants": []},
            "oracle certificate contains an unsupported fault claim",
        )

    summary = values["summary"]
    checks.check(
        "source_run_summary_passed",
        summary.get("passed") is True
        and summary.get("command_equivalence_passed") is True
        and summary.get("gui_cli_test_equivalence_passed") is True
        and summary.get("mutation_passed") is True
        and summary.get("source_gui_test_unchanged") is True,
        "source run summary does not support certificate issuance",
    )
    return checks.report(certificate)


def verify_obligation_certificate(
    certificate: Mapping[str, Any], project_root: Path
) -> dict[str, Any]:
    try:
        report = _verify_payload(certificate, project_root)
    except (CertificateError, KeyError, TypeError, AttributeError) as error:
        return {
            "verifier_version": VERIFIER_VERSION,
            "certificate_id": certificate.get("certificate_id"),
            "passed": False,
            "checks": {"verifier_completed": False},
            "rejections": [
                {
                    "code": "verifier_exception",
                    "detail": str(error),
                }
            ],
        }
    stored = certificate.get("verification")
    if isinstance(stored, dict) and stored:
        if stored != report:
            report = deepcopy(report)
            report["passed"] = False
            report["checks"]["stored_verification_exact"] = False
            report["rejections"].append(
                {
                    "code": "stored_verification_exact",
                    "detail": "stored verification differs from recomputed verification",
                }
            )
        else:
            report = deepcopy(report)
            report["checks"]["stored_verification_exact"] = True
    return report
