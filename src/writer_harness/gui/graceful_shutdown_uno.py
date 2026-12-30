#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pipe-name", required=True)
    args = parser.parse_args()

    import uno

    local_context = uno.getComponentContext()
    resolver = local_context.ServiceManager.createInstanceWithContext(
        "com.sun.star.bridge.UnoUrlResolver", local_context
    )
    remote_context = resolver.resolve(
        f"uno:pipe,name={args.pipe_name};urp;StarOffice.ComponentContext"
    )
    desktop = remote_context.ServiceManager.createInstanceWithContext(
        "com.sun.star.frame.Desktop", remote_context
    )
    terminated = bool(desktop.terminate())
    print(json.dumps({"terminated": terminated}, sort_keys=True))
    if not terminated:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
