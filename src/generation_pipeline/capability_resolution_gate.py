from __future__ import annotations

import ast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from generation_pipeline.content_cache import ContentAddressedJSONCache, canonical_json, content_key
from generation_pipeline.prior_knowledge import (
    _click_command,
    _click_parameters,
    _effect_contract,
    git_revision,
    sha256_file,
)
from generation_pipeline.providers import LLMProvider


SCHEMA_VERSION = 1
ROUTES = {
    "direct_candidate",
    "compose_candidate",
    "extend_required",
    "generate_required",
}
_GROUP_NAMES = {
    "style_group": "style",
    "export_group": "export",
    "config_group": "config",
}
_SHARED_GROUPS = {"document", "style", "export", "session", "config", "cli"}


@dataclass(frozen=True)
class OfficialSource:
    source_kind: str
    repository_root: Path
    cli_file: Path


def _source_lines(path: Path, node: ast.FunctionDef) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    return "\n".join(lines[node.lineno - 1 : node.end_lineno]) + "\n"


def extract_official_commands(source: OfficialSource) -> list[dict[str, Any]]:
    tree = ast.parse(source.cli_file.read_text(encoding="utf-8"))
    revision = git_revision(source.repository_root)
    file_hash = sha256_file(source.cli_file)
    records: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        found = _click_command(node)
        if found is None:
            continue
        raw_group, command = found
        group = _GROUP_NAMES.get(raw_group, raw_group)
        command_path = [command] if group == "cli" else [group, command]
        source_text = _source_lines(source.cli_file, node)
        record = {
            "command_id": f"{source.source_kind}:{'.'.join(command_path)}",
            "source_kind": source.source_kind,
            "source_revision": revision,
            "source_file": str(source.cli_file.resolve()),
            "source_file_sha256": file_hash,
            "source_function_sha256": hashlib.sha256(
                source_text.encode("utf-8")
            ).hexdigest(),
            "source_lines": {"start": node.lineno, "end": node.end_lineno},
            "group": group,
            "command": command,
            "command_path": command_path,
            "parameters": list(_click_parameters(node)),
            "help": ast.get_docstring(node, clean=True) or "",
            "application_scopes": (
                ["libreoffice_writer", "libreoffice_calc", "libreoffice_impress"]
                if group in _SHARED_GROUPS
                else [f"libreoffice_{group}"]
            ),
            "effect_contract": _effect_contract(
                group, command, source.source_kind
            ),
        }
        records.append(record)
    return sorted(records, key=lambda item: item["command_id"])


def build_official_command_inventory(project_root: Path) -> dict[str, Any]:
    sources = [
        OfficialSource(
            source_kind="cli_anything_upstream",
            repository_root=project_root / "third_party" / "CLI-Anything",
            cli_file=(
                project_root
                / "third_party/CLI-Anything/libreoffice/agent-harness"
                / "cli_anything/libreoffice/libreoffice_cli.py"
            ),
        ),
        OfficialSource(
            source_kind="gui_vs_cli_patched",
            repository_root=project_root / "third_party" / "gui-vs-cli",
            cli_file=(
                project_root
                / "third_party/gui-vs-cli/CLI-Anything/libreoffice/agent-harness"
                / "cli_anything/libreoffice/libreoffice_cli.py"
            ),
        ),
    ]
    commands = [
        command
        for source in sources
        for command in extract_official_commands(source)
    ]
    counts = Counter(command["source_kind"] for command in commands)
    expected = {
        "cli_anything_upstream": 40,
        "gui_vs_cli_patched": 63,
    }
    if dict(counts) != expected:
        raise ValueError(
            f"official command inventory count mismatch: {dict(counts)} != {expected}"
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "inventory_sha256": content_key(commands),
        "metrics": {
            "commands": len(commands),
            "by_source": expected,
            "writer_applicable": sum(
                "libreoffice_writer" in item["application_scopes"]
                for item in commands
            ),
        },
        "commands": commands,
    }


def capability_requirements(contract: Mapping[str, Any]) -> list[str]:
    requirements = [f"operation:{contract['canonical_operation']}"]
    requirements.extend(
        f"argument:{item['name']}:{item['value_type']}"
        for item in contract.get("argument_schema", [])
    )
    projection_requirements = [
        "projection:{observer}:{projection}:{oracle_kind}:{comparison}".format(
            observer=item["observer"],
            projection=item["projection"],
            oracle_kind=item["oracle_kind"],
            comparison=item["comparison"],
        )
        for item in contract.get("target_delta_signature", [])
    ]
    counts = Counter(projection_requirements)
    occurrences: Counter[str] = Counter()
    for requirement in projection_requirements:
        occurrences[requirement] += 1
        requirements.append(
            requirement
            if counts[requirement] == 1
            else f"{requirement}#{occurrences[requirement]}"
        )
    return requirements


