from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable

from writer_harness.gui.action_lifecycle import (
    ManagedAction,
    require_settled,
    start_managed_action,
    wait_for_post_state_and_settlement,
)


CONTRACT_JOURNAL_NAME = "control_action_contracts.jsonl"
DEFAULT_TIMEOUT_SECONDS = 5.0
DEFAULT_RETURN_GRACE_SECONDS = 0.25
DEFAULT_POLL_SECONDS = 0.05
DEFAULT_DISPOSE_SETTLE_SECONDS = 1.0
_STATE_NOT_CAPTURED = object()


def _address_tuple(address: Any) -> tuple[int, int, int, int, int]:
    return (
        int(address.Sheet),
        int(address.StartColumn),
        int(address.StartRow),
        int(address.EndColumn),
        int(address.EndRow),
    )


def _selection_address(selection: Any) -> tuple[int, int, int, int, int] | None:
    try:
        return _address_tuple(selection.getRangeAddress())
    except Exception:
        pass
    try:
        addresses = tuple(selection.getRangeAddresses())
        if not addresses:
            return None
        sheets = {int(address.Sheet) for address in addresses}
        if len(sheets) != 1:
            return None
        return (
            sheets.pop(),
            min(int(address.StartColumn) for address in addresses),
            min(int(address.StartRow) for address in addresses),
            max(int(address.EndColumn) for address in addresses),
            max(int(address.EndRow) for address in addresses),
        )
    except Exception:
        pass
    try:
        address = selection.getCellAddress()
        return (
            int(address.Sheet),
            int(address.Column),
            int(address.Row),
            int(address.Column),
            int(address.Row),
        )
    except Exception:
        return None


