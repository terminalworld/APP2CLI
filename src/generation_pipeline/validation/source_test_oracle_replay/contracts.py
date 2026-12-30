from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


STOR_STATUSES = frozenset(
    {
        "stor_pass",
        "stor_failed",
        "stor_not_applicable",
        "stor_not_applicable_dataless",
    }
)
ORACLE_STRENGTHS = frozenset({"oracle_mutStrong", "oracle_mutWeak"})
LIFECYCLE_STRATEGIES = frozenset(
    {"attached_uno_session", "artifact_reopen_rebind"}
)

_FORBIDDEN_COMMAND_INPUT_KEYS = frozenset(
    {
        "expected",
        "gui_post_state",
        "checkpoint_actual",
        "verifier_result",
        "mutation_result",
        "certificate_verdict",
        "stor_execution_result",
    }
)


class STORContractError(ValueError):
    pass


@dataclass(frozen=True)
class ResolvedSTORInput:
    module: str
    app: str
    source_id: str
    intent_id: str
    source_path: Path
    source_symbol: str
    source_method_sha256: str
    fixed_cli_test_path: Path
    approved_request: Mapping[str, Any]
    seed: Mapping[str, Any]
    task_spec: Mapping[str, Any]
    intent: Mapping[str, Any]
    provenance: str


@dataclass(frozen=True)
class ActionSlice:
    start_line: int
    end_line: int
    source_text: str
    action_ids: tuple[str, ...]
    defined_names: tuple[str, ...]
    post_slice_uses: tuple[str, ...]


def _walk_mapping(value: Any, path: tuple[str, ...] = ()) -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            name = str(key)
            if name in _FORBIDDEN_COMMAND_INPUT_KEYS:
                raise STORContractError(
                    "forbidden outcome-derived command input: "
                    + ".".join((*path, name))
                )
            _walk_mapping(child, (*path, name))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _walk_mapping(child, (*path, str(index)))


def validate_fixed_request(request: Mapping[str, Any]) -> None:
    command = request.get("command")
    capability = request.get("capability")
    arguments = request.get("arguments")
    if not isinstance(command, str) or not command:
        raise STORContractError("fixed request must contain command")
    if not isinstance(capability, str) or not capability:
        raise STORContractError("fixed request must contain capability")
    if not isinstance(arguments, Mapping):
        raise STORContractError("fixed request arguments must be an object")
    _walk_mapping({"arguments": arguments})


def validate_lifecycle(value: str) -> None:
    if value not in LIFECYCLE_STRATEGIES:
        raise STORContractError(f"unsupported STOR lifecycle: {value}")


__all__ = [
    "ActionSlice",
    "LIFECYCLE_STRATEGIES",
    "ORACLE_STRENGTHS",
    "ResolvedSTORInput",
    "STORContractError",
    "STOR_STATUSES",
    "validate_fixed_request",
    "validate_lifecycle",
]