def compact_capability(family: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "capability_id": family["capability_id"],
        "contract": deepcopy(family["contract"]),
        "requirements": capability_requirements(family["contract"]),
    }


def compact_inventory_for_app(
    inventory: Mapping[str, Any], app: str
) -> list[dict[str, Any]]:
    return [
        {
            "command_id": item["command_id"],
            "command_path": item["command_path"],
            "parameters": item["parameters"],
            "help": item["help"],
            "effect_contract": item["effect_contract"],
            "source_revision": item["source_revision"],
        }
        for item in inventory["commands"]
        if app in item["application_scopes"]
    ]


def capability_resolution_schema() -> dict[str, Any]:
    binding = {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "command_id",
            "command_argument",
            "binding_kind",
            "capability_argument",
            "constant_value",
        ],
        "properties": {
            "command_id": {"type": "string"},
            "command_argument": {"type": "string"},
            "binding_kind": {
                "type": "string",
                "enum": ["capability_argument", "constant", "runtime"],
            },
            "capability_argument": {"type": ["string", "null"]},
            "constant_value": {
                "type": ["string", "number", "integer", "boolean", "null"]
            },
        },
    }
    resolution = {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "capability_id",
            "route",
            "command_ids",
            "argument_bindings",
            "covered_requirements",
            "uncovered_requirements",
            "rationale",
        ],
        "properties": {
            "capability_id": {"type": "string"},
            "route": {"type": "string", "enum": sorted(ROUTES)},
            "command_ids": {
                "type": "array",
                "items": {"type": "string"},
            },
            "argument_bindings": {"type": "array", "items": binding},
            "covered_requirements": {
                "type": "array",
                "items": {"type": "string"},
            },
            "uncovered_requirements": {
                "type": "array",
                "items": {"type": "string"},
            },
            "rationale": {"type": "string"},
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["schema_version", "resolutions"],
        "properties": {
            "schema_version": {"type": "integer", "const": SCHEMA_VERSION},
            "resolutions": {"type": "array", "items": resolution},
        },
    }


SYSTEM_PROMPT = """\
For each atomic LibreOffice Writer capability, propose exactly one resolution
route using only command IDs in the supplied fixed inventory. direct_candidate
means exactly one command covers every requirement; compose_candidate means an
ordered sequence of at least two commands covers every requirement;
extend_required means at least one existing command covers a non-empty proper
subset and needs a general extension; generate_required means no listed command
covers any requirement. List every requirement exactly once across covered and
uncovered. Bind command parameters only to declared capability arguments,
constants, or runtime values. This is semantic candidate retrieval, not proof:
never claim that a command is dynamically verified. Preserve capability order.
"""


def _parameter_names(command: Mapping[str, Any]) -> set[str]:
    return {str(item["name"]) for item in command.get("parameters", [])}


