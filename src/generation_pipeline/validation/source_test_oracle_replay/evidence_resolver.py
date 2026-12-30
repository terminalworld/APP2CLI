from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Mapping

from generation_pipeline.validation.source_test_oracle_replay.contracts import (
    ResolvedSTORInput,
    STORContractError,
    validate_fixed_request,
)


def _is_macos_dataless(path: Path) -> bool:
    if sys.platform != "darwin":
        return False
    flags = subprocess.run(
        ("stat", "-f", "%Sf", str(path)),
        text=True,
        capture_output=True,
        check=False,
    )
    return bool(
        flags.returncode == 0
        and "dataless" in flags.stdout.strip().split(",")
    )


def _method_node(source: str, symbol: str) -> ast.FunctionDef:
    parts = symbol.split(".")
    if len(parts) != 2:
        raise STORContractError(f"unsupported source symbol: {symbol}")
    class_name, method_name = parts
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            for child in node.body:
                if isinstance(child, ast.FunctionDef) and child.name == method_name:
                    return child
    raise STORContractError(f"source method not found: {symbol}")


def source_method_text(path: Path, symbol: str) -> str:
    source = path.read_text(encoding="utf-8")
    node = _method_node(source, symbol)
    lines = source.splitlines(keepends=True)
    return "".join(lines[node.lineno - 1 : node.end_lineno])


def source_method_sha256(path: Path, symbol: str) -> str:
    return hashlib.sha256(
        source_method_text(path, symbol).encode("utf-8")
    ).hexdigest()


def load_generated_cli_inputs(path: Path) -> dict[str, Any]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name) or target.id != "INPUTS":
            continue
        call = node.value
        if (
            not isinstance(call, ast.Call)
            or not isinstance(call.func, ast.Attribute)
            or not isinstance(call.func.value, ast.Name)
            or call.func.value.id != "json"
            or call.func.attr != "loads"
            or len(call.args) != 1
        ):
            break
        encoded = ast.literal_eval(call.args[0])
        value = json.loads(encoded)
        if not isinstance(value, dict):
            raise STORContractError("generated CLI INPUTS must be an object")
        return value
    raise STORContractError(f"generated CLI test has no fixed INPUTS: {path}")


def resolve_source_path(
    *, project_root: Path, repo_relpath: str
) -> tuple[Path, str]:
    candidates = (
        (project_root / "third_party/LibreOffice-core" / repo_relpath, "current"),
    )
    for path, provenance in candidates:
        try:
            if path.is_file():
                if _is_macos_dataless(path):
                    continue
                path.read_bytes()
                return path, provenance
        except OSError:
            continue
    raise STORContractError("dataless_no_verified_copy")


def resolve_cohort_intent(
    *,
    project_root: Path,
    case: Mapping[str, Any],
    intent_index: int = 0,
) -> ResolvedSTORInput:
    intents = case.get("intents")
    if not isinstance(intents, list) or not 0 <= intent_index < len(intents):
        raise STORContractError("cohort case has no requested intent")
    item = intents[intent_index]
    if not isinstance(item, Mapping):
        raise STORContractError("cohort intent must be an object")
    evidence = item.get("evidence")
    if not isinstance(evidence, Mapping):
        raise STORContractError("cohort intent has no evidence object")
    relative_cli = evidence.get("migrated_cli_test")
    if not isinstance(relative_cli, str) or not relative_cli:
        raise STORContractError("fixed_request_missing")
    cli_path = project_root / relative_cli
    if _is_macos_dataless(cli_path):
        raise STORContractError("dataless_no_verified_copy")
    try:
        inputs = load_generated_cli_inputs(cli_path)
    except OSError as error:
        raise STORContractError("dataless_no_verified_copy") from error
    request = inputs.get("approved_request")
    cli_test = inputs.get("cli_test")
    task_spec = inputs.get("task_spec")
    intent = inputs.get("intent")
    if not all(
        isinstance(value, Mapping)
        for value in (request, cli_test, task_spec, intent)
    ):
        raise STORContractError("fixed CLI inputs are incomplete")
    setup = cli_test.get("setup")
    seed = setup.get("seed") if isinstance(setup, Mapping) else None
    if not isinstance(seed, Mapping):
        raise STORContractError("fixed CLI test omitted seed")
    validate_fixed_request(request)
    if intent.get("intent_id") != item.get("intent_id"):
        raise STORContractError("fixed intent identity mismatch")
    if request.get("capability") != item.get("capability"):
        raise STORContractError("fixed capability identity mismatch")
    repo_relpaths = case.get("source_repo_relpaths")
    symbols = case.get("source_test_symbols")
    if (
        not isinstance(repo_relpaths, list)
        or len(repo_relpaths) != 1
        or not isinstance(symbols, list)
        or len(symbols) != 1
    ):
        raise STORContractError("source identity is not unique")
    source_path, provenance = resolve_source_path(
        project_root=project_root, repo_relpath=str(repo_relpaths[0])
    )
    source_symbol = str(symbols[0])
    digest = source_method_sha256(source_path, source_symbol)
    return ResolvedSTORInput(
        module=str(case["module"]),
        app=str(item["app"]),
        source_id=str(case["source_id"]),
        intent_id=str(item["intent_id"]),
        source_path=source_path,
        source_symbol=source_symbol,
        source_method_sha256=digest,
        fixed_cli_test_path=cli_path,
        approved_request=dict(request),
        seed=dict(seed),
        task_spec=dict(task_spec),
        intent=dict(intent),
        provenance=provenance,
    )


__all__ = [
    "load_generated_cli_inputs",
    "resolve_cohort_intent",
    "resolve_source_path",
    "source_method_sha256",
    "source_method_text",
]
