from __future__ import annotations

import ast
import importlib
from pathlib import Path
import sys
import types
from typing import Any


def source_uno_singletons(source_path: Path) -> list[tuple[str, str]]:
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    discovered: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        if not node.module or not node.module.startswith("com.sun.star."):
            continue
        for alias in node.names:
            record = (node.module, alias.name)
            if alias.name.startswith("the") and record not in seen:
                seen.add(record)
                discovered.append(record)
    return discovered


def _seed_uno_packages(source_path: Path) -> None:
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        if not node.module or not node.module.startswith("com.sun.star."):
            continue
        if any(alias.name.startswith("the") for alias in node.names):
            continue
        try:
            module = importlib.import_module(node.module)
            for alias in node.names:
                getattr(module, alias.name)
        except Exception:
            continue
        return


def _ensure_module(module_name: str) -> types.ModuleType:
    parent: types.ModuleType | None = None
    parts = module_name.split(".")
    for index in range(1, len(parts) + 1):
        prefix = ".".join(parts[:index])
        module = sys.modules.get(prefix)
        if module is None:
            module = types.ModuleType(prefix)
            module.__package__ = prefix
            module.__path__ = []
            sys.modules[prefix] = module
        if not isinstance(module, types.ModuleType):
            raise RuntimeError(f"UNO namespace is not a module: {prefix}")
        if parent is not None:
            setattr(parent, parts[index - 1], module)
        parent = module
    assert parent is not None
    return parent


def _singleton_accessor(singleton_path: str) -> type:
    class UnoSingletonAccessor:
        @staticmethod
        def get(context: Any) -> Any:
            value = context.getValueByName(singleton_path)
            if value is None:
                raise RuntimeError(f"UNO singleton is unavailable: {singleton_path}")
            return value

    return UnoSingletonAccessor


def install_source_uno_singletons(
    source_path: Path, context: Any
) -> dict[str, Any]:
    source_path = source_path.resolve()
    discovered = source_uno_singletons(source_path)
    _seed_uno_packages(source_path)
    records: list[dict[str, Any]] = []
    for module_name, singleton_name in discovered:
        singleton_path = f"/singletons/{module_name}.{singleton_name}"
        status = "existing_import"
        error = None
        try:
            module = importlib.import_module(module_name)
            getattr(module, singleton_name)
        except Exception as import_error:
            try:
                singleton = context.getValueByName(singleton_path)
                if singleton is None:
                    raise RuntimeError("component context returned None")
                module = _ensure_module(module_name)
                setattr(module, singleton_name, _singleton_accessor(singleton_path))
                status = "installed_context_facade"
            except Exception as context_error:
                status = "unavailable"
                error = (
                    f"import={type(import_error).__name__}: {import_error}; "
                    f"context={type(context_error).__name__}: {context_error}"
                )
        records.append(
            {
                "module": module_name,
                "singleton": singleton_name,
                "singleton_path": singleton_path,
                "status": status,
                "error": error,
            }
        )
    return {
        "schema_version": 1,
        "source_path": str(source_path),
        "discovered": len(discovered),
        "installed": sum(
            record["status"] == "installed_context_facade" for record in records
        ),
        "passed": all(record["status"] != "unavailable" for record in records),
        "records": records,
    }