def _validate_resolution(
    raw: Mapping[str, Any],
    family: Mapping[str, Any],
    inventory_by_id: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    expected_keys = {
        "capability_id",
        "route",
        "command_ids",
        "argument_bindings",
        "covered_requirements",
        "uncovered_requirements",
        "rationale",
    }
    if set(raw) != expected_keys:
        raise ValueError("resolution keys mismatch")
    capability_id = family["capability_id"]
    if raw["capability_id"] != capability_id:
        raise ValueError("capability_id mismatch")
    route = raw["route"]
    if route not in ROUTES:
        raise ValueError(f"unsupported route: {route}")
    command_ids = raw["command_ids"]
    if not isinstance(command_ids, list) or len(command_ids) != len(set(command_ids)):
        raise ValueError("command_ids must be a unique list")
    cardinality_ok = {
        "direct_candidate": len(command_ids) == 1,
        "compose_candidate": len(command_ids) >= 2,
        "extend_required": len(command_ids) >= 1,
        "generate_required": len(command_ids) == 0,
    }[route]
    if not cardinality_ok:
        raise ValueError(f"invalid command cardinality for {route}")
    for command_id in command_ids:
        if command_id not in inventory_by_id:
            raise ValueError(f"unknown command_id: {command_id}")
        if "libreoffice_writer" not in inventory_by_id[command_id]["application_scopes"]:
            raise ValueError(f"command is not Writer-applicable: {command_id}")
    requirements = capability_requirements(family["contract"])
    covered = raw["covered_requirements"]
    uncovered = raw["uncovered_requirements"]
    if not isinstance(covered, list) or not isinstance(uncovered, list):
        raise ValueError("requirement partitions must be lists")
    if len(covered) != len(set(covered)) or len(uncovered) != len(set(uncovered)):
        raise ValueError("requirement partitions contain duplicates")
    if set(covered) & set(uncovered):
        raise ValueError("covered and uncovered requirements overlap")
    if set(covered) | set(uncovered) != set(requirements):
        raise ValueError("requirements are not an exact partition")
    if route in {"direct_candidate", "compose_candidate"} and uncovered:
        raise ValueError(f"{route} cannot leave uncovered requirements")
    if route == "extend_required" and (not covered or not uncovered):
        raise ValueError("extend_required needs covered and uncovered requirements")
    if route == "generate_required" and (covered or set(uncovered) != set(requirements)):
        raise ValueError("generate_required must leave every requirement uncovered")
    capability_arguments = {
        str(item["name"]) for item in family["contract"].get("argument_schema", [])
    }
    bindings = raw["argument_bindings"]
    if not isinstance(bindings, list):
        raise ValueError("argument_bindings must be a list")
    seen_bindings: set[tuple[str, str]] = set()
    for binding in bindings:
        if not isinstance(binding, dict):
            raise ValueError("argument binding must be an object")
        command_id = binding.get("command_id")
        argument = binding.get("command_argument")
        pair = (command_id, argument)
        if pair in seen_bindings:
            raise ValueError(f"duplicate argument binding: {pair}")
        seen_bindings.add(pair)
        if command_id not in command_ids:
            raise ValueError(f"binding references unselected command: {command_id}")
        if argument not in _parameter_names(inventory_by_id[command_id]):
            raise ValueError(f"unknown command argument: {command_id}:{argument}")
        kind = binding.get("binding_kind")
        capability_argument = binding.get("capability_argument")
        constant_value = binding.get("constant_value")
        if kind == "capability_argument":
            if capability_argument not in capability_arguments or constant_value is not None:
                raise ValueError("invalid capability_argument binding")
        elif kind == "constant":
            if capability_argument is not None or constant_value is None:
                raise ValueError("invalid constant binding")
        elif kind == "runtime":
            if capability_argument is not None or constant_value is not None:
                raise ValueError("invalid runtime binding")
        else:
            raise ValueError(f"unknown binding_kind: {kind}")
    return {
        **deepcopy(dict(raw)),
        "target_contract_sha256": family["contract_sha256"],
        "static_validation": "passed",
        "qualification_status": (
            "dynamic_probe_required"
            if route in {"direct_candidate", "compose_candidate"}
            else "implementation_required"
        ),
        "verified_reuse": False,
    }


def validate_resolution_batch(
    response: Mapping[str, Any],
    families: list[dict[str, Any]],
    inventory: Mapping[str, Any],
) -> list[dict[str, Any]]:
    if set(response) != {"schema_version", "resolutions"}:
        raise ValueError("response keys mismatch")
    if response["schema_version"] != SCHEMA_VERSION:
        raise ValueError("response schema_version mismatch")
    expected = [item["capability_id"] for item in families]
    items = response["resolutions"]
    if not isinstance(items, list):
        raise ValueError("resolutions must be a list")
    actual = [item.get("capability_id") if isinstance(item, dict) else None for item in items]
    if actual != expected:
        raise ValueError(f"capability IDs/order mismatch: {actual} != {expected}")
    inventory_by_id = {item["command_id"]: item for item in inventory["commands"]}
    return [
        _validate_resolution(raw, family, inventory_by_id)
        for raw, family in zip(items, families, strict=True)
    ]


def resolve_capability_batch(
    provider: LLMProvider,
    families: list[dict[str, Any]],
    inventory: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "capabilities": [compact_capability(item) for item in families],
        "official_commands": compact_inventory_for_app(
            inventory, "libreoffice_writer"
        ),
    }
    response = provider.complete_json(
        agent_name="capability_resolution_gate",
        system_prompt=SYSTEM_PROMPT,
        user_prompt=json.dumps(payload, ensure_ascii=False, indent=2),
        output_schema=capability_resolution_schema(),
    )
    resolved = validate_resolution_batch(response, families, inventory)
    trace = {
        "schema_version": SCHEMA_VERSION,
        "input_sha256": content_key(payload),
        "capability_ids": [item["capability_id"] for item in families],
        "raw_response": response,
    }
    return resolved, trace


def summarize_resolutions(resolutions: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    records = list(resolutions)
    routes = Counter(item.get("route", "contract_rejected") for item in records)
    return {
        "capabilities": len(records),
        "by_route": dict(sorted(routes.items())),
        "dynamic_probe_required": sum(
            item.get("qualification_status") == "dynamic_probe_required"
            for item in records
        ),
        "verified_reuse": sum(bool(item.get("verified_reuse")) for item in records),
    }


def _make_batches(
    families: list[dict[str, Any]],
    inventory: Mapping[str, Any],
    *,
    maximum_families: int,
    maximum_prompt_characters: int,
) -> list[list[dict[str, Any]]]:
    compact_commands = compact_inventory_for_app(inventory, "libreoffice_writer")
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for family in families:
        proposed = [*current, family]
        payload = {
            "schema_version": SCHEMA_VERSION,
            "capabilities": [compact_capability(item) for item in proposed],
            "official_commands": compact_commands,
        }
        if current and (
            len(proposed) > maximum_families
            or len(canonical_json(payload)) > maximum_prompt_characters
        ):
            batches.append(current)
            current = [family]
        else:
            current = proposed
    if current:
        batches.append(current)
    return batches


class CapabilityResolutionBatchRunner:
    def __init__(
        self,
        *,
        provider: LLMProvider,
        provider_name: str,
        model: str,
        inventory: Mapping[str, Any],
        cache_root: Path,
        maximum_families: int = 4,
        maximum_prompt_characters: int = 90_000,
        concurrency: int = 5,
    ):
        self.provider = provider
        self.provider_name = provider_name
        self.model = model
        self.inventory = deepcopy(dict(inventory))
        self.maximum_families = maximum_families
        self.maximum_prompt_characters = maximum_prompt_characters
        self.concurrency = concurrency
        self.cache = ContentAddressedJSONCache(
            cache_root,
            "capability_resolution_v1",
            audit_log=cache_root / "cache_events.jsonl",
            identity_fields=("capability_id",),
        )
        self.prompt_sha256 = hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()
        self.schema_sha256 = content_key(capability_resolution_schema())

    def _key(self, family: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "capability_id": family["capability_id"],
            "contract_sha256": family["contract_sha256"],
            "inventory_sha256": self.inventory["inventory_sha256"],
            "prompt_sha256": self.prompt_sha256,
            "schema_sha256": self.schema_sha256,
            "provider": self.provider_name,
            "model": self.model,
        }

    def _call(
        self, families: list[dict[str, Any]], retry_mode: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        resolved, trace = resolve_capability_batch(
            self.provider, families, self.inventory
        )
        trace.update(
            {
                "recorded_at": datetime.now(timezone.utc).isoformat(),
                "retry_mode": retry_mode,
            }
        )
        for family, resolution in zip(families, resolved, strict=True):
            self.cache.store(self._key(family), resolution)
        return resolved, trace

    def _process(
        self, families: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        try:
            resolved, trace = self._call(families, "initial_batch")
            return resolved, [trace]
        except Exception as initial_error:
            traces = [
                {
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                    "retry_mode": "initial_batch",
                    "capability_ids": [item["capability_id"] for item in families],
                    "error_type": type(initial_error).__name__,
                    "error": str(initial_error),
                }
            ]
            if len(families) == 1:
                family = families[0]
                return [
                    {
                        "capability_id": family["capability_id"],
                        "route": "contract_rejected",
                        "command_ids": [],
                        "argument_bindings": [],
                        "covered_requirements": [],
                        "uncovered_requirements": capability_requirements(
                            family["contract"]
                        ),
                        "rationale": "",
                        "target_contract_sha256": family["contract_sha256"],
                        "static_validation": "failed",
                        "qualification_status": "not_applicable",
                        "verified_reuse": False,
                        "failure_reason": (
                            f"{type(initial_error).__name__}: {initial_error}"
                        ),
                    }
                ], traces
            output: list[dict[str, Any]] = []
            for family in families:
                single, single_traces = self._process([family])
                output.extend(single)
                traces.extend(single_traces)
            return output, traces

    def run(
        self, families: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        output: dict[str, dict[str, Any]] = {}
        misses: list[dict[str, Any]] = []
        cache_hits = 0
        for family in families:
            cached = self.cache.load(self._key(family))
            if cached is None:
                misses.append(family)
                continue
            output[family["capability_id"]] = {
                **cached["value"],
                "cache": "hit",
            }
            cache_hits += 1
        batches = _make_batches(
            misses,
            self.inventory,
            maximum_families=self.maximum_families,
            maximum_prompt_characters=self.maximum_prompt_characters,
        )
        traces: list[dict[str, Any]] = []
        if batches:
            with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
                futures = {
                    executor.submit(self._process, batch): index
                    for index, batch in enumerate(batches)
                }
                ordered = {
                    futures[future]: future.result()
                    for future in as_completed(futures)
                }
            for index in sorted(ordered):
                records, batch_traces = ordered[index]
                traces.extend(batch_traces)
                for record in records:
                    output[record["capability_id"]] = record
        ordered_output = [output[item["capability_id"]] for item in families]
        metrics = {
            **summarize_resolutions(ordered_output),
            "cache_hits": cache_hits,
            "cache_misses": len(misses),
            "initial_batches": len(batches),
            "provider_calls": len(traces),
            "contract_rejected": sum(
                item["route"] == "contract_rejected" for item in ordered_output
            ),
        }
        return ordered_output, traces, metrics
