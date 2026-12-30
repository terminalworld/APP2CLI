#!/usr/bin/env python3

from __future__ import annotations

import argparse
import time

import pyatspi


def descendants(node, depth=0):
    if node is None or depth > 16:
        return
    yield node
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


def has_ancestor(node, role, name):
    current = node
    for _ in range(20):
        try:
            current = current.parent
            if current is None:
                return False
            if current.getRoleName() == role and str(current.name or "") == name:
                return True
        except Exception:
            return False
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--application-name-contains", default="gimp")
    parser.add_argument("--role", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--description")
    parser.add_argument("--ancestor-role")
    parser.add_argument("--ancestor-name")
    parser.add_argument("--allow-disconnect-success", action="store_true")
    parser.add_argument("--timeout", type=float, default=30)
    args = parser.parse_args()
    if (args.ancestor_role is None) != (args.ancestor_name is None):
        raise ValueError("ancestor role and name must be provided together")
    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        matches = []
        desktop = pyatspi.Registry.getDesktop(0)
        for app_index in range(desktop.childCount):
            app = desktop.getChildAtIndex(app_index)
            try:
                if args.application_name_contains.lower() not in str(app.name or "").lower():
                    continue
            except Exception:
                continue
            for node in descendants(app):
                try:
                    if node.getRoleName() != args.role or str(node.name or "") != args.name:
                        continue
                    if args.description is not None and str(node.description or "") != args.description:
                        continue
                    if args.ancestor_role and not has_ancestor(node, args.ancestor_role, args.ancestor_name):
                        continue
                    matches.append(node)
                except Exception:
                    continue
        if len(matches) > 1:
            raise RuntimeError(f"GIMP AT-SPI selector resolved more than once: {args.role}:{args.name}")
        if len(matches) == 1:
            interface = matches[0].queryAction()
            names = [str(interface.getName(index)) for index in range(interface.nActions)]
            preferred = [index for index, name in enumerate(names) if name.lower() in {"click", "press", "activate"}]
            selected = preferred[0] if preferred else 0
            try:
                interface.doAction(selected)
            except Exception as error:
                if not (args.allow_disconnect_success and "disconnect" in str(error).lower()):
                    raise
            print(f"{args.role}:{args.name}:{names[selected]}")
            return 0
        time.sleep(0.25)
    raise TimeoutError(f"GIMP AT-SPI selector not found: {args.role}:{args.name}")


if __name__ == "__main__":
    raise SystemExit(main())
