from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any

try:
    from writer_harness.gui.ui_window_identity import (
        public_window_identity,
        public_window_identity_matches,
    )
except ModuleNotFoundError:
    from ui_window_identity import (
        public_window_identity,
        public_window_identity_matches,
    )


WINDOW_REGISTRY_NAME = "control_window_registry.json"
WINDOW_TOKEN = re.compile(r"window:[0-9]{4,}")


class DisposableUnoBridge:
    def __init__(
        self,
        *,
        connection: Any,
        bridge: Any,
        context: Any,
        ui_test: Any,
    ):
        self.connection = connection
        self.bridge = bridge
        self.context = context
        self.ui_test = ui_test
        self.disposed = False

    @classmethod
    def connect(cls, connection_description: str) -> "DisposableUnoBridge":
        if not connection_description.startswith("pipe,name="):
            raise RuntimeError(
                "disposable UI action bridge requires a frozen pipe"
            )
        import uno

        local_context = uno.getComponentContext()
        manager = local_context.ServiceManager
        connector = manager.createInstanceWithContext(
            "com.sun.star.connection.Connector",
            local_context,
        )
        connection = connector.connect(connection_description)
        bridge_factory = manager.createInstanceWithContext(
            "com.sun.star.bridge.BridgeFactory",
            local_context,
        )
        bridge = bridge_factory.createBridge(
            "",
            "urp",
            connection,
            None,
        )
        context = bridge.getInstance("StarOffice.ComponentContext")
        ui_test = context.ServiceManager.createInstanceWithContext(
            "org.libreoffice.uitest.UITest",
            context,
        )
        return cls(
            connection=connection,
            bridge=bridge,
            context=context,
            ui_test=ui_test,
        )

    def target(self, control_path: str) -> Any:
        parts = control_path.split("/")
        if not parts or any(not part for part in parts):
            raise RuntimeError("unsupported disposable UI control path")
        root = parts[0]
        if root == "top":
            target = self.ui_test.getTopFocusWindow()
        elif root == "float":
            target = self.ui_test.getFloatWindow()
        elif WINDOW_TOKEN.fullmatch(root):
            target = self._registered_window(root, parts[1:])
        else:
            raise RuntimeError("unsupported disposable UI control path")
        for child in parts[1:]:
            target = target.getChild(child)
        return target

    def _registered_window(self, token: str, child_path: list[str]) -> Any:
        output = os.environ.get("GUI_CLI_ACTION_OUTPUT_DIR")
        if not output:
            raise RuntimeError("registered UI window requires action output directory")
        registry_path = Path(output) / WINDOW_REGISTRY_NAME
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        records = [
            item
            for item in registry.get("windows", [])
            if item.get("token") == token
        ]
        if len(records) != 1:
            raise RuntimeError(f"registered UI window token is not unique: {token}")
        expected = records[0].get("identity")
        toolkit = self.context.ServiceManager.createInstanceWithContext(
            "com.sun.star.awt.Toolkit", self.context
        )
        identity_candidates = []
        path_candidates = []
        diagnostics = []
        for index in range(int(toolkit.getTopWindowCount())):
            try:
                candidate = self.ui_test.getWindow(toolkit.getTopWindow(index))
                observed = public_window_identity(candidate)
                identity_matches = public_window_identity_matches(
                    expected, observed
                )
                path_resolves = True
                descendant = candidate
                try:
                    for child in child_path:
                        descendant = descendant.getChild(child)
                except Exception:
                    path_resolves = False
                diagnostics.append(
                    {
                        "index": index,
                        "identity": observed,
                        "identity_matches": identity_matches,
                        "target_path_resolves": path_resolves,
                    }
                )
                if path_resolves:
                    path_candidates.append(candidate)
                    if identity_matches:
                        identity_candidates.append(candidate)
            except Exception as error:
                diagnostics.append(
                    {
                        "index": index,
                        "error": f"{type(error).__name__}: {error}",
                    }
                )
        candidates = identity_candidates
        resolution_basis = "identity_and_target_path"
        if not candidates and len(path_candidates) == 1:
            candidates = path_candidates
            resolution_basis = "unique_target_path"
        (Path(output) / "control_window_resolution.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "token": token,
                    "expected": expected,
                    "target_child_path": child_path,
                    "candidates": diagnostics,
                    "matches": len(candidates),
                    "resolution_basis": resolution_basis,
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        if len(candidates) != 1:
            raise RuntimeError(
                f"registered UI window did not resolve uniquely: {token} "
                f"({len(candidates)} matches)"
            )
        return candidates[0]

    def dispose(self) -> None:
        if self.disposed:
            return
        self.disposed = True
        errors: list[BaseException] = []
        close = getattr(self.connection, "close", None)
        if callable(close):
            try:
                close()
            except BaseException as error:
                errors.append(error)
        try:
            self.bridge.dispose()
        except BaseException as error:
            errors.append(error)
        if errors:
            first = errors[0]
            raise RuntimeError(
                "failed to dispose the owned UNO connection and bridge: "
                f"{type(first).__name__}: {first}"
            ) from first