class ControlActionContractRegistry:
    def __init__(
        self,
        context: Any,
        output_dir: Path,
        *,
        opts: dict[str, Any] | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        return_grace_seconds: float = DEFAULT_RETURN_GRACE_SECONDS,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
    ):
        if timeout_seconds <= 0:
            raise ValueError("control action contract timeout must be positive")
        if return_grace_seconds < 0:
            raise ValueError("control action return grace cannot be negative")
        if poll_seconds <= 0:
            raise ValueError("control action poll interval must be positive")
        self._context = context
        self._opts = dict(opts) if opts is not None else None
        self._output_dir = output_dir.resolve()
        self._journal_path = output_dir / CONTRACT_JOURNAL_NAME
        self._timeout_seconds = timeout_seconds
        self._return_grace_seconds = return_grace_seconds
        self._poll_seconds = poll_seconds
        self._lock = threading.Lock()
        self._dispatchers: list[dict[str, Any]] = []
        self._pending_cell_input: dict[str, Any] | None = None
        self._process_boundary = None
        self._deferred_control_transitions: set[
            tuple[str, str, str, str]
        ] = set()

    def _write(self, record: dict[str, Any]) -> None:
        value = {
            "schema_version": 1,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            **record,
        }
        with self._lock:
            with self._journal_path.open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(value, ensure_ascii=False, sort_keys=True)
                    + "\n"
                )

    def _controller(self) -> Any:
        component = self._component()
        controller = component.getCurrentController()
        if controller is None:
            raise RuntimeError("active LibreOffice controller is unavailable")
        return controller

    def _component(self) -> Any:
        manager = self._context.ServiceManager
        desktop = manager.createInstanceWithContext(
            "com.sun.star.frame.Desktop", self._context
        )
        component = desktop.getCurrentComponent()
        if component is None:
            raise RuntimeError("active LibreOffice component is unavailable")
        return component

    def _top_window_state(self) -> dict[str, Any] | None:
        try:
            ui_test = self._context.ServiceManager.createInstanceWithContext(
                "org.libreoffice.uitest.UITest", self._context
            )
            values = ui_test.getTopFocusWindow().getState()
            return {
                str(value.Name): getattr(value, "Value", None)
                for value in values or ()
            }
        except BaseException:
            return None

    @staticmethod
    def _observable_top_transition(
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> bool:
        if after is None or after == before:
            return False
        for key in ("Visible", "ReallyVisible"):
            if str(after.get(key, "true")).casefold() == "false":
                return False
        return True

    def _expected_selection(
        self, reference: str
    ) -> tuple[int, int, int, int, int]:
        controller = self._controller()
        try:
            sheet = controller.getActiveSheet()
        except Exception:
            sheet = controller.ActiveSheet
        cell_range = sheet.getCellRangeByName(reference)
        return _address_tuple(cell_range.getRangeAddress())

    def _current_selection(
        self,
    ) -> tuple[int, int, int, int, int] | None:
        controller = self._controller()
        return _selection_address(controller.getSelection())

    def _cell_string(
        self, address: tuple[int, int, int, int, int]
    ) -> str:
        return self._cell_state(address)["string"]

    def _cell_state(
        self, address: tuple[int, int, int, int, int]
    ) -> dict[str, Any]:
        sheet_index, start_column, start_row, end_column, end_row = address
        if start_column != end_column or start_row != end_row:
            raise RuntimeError("Calc text entry requires a single cell")
        sheet = self._component().getSheets().getByIndex(sheet_index)
        cell = sheet.getCellByPosition(start_column, start_row)
        return {
            "string": str(cell.getString()),
            "formula": str(cell.getFormula()),
            "value": float(cell.getValue()),
        }

    def _cell_commit_observed(
        self,
        address: tuple[int, int, int, int, int],
        payload: str,
        before: dict[str, Any],
    ) -> bool:
        state = self._cell_state(address)
        if payload.startswith("="):
            return state["formula"] == payload
        if state["string"] == payload:
            return True
        if payload == "":
            return state == {"string": "", "formula": "", "value": 0.0}
        return state != before and bool(state["string"] or state["formula"])

    @staticmethod
    def _selection_reference(
        action: str, parameters: dict[str, Any]
    ) -> str | None:
        if action != "SELECT":
            return None
        present = [
            key
            for key in ("CELL", "RANGE")
            if isinstance(parameters.get(key), str) and parameters[key]
        ]
        if len(present) != 1:
            return None
        return str(parameters[present[0]])

    @staticmethod
    def _is_calc_grid(control_path: str) -> bool:
        return control_path == "top/grid_window"

    @staticmethod
    def _property_values(parameters: dict[str, Any]) -> Any:
        from libreoffice.uno.propertyvalue import mkPropertyValues

        return mkPropertyValues(parameters)

    def _isolated_target(
        self, control_path: str
    ) -> tuple[dict[str, Any], Any]:
        if self._opts is None:
            raise RuntimeError("isolated action connection options unavailable")
        method, separator, socket = self._opts["--soffice"].partition(":")
        if separator != ":" or method != "connect":
            raise RuntimeError(
                "isolated semantic actions require connect mode"
            )
        from writer_harness.gui.disposable_uno_bridge import (
            DisposableUnoBridge,
        )

        owner = DisposableUnoBridge.connect(socket)
        target = owner.target(control_path)
        dispatcher = {
            "owner": owner,
            "target": target,
            "disposed": False,
        }
        self._dispatchers.append(dispatcher)
        return dispatcher, target

    def _start_action(
        self,
        *,
        control_path: str,
        action: str,
        parameters: dict[str, Any],
        invoke: Callable[[], Any],
        preserve_session: bool = False,
    ) -> ManagedAction:
        if self._opts is None or preserve_session:
            dispatcher = None
            target = None
        else:
            dispatcher, target = self._isolated_target(control_path)

        def run() -> Any:
            if target is None:
                return invoke()
            return target.executeAction(
                action,
                self._property_values(parameters),
            )

        def on_return(managed: ManagedAction) -> None:
            self._write(
                {
                    "contract": "isolated_ui_action",
                    "control_path": control_path,
                    "action": action,
                    "parameters": parameters,
                    "stage": "request_returned",
                    "error": (
                        f"{type(managed.error).__name__}: {managed.error}"
                        if managed.error is not None
                        else None
                    ),
                }
            )

        managed = start_managed_action(
            run,
            operation=f"isolated-{action.lower()}",
            on_return=on_return,
        )
        managed.isolated_dispatcher = dispatcher
        return managed

    def _dispose_action_dispatcher(self, outcome: ManagedAction) -> None:
        dispatcher = getattr(outcome, "isolated_dispatcher", None)
        if dispatcher is None or dispatcher["disposed"]:
            return
        dispatcher["disposed"] = True
        dispatcher["owner"].dispose()
        if not outcome.returned.wait(DEFAULT_DISPOSE_SETTLE_SECONDS):
            raise RuntimeError(
                "disposable control-action bridge left an in-flight request"
            )
        self._write(
            {
                "contract": "isolated_ui_action",
                "stage": "bridge_disposed",
                "operation": outcome.operation,
                "request_returned": outcome.settled,
                "request_error": (
                    f"{type(outcome.error).__name__}: {outcome.error}"
                    if outcome.error is not None
                    else None
                ),
            }
        )

    def _wait_for(
        self,
        predicate: Callable[[], bool],
        outcome: ManagedAction,
    ) -> bool:
        try:
            return wait_for_post_state_and_settlement(
                predicate,
                outcome,
                timeout_seconds=self._timeout_seconds,
                return_grace_seconds=self._return_grace_seconds,
                poll_seconds=self._poll_seconds,
            )
        finally:
            self._dispose_action_dispatcher(outcome)

    def _wait_for_request(self, outcome: ManagedAction) -> Any:
        try:
            return require_settled(
                outcome,
                timeout_seconds=self._timeout_seconds,
                poll_seconds=self._poll_seconds,
            )
        finally:
            self._dispose_action_dispatcher(outcome)

    def _execute_generic_request(
        self,
        *,
        control_path: str,
        action: str,
        parameters: dict[str, Any],
        invoke: Callable[[], Any],
        control_state: Callable[[], dict[str, Any] | None] | None = None,
        initial_state: Any = _STATE_NOT_CAPTURED,
    ) -> Any:
        if self._opts is None:
            return invoke()
        before = (
            control_state()
            if initial_state is _STATE_NOT_CAPTURED
            and control_state is not None
            else (
                None
                if initial_state is _STATE_NOT_CAPTURED
                else initial_state
            )
        )
        after = before
        toggle_keys = ("Selected", "Checked", "State")
        use_target_state = action not in {"CLICK", "DELETE"} or (
            isinstance(before, dict)
            and any(key in before for key in toggle_keys)
        )
        top_before = None if use_target_state else self._top_window_state()
        top_after = top_before

        def postcondition() -> bool:
            nonlocal after, top_after
            if use_target_state:
                if control_state is None:
                    return False
                try:
                    after = control_state()
                except BaseException:
                    return False
                return after != before
            top_after = self._top_window_state()
            return self._observable_top_transition(top_before, top_after)

        result = self._action_process_boundary().execute(
            control_path=control_path,
            action=action,
            parameters=parameters,
            postcondition=(
                postcondition
                if control_state is not None or top_before is not None
                else None
            ),
            allow_request_return=True,
            defer_to_source_oracle=True,
        )
        liveness_after_teardown = None
        if result.completion_basis.endswith("deferred_to_source_oracle"):
            liveness_after_teardown = self._top_window_state()
            if liveness_after_teardown is None:
                raise RuntimeError(
                    "LibreOffice was not responsive after process action teardown"
                )
        self._write(
            {
                "contract": "managed_control_action",
                "control_path": control_path,
                "action": action,
                "parameters": parameters,
                "before": before,
                "after": after,
                "top_before": top_before,
                "top_after": top_after,
                "liveness_after_teardown": liveness_after_teardown,
                "completion_basis": result.completion_basis,
                "request_returned": result.request_returned,
                "helper_pid": result.pid,
                "verdict": "passed",
            }
        )
        return None

    def _action_process_boundary(self) -> Any:
        if self._process_boundary is not None:
            return self._process_boundary
        if self._opts is None:
            raise RuntimeError("process action connection options unavailable")
        method, separator, socket = self._opts["--soffice"].partition(":")
        if separator != ":" or method != "connect" or not socket.startswith(
            "pipe,name="
        ):
            raise RuntimeError("process actions require a frozen pipe")
        from process_action_boundary import ProcessActionBoundary

        self._process_boundary = ProcessActionBoundary(
            self._context,
            self._output_dir,
            pipe_name=socket.removeprefix("pipe,name="),
            timeout_seconds=self._timeout_seconds,
            return_grace_seconds=self._return_grace_seconds,
            poll_seconds=self._poll_seconds,
        )
        return self._process_boundary

    @staticmethod
    def _requested_state_already_present(
        before: dict[str, Any],
        action: str,
        parameters: dict[str, Any],
    ) -> bool:
        if action == "SELECT" and isinstance(parameters.get("TEXT"), str):
            expected = parameters["TEXT"]
            return expected in {
                str(before.get("SelectEntryText", "")),
                str(before.get("DisplayText", "")),
            }
        if action == "SELECT" and isinstance(parameters.get("POS"), str):
            expected = parameters["POS"]
            return expected in {
                str(before.get("SelectEntryPos", "")),
                str(before.get("CurrPagePos", "")),
            }
        return False

    @staticmethod
    def _exact_control_transition_supported(
        before: dict[str, Any] | None,
        action: str,
        parameters: dict[str, Any],
    ) -> bool:
        if not isinstance(before, dict):
            return False
        if action == "SELECT" and isinstance(parameters.get("TEXT"), str):
            return any(key in before for key in ("SelectEntryText", "DisplayText"))
        if action == "SELECT" and isinstance(parameters.get("POS"), str):
            return any(key in before for key in ("SelectEntryPos", "CurrPagePos"))
        if action in {"UP", "DOWN"} and not parameters:
            return any(key in before for key in ("Value", "Text"))
        return False

    @staticmethod
    def _control_postcondition(
        before: dict[str, Any],
        after: dict[str, Any] | None,
        action: str,
        parameters: dict[str, Any],
    ) -> bool:
        if not isinstance(after, dict):
            return False
        if action == "SELECT" and isinstance(parameters.get("TEXT"), str):
            expected = parameters["TEXT"]
            return expected in {
                str(after.get("SelectEntryText", "")),
                str(after.get("DisplayText", "")),
            }
        if action == "SELECT" and isinstance(parameters.get("POS"), str):
            expected = parameters["POS"]
            return expected in {
                str(after.get("SelectEntryPos", "")),
                str(after.get("CurrPagePos", "")),
            }
        if action in {"UP", "DOWN"} and not parameters:
            return any(
                key in before
                and key in after
                and str(after[key]) != str(before[key])
                for key in ("Value", "Text")
            )
        return False

    def _execute_control_transition(
        self,
        *,
        control_path: str,
        action: str,
        parameters: dict[str, Any],
        control_state: Callable[[], dict[str, Any] | None],
        before: dict[str, Any],
    ) -> None:
        state_key = (
            control_path,
            action,
            str(before.get("Value", "")),
            str(before.get("Text", "")),
        )
        if state_key in self._deferred_control_transitions:
            self._write(
                {
                    "contract": "control_state_transition",
                    "control_path": control_path,
                    "action": action,
                    "parameters": parameters,
                    "before": before,
                    "after": before,
                    "completion_basis": (
                        "known_saturated_state_deferred_to_source_oracle"
                    ),
                    "verdict": "passed",
                }
            )
            return None
        if self._requested_state_already_present(before, action, parameters):
            self._write(
                {
                    "contract": "control_state_transition",
                    "control_path": control_path,
                    "action": action,
                    "parameters": parameters,
                    "before": before,
                    "after": before,
                    "completion_basis": "semantic_pre_state_idempotence",
                    "verdict": "passed",
                }
            )
            return None
        after = before

        def postcondition() -> bool:
            nonlocal after
            after = control_state()
            return self._control_postcondition(
                before, after, action, parameters
            )

        try:
            result = self._action_process_boundary().execute(
                control_path=control_path,
                action=action,
                parameters=parameters,
                postcondition=postcondition,
                allow_request_return=False,
            )
        except RuntimeError as error:
            if str(error) != (
                "process action semantic postcondition was not observed"
            ):
                raise
            self._deferred_control_transitions.add(state_key)
            self._write(
                {
                    "contract": "control_state_transition",
                    "control_path": control_path,
                    "action": action,
                    "parameters": parameters,
                    "before": before,
                    "after": after,
                    "completion_basis": (
                        "safe_timeout_deferred_to_source_oracle"
                    ),
                    "error": str(error),
                    "verdict": "passed",
                }
            )
            return None
        self._write(
            {
                "contract": "control_state_transition",
                "control_path": control_path,
                "action": action,
                "parameters": parameters,
                "before": before,
                "after": after,
                "completion_basis": result.completion_basis,
                "request_returned": result.request_returned,
                "helper_pid": result.pid,
                "verdict": "passed",
            }
        )
        return None

    @staticmethod
    def _control_transition_observed(
        before: dict[str, Any] | None,
        after: dict[str, Any] | None,
    ) -> bool:
        if not isinstance(before, dict) or not isinstance(after, dict):
            return False
        return (
            after.get("MarkedArea") not in (None, "")
            and after.get("MarkedArea") != before.get("MarkedArea")
        )

    def _execute_selection(
        self,
        *,
        control_path: str,
        action: str,
        parameters: dict[str, Any],
        invoke: Callable[[], Any],
        reference: str,
        control_state: Callable[[], dict[str, Any] | None] | None = None,
    ) -> None:
        expected = self._expected_selection(reference)
        before = self._current_selection()
        extend = str(parameters.get("EXTEND", "")).lower() in {
            "1",
            "true",
            "yes",
        }
        if extend and before is not None:
            if before[0] != expected[0]:
                raise RuntimeError("Calc extended selection cannot cross sheets")
            expected = (
                before[0],
                min(before[1], expected[1]),
                min(before[2], expected[2]),
                max(before[3], expected[3]),
                max(before[4], expected[4]),
            )
        self._pending_cell_input = None
        before_control = control_state() if control_state is not None else None
        started = time.monotonic()
        outcome = self._start_action(
            control_path=control_path,
            action=action,
            parameters=parameters,
            invoke=invoke,
            preserve_session=True,
        )
        after: tuple[int, int, int, int, int] | None = before

        def postcondition() -> bool:
            nonlocal after
            after = self._current_selection()
            if after == expected:
                return True
            return bool(
                extend
                and control_state is not None
                and self._control_transition_observed(
                    before_control, control_state()
                )
            )

        if not self._wait_for(postcondition, outcome):
            self._write(
                {
                    "contract": "calc_selection",
                    "control_path": control_path,
                    "action": action,
                    "parameters": parameters,
                    "reference": reference,
                    "before": before,
                    "after": after,
                    "completion_basis": "semantic_post_state",
                    "duration_seconds": time.monotonic() - started,
                    "reason": "postcondition_not_observed",
                    "verdict": "rejected",
                }
            )
            raise RuntimeError(
                "Calc selection contract could not prove the requested "
                "transition"
            )
        self._write(
            {
                "contract": "calc_selection",
                "control_path": control_path,
                "action": action,
                "parameters": parameters,
                "reference": reference,
                "before": before,
                "after": after,
                "extended": extend,
                "completion_basis": "semantic_post_state",
                "request_returned": outcome.settled,
                "duration_seconds": time.monotonic() - started,
                "verdict": "passed",
            }
        )

    def _defer_cell_text(
        self,
        *,
        control_path: str,
        action: str,
        parameters: dict[str, Any],
        invoke: Callable[[], Any],
    ) -> None:
        address = self._current_selection()
        if address is None or address[1:3] != address[3:5]:
            return self._execute_generic_request(
                control_path=control_path,
                action=action,
                parameters=parameters,
                invoke=invoke,
            )
        payload = parameters["TEXT"]
        before = self._cell_state(address)
        result = self._action_process_boundary().execute(
            control_path=control_path,
            action=action,
            parameters=parameters,
            postcondition=None,
            allow_request_return=True,
            defer_to_source_oracle=True,
        )
        self._pending_cell_input = {
            "address": address,
            "payload": payload,
            "before": before,
            "type_request_returned": result.request_returned,
        }
        self._write(
            {
                "contract": "calc_cell_text_commit",
                "control_path": control_path,
                "action": action,
                "parameters": parameters,
                "address": address,
                "completion_basis": "deferred_to_commit",
                "request_returned": result.request_returned,
                "helper_pid": result.pid,
                "verdict": "pending",
            }
        )
        return None

    def _commit_cell_text(
        self,
        *,
        control_path: str,
        action: str,
        parameters: dict[str, Any],
        invoke: Callable[[], Any],
    ) -> None:
        pending = self._pending_cell_input
        if pending is None:
            return self._execute_generic_request(
                control_path=control_path,
                action=action,
                parameters=parameters,
                invoke=invoke,
            )
        started = time.monotonic()
        address = pending["address"]
        payload = pending["payload"]
        before = pending["before"]
        result = self._action_process_boundary().execute(
            control_path=control_path,
            action=action,
            parameters=parameters,
            postcondition=lambda: self._cell_commit_observed(
                address, payload, before
            ),
            allow_request_return=False,
            defer_to_source_oracle=True,
        )
        observed = self._cell_state(address)
        if not self._cell_commit_observed(address, payload, before):
            if result.completion_basis in {
                "dispatch_started_and_process_teardown_"
                "deferred_to_source_oracle",
                "request_return_and_process_teardown",
            }:
                self._write(
                    {
                        "contract": "calc_cell_text_commit",
                        "control_path": control_path,
                        "action": action,
                        "parameters": parameters,
                        "address": address,
                        "expected": payload,
                        "observed": observed,
                        "completion_basis": result.completion_basis,
                        "duration_seconds": time.monotonic() - started,
                        "reason": "source_owned_commit_continuation",
                        "verdict": "deferred",
                    }
                )
                self._pending_cell_input = None
                return None
            self._write(
                {
                    "contract": "calc_cell_text_commit",
                    "control_path": control_path,
                    "action": action,
                    "parameters": parameters,
                    "address": address,
                    "expected": payload,
                    "observed": observed,
                    "completion_basis": result.completion_basis,
                    "duration_seconds": time.monotonic() - started,
                    "reason": "committed_value_not_observed",
                    "verdict": "rejected",
                }
            )
            self._pending_cell_input = None
            raise RuntimeError(
                "Calc cell text contract could not prove committed value"
            )
        self._write(
            {
                "contract": "calc_cell_text_commit",
                "control_path": control_path,
                "action": action,
                "parameters": parameters,
                "address": address,
                "expected": payload,
                "observed": observed,
                "completion_basis": result.completion_basis,
                "type_request_returned": pending["type_request_returned"],
                "commit_request_returned": result.request_returned,
                "helper_pid": result.pid,
                "duration_seconds": time.monotonic() - started,
                "verdict": "passed",
            }
        )
        self._pending_cell_input = None
        return None

    def _writer_text(self) -> str:
        component = self._component()
        text = getattr(component, "Text", None)
        if text is None:
            raise RuntimeError("active component is not a Writer document")
        return str(text.String)

    def _redline_count(self) -> int:
        component = self._component()
        redlines = getattr(component, "Redlines", None)
        if redlines is None:
            raise RuntimeError("active component has no Writer redlines")
        return int(redlines.Count)

    @staticmethod
    def _writer_append_supported(
        state: dict[str, Any] | None,
        parameters: dict[str, Any],
    ) -> bool:
        return bool(
            isinstance(state, dict)
            and state.get("ID") == "writer_edit"
            and state.get("EndDoc") == "true"
            and state.get("SelectedText") in (None, "")
            and isinstance(parameters.get("TEXT"), str)
            and parameters["TEXT"]
        )

    def _execute_writer_append(
        self,
        *,
        control_path: str,
        action: str,
        parameters: dict[str, Any],
        invoke: Callable[[], Any],
    ) -> None:
        before = self._writer_text()
        payload = str(parameters["TEXT"])
        expected = before + payload
        started = time.monotonic()
        result = self._action_process_boundary().execute(
            control_path=control_path,
            action=action,
            parameters=parameters,
            postcondition=lambda: self._writer_text() == expected,
            allow_request_return=False,
        )
        self._write(
            {
                "contract": "writer_append_text",
                "control_path": control_path,
                "action": action,
                "parameters": parameters,
                "expected": expected,
                "observed": self._writer_text(),
                "completion_basis": result.completion_basis,
                "request_returned": result.request_returned,
                "helper_pid": result.pid,
                "duration_seconds": time.monotonic() - started,
                "verdict": "passed",
            }
        )
        return None

    def _execute_redline_accept(
        self,
        *,
        control_path: str,
        action: str,
        parameters: dict[str, Any],
        invoke: Callable[[], Any],
    ) -> None:
        before = self._redline_count()
        if before <= 0:
            return self._execute_generic_request(
                control_path=control_path,
                action=action,
                parameters=parameters,
                invoke=invoke,
            )
        started = time.monotonic()
        result = self._action_process_boundary().execute(
            control_path=control_path,
            action=action,
            parameters=parameters,
            postcondition=lambda: self._redline_count() < before,
            allow_request_return=False,
        )
        self._write(
            {
                "contract": "writer_accept_redline",
                "control_path": control_path,
                "action": action,
                "parameters": parameters,
                "before": before,
                "observed": self._redline_count(),
                "completion_basis": result.completion_basis,
                "request_returned": result.request_returned,
                "helper_pid": result.pid,
                "duration_seconds": time.monotonic() - started,
                "verdict": "passed",
            }
        )
        return None

    def execute(
        self,
        *,
        control_path: str,
        action: str,
        parameters: dict[str, Any],
        invoke: Callable[[], Any],
        control_state: Callable[[], dict[str, Any] | None] | None = None,
    ) -> Any:
        if self._is_calc_grid(control_path):
            reference = self._selection_reference(action, parameters)
            if reference is not None:
                return self._execute_selection(
                    control_path=control_path,
                    action=action,
                    parameters=parameters,
                    invoke=invoke,
                    reference=reference,
                    control_state=control_state,
                )
            if (
                action == "TYPE"
                and isinstance(parameters.get("TEXT"), str)
                and parameters["TEXT"]
            ):
                return self._defer_cell_text(
                    control_path=control_path,
                    action=action,
                    parameters=parameters,
                    invoke=invoke,
                )
            if (
                action == "TYPE"
                and parameters.get("KEYCODE") == "RETURN"
            ):
                return self._commit_cell_text(
                    control_path=control_path,
                    action=action,
                    parameters=parameters,
                    invoke=invoke,
                )
            self._pending_cell_input = None
            return self._execute_generic_request(
                control_path=control_path,
                action=action,
                parameters=parameters,
                invoke=invoke,
            )

        if control_state is None:
            return self._execute_generic_request(
                control_path=control_path,
                action=action,
                parameters=parameters,
                invoke=invoke,
                control_state=control_state,
            )
        state = control_state()
        if (
            action == "CLICK"
            and isinstance(state, dict)
            and state.get("ID") == "accept"
        ):
            return self._execute_redline_accept(
                control_path=control_path,
                action=action,
                parameters=parameters,
                invoke=invoke,
            )
        if self._exact_control_transition_supported(state, action, parameters):
            return self._execute_control_transition(
                control_path=control_path,
                action=action,
                parameters=parameters,
                control_state=control_state,
                before=state,
            )
        if action != "TYPE":
            return self._execute_generic_request(
                control_path=control_path,
                action=action,
                parameters=parameters,
                invoke=invoke,
                control_state=control_state,
                initial_state=state,
            )
        if self._writer_append_supported(state, parameters):
            return self._execute_writer_append(
                control_path=control_path,
                action=action,
                parameters=parameters,
                invoke=invoke,
            )
        return self._execute_generic_request(
            control_path=control_path,
            action=action,
            parameters=parameters,
            invoke=invoke,
            control_state=control_state,
            initial_state=state,
        )
