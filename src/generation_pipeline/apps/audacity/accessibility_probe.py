#!/usr/bin/env python3

from __future__ import annotations

import argparse
from collections import Counter, deque
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any


PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from generation_pipeline.apps.audacity.environment_check import (
    process_exists,
    run,
    runtime_environment,
    window_ids,
    window_records,
)
def accessible_pid(accessible: Any) -> int | None:
    getter = getattr(accessible, "get_process_id", None)
    if callable(getter):
        try:
            return int(getter())
        except Exception:
            return None
    return None


def find_named(root: Any, name: str, role_contains: str | None = None) -> Any | None:
    queue = deque([root])
    while queue:
        node = queue.popleft()
        try:
            node_name = str(getattr(node, "name", "") or "")
            role = str(node.getRoleName())
        except Exception:
            continue
        if node_name == name and (not role_contains or role_contains.lower() in role.lower()):
            return node
        try:
            queue.extend(node.getChildAtIndex(index) for index in range(node.childCount))
        except Exception:
            continue
    return None


def click_accessible(node: Any) -> bool:
    try:
        actions = node.queryAction()
        for index in range(actions.nActions):
            if str(actions.getName(index)).lower() in {"click", "press", "activate"}:
                return bool(actions.doAction(index))
        return bool(actions.doAction(0)) if actions.nActions else False
    except Exception:
        return False


def dismiss_welcome(environment: dict[str, str]) -> None:
    search = run(["xdotool", "search", "--name", "Welcome to Audacity"], env=environment, timeout=5)
    for window_id in search.stdout.splitlines():
        if window_id.strip():
            run(["xdotool", "key", "--window", window_id.strip(), "Escape"], env=environment, timeout=5)
    time.sleep(0.5)


def find_audacity_application(pid: int, timeout: float) -> Any | None:
    import pyatspi

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        desktop = pyatspi.Registry.getDesktop(0)
        for index in range(desktop.childCount):
            child = desktop.getChildAtIndex(index)
            try:
                name = str(getattr(child, "name", "") or "")
            except Exception:
                continue
            child_pid = accessible_pid(child)
            if "audacity" in name.lower() and child_pid in {None, pid}:
                return child
        time.sleep(0.25)
    return None


def accessible_tree(root: Any, max_nodes: int, max_depth: int) -> list[dict[str, Any]]:
    import pyatspi

    records = []
    queue = deque([(root, 0, "0")])
    while queue and len(records) < max_nodes:
        node, depth, identity = queue.popleft()
        try:
            role = str(node.getRoleName())
        except Exception:
            role = "unknown"
        try:
            name = str(getattr(node, "name", "") or "")
        except Exception:
            name = ""
        actions = []
        try:
            interface = node.queryAction()
            actions = [
                {
                    "index": index,
                    "name": str(interface.getName(index)),
                    "description": str(interface.getDescription(index)),
                }
                for index in range(interface.nActions)
            ]
        except Exception:
            pass
        bounds = None
        try:
            extents = node.queryComponent().getExtents(pyatspi.XY_SCREEN)
            bounds = {
                "x": int(extents.x),
                "y": int(extents.y),
                "width": int(extents.width),
                "height": int(extents.height),
            }
        except Exception:
            pass
        records.append(
            {
                "node_id": identity,
                "depth": depth,
                "role": role,
                "name": name,
                "actions": actions,
                "bounds": bounds,
            }
        )
        if depth >= max_depth:
            continue
        try:
            count = int(node.childCount)
        except Exception:
            count = 0
        for index in range(count):
            try:
                queue.append((node.getChildAtIndex(index), depth + 1, f"{identity}.{index}"))
            except Exception:
                continue
    return records


