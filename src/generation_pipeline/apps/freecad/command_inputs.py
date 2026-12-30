from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping


COMMAND_INPUT_CONTRACT_REVISION = "freecad_command_inputs_v1"
FORBIDDEN_KEY_FRAGMENTS = (
    "expected",
    "oracle",
    "checkpoint",
    "post_state",
    "post_artifact",
    "gui_result",
    "cli_result",
    "mutation",
    "certificate",
)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha256_value(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _command_action(action: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "action_id": action["action_id"],
        "capability": action["capability"],
        "operation_type": action["operation_type"],
        "arguments": [
            {
                "name": argument["name"],
                "value": argument["value"],
                "value_type": argument["value_type"],
            }
            for argument in action.get("arguments", [])
        ],
    }


def _bound_argument(argument: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "name": argument["name"],
        "source_action_id": argument["source_action_id"],
        "source_argument_name": argument["source_argument_name"],
        "value": argument["value"],
        "value_type": argument["value_type"],
    }


def _argument_binding(binding: Mapping[str, Any]) -> dict[str, str]:
    return {
        "parameter_name": str(binding["parameter_name"]),
        "source_action_id": str(binding["source_action_id"]),
        "source_argument_name": str(binding["source_argument_name"]),
    }


def forbidden_key_paths(value: Any, path: str = "$") -> list[str]:
    matches: list[str] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_text = str(key).lower()
            child_path = f"{path}.{key}"
            if any(fragment in key_text for fragment in FORBIDDEN_KEY_FRAGMENTS):
                matches.append(child_path)
            matches.extend(forbidden_key_paths(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            matches.extend(forbidden_key_paths(child, f"{path}[{index}]"))
    return matches


def _live_seed(
    reference_bindings: Mapping[str, Any],
    pre_document_projection: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    documents = []
    for reference, binding in reference_bindings.items():
        value = binding.get("value") if isinstance(binding, Mapping) else None
        if (
            isinstance(binding, Mapping)
            and binding.get("available") is True
            and isinstance(value, Mapping)
            and value.get("type_id") == "App::Document"
        ):
            documents.append(
                {
                    "source_reference": str(reference),
                    "name": value["name"],
                    "label": value["label"],
                }
            )
    unique = {(item["name"], item["label"]): item for item in documents}
    if len(unique) != 1:
        raise ValueError("live-only seed requires one unique bound document")
    document = next(iter(unique.values()))
    seed_document = dict(document)
    if isinstance(pre_document_projection, Mapping):
        projected = [
            item
            for item in pre_document_projection.get("documents", [])
            if item.get("name") == document["name"]
        ]
        if len(projected) != 1:
            raise ValueError("live-only pre projection has no unique bound document")
        seed_document["objects"] = [
            {
                "name": item["name"],
                "label": item["label"],
                "type_id": item["type_id"],
            }
            for item in projected[0].get("objects", [])
        ]
    return {
        "mode": "declarative_document",
        "documents": [seed_document],
    }


def build_command_input_catalog(
    cohort: Mapping[str, Any],
    dispositions: Mapping[str, Any],
    boundary_index: Mapping[str, Any],
    *,
    cohort_path: Path,
    dispositions_path: Path,
    boundary_index_path: Path,
    evidence_root: Path,
) -> dict[str, Any]:
    dynamic_ids = list(dispositions.get("dynamic_member_ids", []))
    records_by_id = {
        str(record["member_id"]): record for record in cohort.get("records", [])
    }
    boundary_by_id = {
        str(record["member_id"]): record
        for record in boundary_index.get("records", [])
    }
    if list(boundary_by_id) != dynamic_ids:
        raise ValueError("boundary index differs from source-qualified membership")
    records: list[dict[str, Any]] = []
    for member_id in dynamic_ids:
        source_record = records_by_id.get(member_id)
        boundary = boundary_by_id.get(member_id)
        if source_record is None or boundary is None:
            raise ValueError(f"missing command input source: {member_id}")
        semantic = source_record["semantic_intent"]
        reference_bindings = deepcopy(
            boundary.get("pre_source_reference_bindings", {})
        )
        if boundary.get("evidence_level") == "persisted_boundary":
            artifacts = list(boundary.get("pre_artifacts", []))
            if len(artifacts) != 1:
                raise ValueError(f"expected one persisted pre artifact: {member_id}")
            artifact = artifacts[0]
            artifact_path = evidence_root / str(artifact["path"])
            if not artifact_path.is_file() or sha256_path(artifact_path) != artifact["sha256"]:
                raise ValueError(f"pre artifact identity mismatch: {member_id}")
            seed = {
                "mode": "persisted_pre_artifact",
                "artifact": {
                    "path": str(artifact["path"]),
                    "sha256": str(artifact["sha256"]),
                },
            }
        elif boundary.get("evidence_level") == "live_boundary_only":
            if boundary.get("pre_artifacts"):
                raise ValueError("live-only boundary unexpectedly has a pre artifact")
            seed = _live_seed(
                reference_bindings,
                boundary.get("pre_document_projection"),
            )
        else:
            raise ValueError(f"unsupported boundary evidence level: {member_id}")
        record = {
            "app": "freecad",
            "member_id": member_id,
            "source_id": source_record["source_id"],
            "intent_id": source_record["intent_id"],
            "capability_id": source_record["capability_id"],
            "canonical_operation": source_record["canonical_operation"],
            "source_identity": {
                "relative_path": source_record["source"]["relative_path"],
                "source_sha256": source_record["source"]["source_sha256"],
                "source_method_sha256": source_record["source"][
                    "source_method_sha256"
                ],
            },
            "request_input": {
                "capability": semantic["capability"],
                "operation": semantic["operation"],
                "source_action_ids": list(semantic["source_action_ids"]),
                "source_actions": [
                    _command_action(action) for action in semantic["source_actions"]
                ],
                "argument_bindings": [
                    _argument_binding(binding)
                    for binding in semantic["argument_bindings"]
                ],
                "bound_arguments": [
                    _bound_argument(argument)
                    for argument in semantic["bound_arguments"]
                ],
                "pre_source_reference_bindings": reference_bindings,
            },
            "seed": seed,
        }
        leaks = forbidden_key_paths(record)
        if leaks:
            raise ValueError(f"forbidden command-input keys: {leaks}")
        records.append(record)
    document = {
        "schema_version": 1,
        "step": "freecad_command_input_catalog",
        "status": "pass",
        "app": "freecad",
        "contract_revision": COMMAND_INPUT_CONTRACT_REVISION,
        "records": records,
        "record_ids": dynamic_ids,
        "records_sha256": sha256_value(records),
        "provenance": {
            "cohort": {"path": str(cohort_path), "sha256": sha256_path(cohort_path)},
            "dispositions": {
                "path": str(dispositions_path),
                "sha256": sha256_path(dispositions_path),
            },
            "boundary_index": {
                "path": str(boundary_index_path),
                "sha256": sha256_path(boundary_index_path),
            },
        },
        "controls": {
            "records": len(records),
            "cli_runs": 0,
            "dynamic_results_read": 0,
            "external_cli_inputs": 0,
            "case_specific_repairs": 0,
            "forbidden_key_occurrences": 0,
        },
    }
    if forbidden_key_paths(document):
        raise ValueError("command catalog envelope contains forbidden keys")
    return document


def audit_command_input_catalog(
    catalog: Mapping[str, Any],
    dispositions: Mapping[str, Any],
    *,
    evidence_root: Path,
) -> dict[str, bool]:
    expected = list(dispositions.get("dynamic_member_ids", []))
    records = list(catalog.get("records", []))
    actual = [record.get("member_id") for record in records]
    artifact_exact = True
    live_seed_exact = True
    bindings_explicit = True
    argument_provenance = True
    for record in records:
        seed = record.get("seed", {})
        if seed.get("mode") == "persisted_pre_artifact":
            artifact = seed.get("artifact", {})
            path = evidence_root / str(artifact.get("path", ""))
            artifact_exact &= path.is_file() and sha256_path(path) == artifact.get(
                "sha256"
            )
        elif seed.get("mode") == "declarative_document":
            documents = seed.get("documents", [])
            live_seed_exact &= len(documents) == 1 and {
                "source_reference",
                "name",
                "label",
            } <= set(documents[0]) and set(documents[0]) <= {
                "source_reference",
                "name",
                "label",
                "objects",
            }
        else:
            artifact_exact = False
            live_seed_exact = False
        request = record.get("request_input", {})
        bindings = request.get("pre_source_reference_bindings", {})
        bindings_explicit &= isinstance(bindings, Mapping) and all(
            isinstance(item, Mapping) and isinstance(item.get("available"), bool)
            for item in bindings.values()
        )
        action_ids = set(request.get("source_action_ids", []))
        argument_provenance &= all(
            argument.get("source_action_id") in action_ids
            and bool(argument.get("source_argument_name"))
            for argument in request.get("bound_arguments", [])
        )
    controls = catalog.get("controls", {})
    return {
        "status_pass": catalog.get("status") == "pass",
        "app_and_contract_exact": catalog.get("app") == "freecad"
        and catalog.get("contract_revision") == COMMAND_INPUT_CONTRACT_REVISION,
        "dynamic_membership_and_order_exact": actual == expected,
        "dynamic_members_unique": len(actual) == len(set(actual)),
        "records_hash_exact": catalog.get("records_sha256") == sha256_value(records),
        "forbidden_keys_absent": not forbidden_key_paths(catalog),
        "pre_artifacts_exact": artifact_exact,
        "live_seed_exact": live_seed_exact,
        "reference_bindings_explicit": bindings_explicit,
        "arguments_source_bound": argument_provenance,
        "zero_cli_external_or_repair": controls.get("cli_runs") == 0
        and controls.get("external_cli_inputs") == 0
        and controls.get("case_specific_repairs") == 0,
    }


__all__ = [
    "COMMAND_INPUT_CONTRACT_REVISION",
    "FORBIDDEN_KEY_FRAGMENTS",
    "audit_command_input_catalog",
    "build_command_input_catalog",
    "canonical_json",
    "forbidden_key_paths",
    "sha256_path",
    "sha256_value",
]
