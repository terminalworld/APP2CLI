from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Any

try:
    from writer_harness.gui.ui_window_identity import (
        public_window_identity,
    )
except ModuleNotFoundError:
    from ui_window_identity import public_window_identity


JOURNAL_NAME = "control_action_journal.jsonl"
WINDOW_REGISTRY_NAME = "control_window_registry.json"


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {
            str(key): _json_value(item) for key, item in value.items()
        }
    return repr(value)


def _property_values(values: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for value in values or ():
        name = getattr(value, "Name", None)
        if isinstance(name, str):
            result[name] = _json_value(getattr(value, "Value", None))
    return result


def _public_state(target: Any) -> dict[str, Any] | None:
    try:
        values = target.getState()
    except Exception:
        return None
    return _property_values(values)


def _unwrap(value: Any) -> Any:
    if isinstance(value, UIObjectJournalProxy):
        return value._target
    if isinstance(value, tuple):
        return tuple(_unwrap(item) for item in value)
    if isinstance(value, list):
        return [_unwrap(item) for item in value]
    return value


class ActionJournal:
    def __init__(self, output_dir: Path):
        self.path = output_dir / JOURNAL_NAME
        self.window_registry_path = output_dir / WINDOW_REGISTRY_NAME
        self._lock = threading.Lock()
        self._next_id = 0
        self._next_window_id = 0
        self._window_records: list[dict[str, Any]] = []

    def next_id(self) -> int:
        with self._lock:
            value = self._next_id
            self._next_id += 1
            return value

    def write(self, record: dict[str, Any]) -> None:
        value = {
            "schema_version": 1,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            **record,
        }
        with self._lock:
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(value, ensure_ascii=False, sort_keys=True)
                    + "\n"
                )

    def register_window(self, target: Any) -> str:
        identity = public_window_identity(target)
        with self._lock:
            token = f"window:{self._next_window_id:04d}"
            self._next_window_id += 1
            self._window_records.append(
                {"token": token, "identity": identity}
            )
            self.window_registry_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "windows": self._window_records,
                    },
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
        return token


class UIObjectJournalProxy:
    def __init__(
        self,
        target: Any,
        journal: ActionJournal,
        path: str,
        contract_registry: Any = None,
    ):
        self._target = target
        self._journal = journal
        self._path = path
        self._contract_registry = contract_registry

    def getChild(self, name: str) -> "UIObjectJournalProxy":
        return UIObjectJournalProxy(
            self._target.getChild(name),
            self._journal,
            f"{self._path}/{name}",
            self._contract_registry,
        )

    def pin_window_root(self) -> "UIObjectJournalProxy":
        return UIObjectJournalProxy(
            self._target,
            self._journal,
            self._journal.register_window(self._target),
            self._contract_registry,
        )

    def getChildren(self) -> Any:
        return self._target.getChildren()

    def getState(self) -> Any:
        return self._target.getState()

    def equals(self, other: Any) -> bool:
        return bool(self._target.equals(_unwrap(other)))

    def executeAction(self, action: str, parameters: Any) -> Any:
        inspect_state = action != "CLICK"
        action_id = self._journal.next_id()
        normalized = _property_values(parameters)
        pre_state = _public_state(self._target) if inspect_state else None
        self._journal.write(
            {
                "action_id": action_id,
                "stage": "started",
                "control_path": self._path,
                "action": action,
                "parameters": normalized,
                "pre_state": pre_state,
            }
        )
        try:
            invoke = lambda: self._target.executeAction(action, parameters)
            if self._contract_registry is None:
                value = invoke()
            else:
                value = self._contract_registry.execute(
                    control_path=self._path,
                    action=action,
                    parameters=normalized,
                    invoke=invoke,
                    control_state=lambda: _public_state(self._target),
                )
        except BaseException as error:
            self._journal.write(
                {
                    "action_id": action_id,
                    "stage": "raised",
                    "control_path": self._path,
                    "action": action,
                    "parameters": normalized,
                    "error": f"{type(error).__name__}: {error}",
                    "post_state": None,
                    "post_state_inspected": False,
                }
            )
            raise
        self._journal.write(
            {
                "action_id": action_id,
                "stage": "returned",
                "control_path": self._path,
                "action": action,
                "parameters": normalized,
                "return_value": _json_value(value),
                "post_state": None,
                "post_state_inspected": False,
            }
        )
        return value

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._target, name)
        if not callable(attribute):
            return attribute

        def forwarded(*args: Any, **kwargs: Any) -> Any:
            return attribute(
                *(_unwrap(arg) for arg in args),
                **{key: _unwrap(value) for key, value in kwargs.items()},
            )

        return forwarded


class UITestServiceJournalProxy:
    def __init__(
        self,
        target: Any,
        journal: ActionJournal,
        contract_registry: Any = None,
    ):
        self._target = target
        self._journal = journal
        self._contract_registry = contract_registry

    def getTopFocusWindow(self) -> UIObjectJournalProxy:
        target = self._target.getTopFocusWindow()
        root = "top"
        try:
            floating = self._target.getFloatWindow()
            if bool(target.equals(floating)):
                root = "float"
        except Exception:
            pass
        return UIObjectJournalProxy(
            target,
            self._journal,
            root,
            self._contract_registry,
        )

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._target, name)
        if not callable(attribute):
            return attribute

        def forwarded(*args: Any, **kwargs: Any) -> Any:
            return attribute(
                *(_unwrap(arg) for arg in args),
                **{key: _unwrap(value) for key, value in kwargs.items()},
            )

        return forwarded


def install_control_action_journal(case_class: type) -> None:
    original_setup = case_class.setUp

    def setUp(instance: Any) -> None:
        original_setup(instance)
        output_dir = Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"])
        journal = ActionJournal(output_dir)
        contract_registry = None
        if os.environ.get("GUI_CLI_CONTROL_ACTION_CONTRACTS") == "1":
            from control_action_contracts import ControlActionContractRegistry

            contract_registry = ControlActionContractRegistry(
                instance.xContext,
                output_dir,
                opts=instance.opts,
                timeout_seconds=float(
                    os.environ.get(
                        "GUI_CLI_CONTROL_ACTION_CONTRACT_TIMEOUT_SECONDS",
                        "5",
                    )
                ),
            )
        proxy = UITestServiceJournalProxy(
            instance.xUITest,
            journal,
            contract_registry,
        )
        instance.xUITest = proxy
        instance.ui_test._xUITest = proxy

    case_class.setUp = setUp
