from __future__ import annotations

from typing import Any, Mapping


def _require_hash(value: str, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError(f"{label} must be a SHA-256 hex digest")
    try:
        int(value, 16)
    except ValueError as exc:
        raise ValueError(f"{label} must be a SHA-256 hex digest") from exc
    return value.lower()


def task_spec_cache_key(
    *,
    source_id: str,
    source_method_sha256: str,
    prompt_sha256: str,
    schema_sha256: str,
    resolution_contract_sha256: str,
    provider: str,
    model: str,
) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "source_method_sha256": _require_hash(
            source_method_sha256, "source_method_sha256"
        ),
        "prompt_sha256": _require_hash(prompt_sha256, "prompt_sha256"),
        "schema_sha256": _require_hash(schema_sha256, "schema_sha256"),
        "resolution_contract_sha256": _require_hash(
            resolution_contract_sha256, "resolution_contract_sha256"
        ),
        "provider": provider,
        "model": model,
    }


def gui_evidence_cache_key(
    *,
    source_id: str,
    source_method_sha256: str,
    libreoffice_revision: str,
    profile_sha256: str,
    observer_contract_sha256: str,
    seed_assets_sha256: str,
) -> dict[str, Any]:
    return {
        "source_id": source_id,
        "source_method_sha256": _require_hash(
            source_method_sha256, "source_method_sha256"
        ),
        "libreoffice_revision": libreoffice_revision,
        "profile_sha256": _require_hash(profile_sha256, "profile_sha256"),
        "observer_contract_sha256": _require_hash(
            observer_contract_sha256, "observer_contract_sha256"
        ),
        "seed_assets_sha256": _require_hash(
            seed_assets_sha256, "seed_assets_sha256"
        ),
    }


def capability_qualification_cache_key(
    *,
    capability_id: str,
    implementation_sha256: str,
    argument_schema_sha256: str,
    effect_contract_sha256: str,
    observer_contract_sha256: str,
    libreoffice_revision: str,
    non_target_arguments_sha256: str,
) -> dict[str, Any]:
    return {
        "capability_id": capability_id,
        "implementation_sha256": _require_hash(
            implementation_sha256, "implementation_sha256"
        ),
        "argument_schema_sha256": _require_hash(
            argument_schema_sha256, "argument_schema_sha256"
        ),
        "effect_contract_sha256": _require_hash(
            effect_contract_sha256, "effect_contract_sha256"
        ),
        "observer_contract_sha256": _require_hash(
            observer_contract_sha256, "observer_contract_sha256"
        ),
        "libreoffice_revision": libreoffice_revision,
        "non_target_arguments_sha256": _require_hash(
            non_target_arguments_sha256, "non_target_arguments_sha256"
        ),
    }


def certificate_cache_key(
    *,
    member_id: str,
    task_spec_sha256: str,
    gui_evidence_sha256: str,
    command_sha256: str,
    cli_test_sha256: str,
    observer_contract_sha256: str,
    verifier_sha256: str,
) -> dict[str, Any]:
    return {
        "member_id": member_id,
        "task_spec_sha256": _require_hash(
            task_spec_sha256, "task_spec_sha256"
        ),
        "gui_evidence_sha256": _require_hash(
            gui_evidence_sha256, "gui_evidence_sha256"
        ),
        "command_sha256": _require_hash(command_sha256, "command_sha256"),
        "cli_test_sha256": _require_hash(cli_test_sha256, "cli_test_sha256"),
        "observer_contract_sha256": _require_hash(
            observer_contract_sha256, "observer_contract_sha256"
        ),
        "verifier_sha256": _require_hash(verifier_sha256, "verifier_sha256"),
    }


def changed_cache_fields(
    previous: Mapping[str, Any], current: Mapping[str, Any]
) -> list[str]:
    return sorted(
        field
        for field in set(previous) | set(current)
        if previous.get(field) != current.get(field)
    )
