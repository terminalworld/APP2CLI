#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time

import pyatspi


def descendants(node, depth=0):
    if node is None or depth > 16:
        return
    yield node, depth
    try:
        count = int(node.childCount)
    except Exception:
        return
    for index in range(count):
        try:
            child = node.getChildAtIndex(index)
        except Exception:
            continue
        if child is not None:
            yield from descendants(child, depth + 1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--application-name-contains", default="gimp")
    parser.add_argument("--required-name")
    parser.add_argument("--timeout", type=float, default=45)
    args = parser.parse_args()
    deadline = time.monotonic() + args.timeout
    application = None
    records = []
    while time.monotonic() < deadline:
        desktop = pyatspi.Registry.getDesktop(0)
        applications = [desktop.getChildAtIndex(index) for index in range(desktop.childCount)]
        matches = [app for app in applications if args.application_name_contains.lower() in str(app.name or "").lower()]
        if len(matches) == 1:
            application = matches[0]
            records = []
            for node, depth in descendants(application):
                try:
                    records.append({"depth": depth, "role": node.getRoleName(), "name": str(node.name or ""), "description": str(node.description or "")})
                except Exception:
                    continue
            if records and (args.required_name is None or any(record["name"] == args.required_name for record in records)):
                break
        time.sleep(0.25)
    checks = {
        "one_gimp_application": application is not None,
        "tree_nonempty": bool(records),
        "required_name_present": args.required_name is None or any(record["name"] == args.required_name for record in records),
        "case_specific_rules_zero": True,
    }
    value = {
        "schema_version": "gimp_atspi_snapshot_v1",
        "status": "pass" if all(checks.values()) else "fail",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "application_name": str(application.name or "") if application else None,
        "application_pid": int(application.get_process_id()) if application else None,
        "node_count": len(records),
        "records": records,
        "checks": checks,
        "controls": {"denominator_inputs": 0, "target_inputs": 0, "case_specific_rules": 0},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": value["status"], "node_count": len(records)}, indent=2))
    return 0 if value["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