def usable_window_ids(records: list[dict[str, str]]) -> list[str]:
    result = []
    for record in records:
        values = {}
        for line in record.get("geometry", "").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key] = value
        try:
            width = int(values.get("WIDTH", "0"))
            height = int(values.get("HEIGHT", "0"))
        except ValueError:
            continue
        if width >= 200 and height >= 150:
            result.append(record["id"])
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--build-root", type=Path, required=True)
    parser.add_argument("--seed-profile", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--max-nodes", type=int, default=5000)
    parser.add_argument("--max-depth", type=int, default=12)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--parent-menu", action="append", default=[])
    parser.add_argument("--open-menu-item")
    args = parser.parse_args()

    build_root = args.build_root.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)
    profile_root = output_root / "isolated-runtime"
    shutil.copytree(args.seed_profile.resolve(), profile_root)
    environment = runtime_environment(build_root=build_root, profile_root=profile_root)
    environment["NO_AT_BRIDGE"] = "0"
    modules = [value for value in environment.get("GTK_MODULES", "").split(":") if value]
    for value in ("gail", "atk-bridge"):
        if value not in modules:
            modules.append(value)
    environment["GTK_MODULES"] = ":".join(modules)
    binary = build_root / "RelWithDebInfo/bin/audacity"
    stdout_path = output_root / "audacity.stdout.log"
    stderr_path = output_root / "audacity.stderr.log"
    started = time.monotonic()
    with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open(
        "w", encoding="utf-8"
    ) as stderr:
        command = [str(binary)]
        if args.project is not None:
            command.append(str(args.project.resolve()))
        process = subprocess.Popen(command, env=environment, stdout=stdout, stderr=stderr, text=True)
        application = find_audacity_application(process.pid, 30)
        dismiss_welcome(environment)
        prelude_actions = []
        if application is not None and args.open_menu_item:
            for name in args.parent_menu:
                node = find_named(application, name, "menu")
                prelude_actions.append({"name": name, "passed": click_accessible(node) if node is not None else False})
                time.sleep(0.2)
            node = find_named(application, args.open_menu_item, "menu item")
            prelude_actions.append(
                {
                    "name": args.open_menu_item,
                    "passed": click_accessible(node) if node is not None else False,
                }
            )
            time.sleep(1.0)
        records = (
            accessible_tree(application, args.max_nodes, args.max_depth)
            if application is not None
            else []
        )
        ids = window_ids(process.pid, environment)
        windows = window_records(ids, environment)
        gui_input_sent = False
        for window_id in usable_window_ids(windows):
            try:
                run(
                    ["xdotool", "windowactivate", "--sync", window_id],
                    env=environment,
                    timeout=3,
                )
            except subprocess.TimeoutExpired:
                pass
            try:
                key = run(
                    ["xdotool", "key", "--window", window_id, "ctrl+q"],
                    env=environment,
                    timeout=5,
                )
                gui_input_sent = gui_input_sent or key.returncode == 0
            except subprocess.TimeoutExpired:
                continue
        try:
            returncode = process.wait(timeout=20)
            fallback = None
        except subprocess.TimeoutExpired:
            process.terminate()
            fallback = "sigterm"
            returncode = process.wait(timeout=5)
    roles = Counter(item["role"] for item in records)
    actionable = [item for item in records if item["actions"]]
    named = [item for item in records if item["name"]]
    bounded = [
        item
        for item in records
        if item["bounds"]
        and item["bounds"]["width"] > 0
        and item["bounds"]["height"] > 0
    ]
    result = {
        "schema_version": 1,
        "step": "audacity_qualification_accessibility_probe",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "build_root": str(build_root),
        "profile_root": str(profile_root),
        "driver": "external PyAT-SPI discovery plus xdotool GUI input",
        "application_found": application is not None,
        "accessible_node_count": len(records),
        "named_node_count": len(named),
        "actionable_node_count": len(actionable),
        "bounded_node_count": len(bounded),
        "role_counts": dict(sorted(roles.items())),
        "nodes": records,
        "prelude_actions": prelude_actions,
        "windows": windows,
        "real_gui_input_sent": gui_input_sent,
        "returncode": returncode,
        "fallback_cleanup": fallback,
        "process_remaining": process_exists(process.pid),
        "duration_seconds": round(time.monotonic() - started, 3),
    }
    menu_count = sum(
        count
        for role, count in roles.items()
        if "menu" in role.lower()
    )
    checks = {
        "application_accessible": application is not None,
        "nontrivial_tree": len(records) >= 20,
        "menus_exposed": menu_count > 0,
        "actions_exposed": len(actionable) > 0,
        "bounds_exposed": len(bounded) > 0,
        "real_gui_input_sent": gui_input_sent,
        "normal_shutdown": returncode == 0 and fallback is None,
        "no_residual_process": not result["process_remaining"],
    }
    result["checks"] = checks
    result["passed"] = all(checks.values())
    (output_root / "ACCESSIBILITY_PROBE.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "passed": result["passed"],
                "checks": checks,
                "counts": {
                    "nodes": len(records),
                    "named": len(named),
                    "actionable": len(actionable),
                    "bounded": len(bounded),
                    "menus": menu_count,
                },
            },
            indent=2,
            sort_keys=True,
        )
    )
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
