from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
from urllib.parse import unquote, urlparse

from writer_harness.gui.action_lifecycle import (
    ManagedAction,
    accept_settled_error,
    require_settled,
    start_managed_action,
    wait_for_post_state_and_settlement,
)


MODELLESS_EVENT_NAMES = [
    "ModelessDialogVisible",
    "ModelessDialogExecute",
    "DialogExecute",
]
DEFAULT_SEMANTIC_TIMEOUT_SECONDS = 30.0
DEFAULT_ACTION_RETURN_GRACE_SECONDS = 0.5
DEFAULT_DIALOG_CLOSE_RETURN_GRACE_SECONDS = 2.0
DEFAULT_ACTION_POLL_SECONDS = 0.05
DEFAULT_DISPOSABLE_BRIDGE_SETTLE_SECONDS = 1.0
DEFAULT_EXTERNAL_DIALOG_TIMEOUT_SECONDS = 10.0
DEFAULT_POST_COMMIT_SETTLE_SECONDS = 0.25
MAX_AUXILIARY_WINDOWS_ON_FAILURE = 8
NON_COMMIT_DIALOG_BUTTON_ROLES = frozenset(
    {"cancel", "close", "btnclose", "buttonclose", "no", "discard"}
)
DIALOG_NATIVE_BUTTON_ROLES = frozenset(
    {
        "btnclose",
        "btnyes",
        "cancel",
        "close",
        "discard",
        "no",
        "ok",
        "yes",
    }
)
DIALOG_NATIVE_BUTTON_FALLBACK_LABELS = {
    "btnyes": ("Yes", "Use Format", "Use Word 2007 Format"),
    "cancel": ("Cancel",),
    "close": ("Close",),
    "btnclose": ("Close",),
    "discard": ("Discard", "Don't Save", "Don’t Save"),
    "no": ("No",),
    "ok": ("OK",),
    "yes": ("Yes",),
}
DOCUMENT_FACTORY_URLS = {
    "writer": "private:factory/swriter",
    "calc": "private:factory/scalc",
    "impress": "private:factory/simpress",
    "draw": "private:factory/sdraw",
    "math": "private:factory/smath",
}


def _same_ui_object(left: Any, right: Any) -> bool:
    try:
        return bool(left.equals(right))
    except Exception:
        return left is right


def _record(stage: str, **details: Any) -> None:
    output = os.environ.get("GUI_CLI_ACTION_OUTPUT_DIR")
    if not output:
        return
    record = {
        "schema_version": 1,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "stage": stage,
        **details,
    }
    path = Path(output) / "semantic_gui_action_progress.jsonl"
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, sort_keys=True) + "\n")


def _public_state(target: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for value in target.getState():
        name = getattr(value, "Name", None)
        if isinstance(name, str):
            result[name] = getattr(value, "Value", None)
    return result


def _local_path(value: str) -> Path:
    parsed = urlparse(value)
    if parsed.scheme == "file":
        return Path(unquote(parsed.path))
    return Path(value)


def _wait_until_file_persisted(path: Path, *, operation: str) -> None:
    deadline = time.monotonic() + _semantic_timeout_seconds()
    while time.monotonic() < deadline:
        try:
            if path.is_file() and path.stat().st_size > 0:
                _record(
                    "semantic_file_persisted",
                    operation=operation,
                    path=str(path),
                    size=path.stat().st_size,
                )
                return
        except OSError:
            pass
        time.sleep(0.05)
    raise RuntimeError(f"saved file not observed: {path}")


def _start_action(action: Any, *, operation: str) -> ManagedAction:
    def on_return(managed: ManagedAction) -> None:
        error = (
            f"{type(managed.error).__name__}: {managed.error}"
            if managed.error is not None
            else None
        )
        _record(
            "action_returned",
            operation=operation,
            value_present=managed.value is not None,
            error=error,
        )

    _record("action_started", operation=operation)
    return start_managed_action(
        action,
        operation=operation,
        on_return=on_return,
    )


def _is_disposed_error(error: BaseException) -> bool:
    return type(error).__name__.endswith("DisposedException")


def _open_disposable_action_target(control_path: str) -> tuple[Any, Any]:
    pipe_name = os.environ.get("GUI_CLI_ACTION_PIPE")
    if not isinstance(pipe_name, str) or not pipe_name:
        raise RuntimeError("disposable UI action bridge pipe unavailable")
    from writer_harness.gui.disposable_uno_bridge import (
        DisposableUnoBridge,
    )

    dispatcher = DisposableUnoBridge.connect(f"pipe,name={pipe_name}")
    return dispatcher, dispatcher.target(control_path)


def _start_disposable_control_action(
    *,
    control_path: str,
    action: str,
    parameters: Any,
    operation: str,
) -> tuple[ManagedAction, Any, Any]:
    dispatcher, target = _open_disposable_action_target(control_path)
    outcome = _start_action(
        lambda: target.executeAction(action, parameters),
        operation=operation,
    )
    disposed_for_settlement = {"value": False}

    def dispose_and_settle(managed: ManagedAction) -> None:
        disposed_for_settlement["value"] = True
        dispatcher.dispose()
        if not managed.returned.wait(DEFAULT_DISPOSABLE_BRIDGE_SETTLE_SECONDS):
            raise RuntimeError(
                "disposed UNO bridge did not settle its UI action request"
            )
        accept_settled_error(
            managed,
            settlement_basis="semantic_post_state_then_bridge_disposed",
            error_predicate=_is_disposed_error,
        )
        _record(
            "disposable_action_bridge_settled",
            operation=operation,
            control_path=control_path,
            action=action,
            request_error=(
                f"{type(managed.error).__name__}: {managed.error}"
                if managed.error is not None
                else None
            ),
            settlement_basis=managed.settlement_basis,
        )

    def cleanup() -> None:
        dispatcher.dispose()
        if not outcome.returned.wait(DEFAULT_DISPOSABLE_BRIDGE_SETTLE_SECONDS):
            raise RuntimeError(
                "disposable UNO bridge cleanup left an in-flight action"
            )
        if disposed_for_settlement["value"]:
            return
        if outcome.error is None:
            outcome.settlement_basis = "request_returned_then_bridge_disposed"

    return outcome, dispose_and_settle, cleanup


def _same_document_model(left: Any, right: Any) -> bool:
    if left is right:
        return True
    try:
        if bool(left == right):
            return True
    except Exception:
        pass
    try:
        left_url = str(getattr(left, "URL", ""))
        right_url = str(getattr(right, "URL", ""))
    except Exception:
        return False
    return bool(left_url) and left_url == right_url


def _document_is_open(instance: Any, component: Any) -> bool:
    for frame in instance.get_frames():
        try:
            candidate = frame.getController().getModel()
        except Exception:
            continue
        if candidate is not None and _same_document_model(component, candidate):
            return True
    return False


def _document_close_boundary(instance: Any) -> Any:
    boundary = getattr(instance, "_gui_cli_document_close_boundary", None)
    if boundary is not None:
        return boundary
    pipe_name = os.environ.get("GUI_CLI_ACTION_PIPE")
    output_dir = os.environ.get("GUI_CLI_ACTION_OUTPUT_DIR")
    if not isinstance(pipe_name, str) or not pipe_name:
        raise RuntimeError("document close bridge pipe unavailable")
    if not isinstance(output_dir, str) or not output_dir:
        raise RuntimeError("document close evidence directory unavailable")
    from process_action_boundary import ProcessActionBoundary

    boundary = ProcessActionBoundary(
        instance._xContext,
        Path(output_dir),
        pipe_name=pipe_name,
        timeout_seconds=_semantic_timeout_seconds(),
        return_grace_seconds=DEFAULT_ACTION_RETURN_GRACE_SECONDS,
        poll_seconds=DEFAULT_ACTION_POLL_SECONDS,
        evidence_directory_name="process_document_closes",
    )
    instance._gui_cli_document_close_boundary = boundary
    return boundary


def _close_document_semantically(instance: Any, component: Any) -> None:
    if not _document_is_open(instance, component):
        _record("semantic_document_already_closed")
        return
    result = _document_close_boundary(instance).execute(
        control_path="top",
        action="CLOSE_DOCUMENT",
        parameters={},
        postcondition=lambda: not _document_is_open(instance, component),
        request_operation="close_document",
    )
    if _document_is_open(instance, component):
        raise RuntimeError("document close post-state was not preserved")
    _record(
        "semantic_document_closed",
        completion_basis=result.completion_basis,
        request_returned=result.request_returned,
        helper_pid=result.pid,
    )


def _runtime_pids() -> set[int]:
    output = os.environ.get("GUI_CLI_ACTION_OUTPUT_DIR")
    if not output:
        raise RuntimeError("GUI action output directory unavailable")
    path = Path(output) / "runtime_identity.json"
    try:
        identity = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError(
            "verified LibreOffice runtime identity unavailable"
        ) from error
    if identity.get("passed") is not True:
        raise RuntimeError("LibreOffice runtime identity did not pass")
    pids = {
        int(pid)
        for pid in identity.get("runtime_pids", [])
        if isinstance(pid, int) and pid > 0
    }
    if not pids:
        raise RuntimeError("verified LibreOffice runtime PID unavailable")
    return pids


def _dialog_button_labels(
    button_name: str,
    state: dict[str, Any],
) -> list[str]:
    labels: list[str] = []
    role = button_name.casefold()
    for value in (
        state.get("Text"),
        state.get("Label"),
        state.get("DisplayText"),
        *DIALOG_NATIVE_BUTTON_FALLBACK_LABELS.get(role, ()),
    ):
        if not isinstance(value, str):
            continue
        normalized = value.replace("~", "").replace("_", "").strip()
        if normalized and normalized not in labels:
            labels.append(normalized)
    if not labels:
        raise RuntimeError(
            f"dialog button has no accessible label: {button_name}"
        )
    return labels


def _build_dialog_button_command(
    pids: set[int],
    labels: list[str],
) -> list[str]:
    if not pids:
        raise ValueError("dialog button action requires at least one PID")
    if not labels or any(not label for label in labels):
        raise ValueError("dialog button action requires non-empty labels")
    expected = ", ".join(map(str, sorted(pids)))
    return [
        "osascript",
        "-e",
        "on run wantedLabels",
        "-e",
        'tell application "System Events"',
        "-e",
        f"set expectedPids to {{{expected}}}",
        "-e",
        "set targetProcess to missing value",
        "-e",
        "repeat with candidatePid in expectedPids",
        "-e",
        "try",
        "-e",
        (
            "set targetProcess to first application process whose unix id "
            "is candidatePid"
        ),
        "-e",
        "exit repeat",
        "-e",
        "end try",
        "-e",
        "end repeat",
        "-e",
        (
            'if targetProcess is missing value then error '
            '"test LibreOffice process not found"'
        ),
        "-e",
        "set frontmost of targetProcess to true",
        "-e",
        "delay 0.2",
        "-e",
        "set focusedPid to unix id of first application process whose frontmost is true",
        "-e",
        (
            'if expectedPids does not contain focusedPid then error '
            '"test LibreOffice process did not become frontmost"'
        ),
        "-e",
        "set targetButton to missing value",
        "-e",
        "set targetLabel to missing value",
        "-e",
        "set observedElements to {}",
        "-e",
        "repeat with wantedLabel in wantedLabels",
        "-e",
        "try",
        "-e",
        (
            "set targetButton to first button of front window of "
            "targetProcess whose name is (wantedLabel as text)"
        ),
        "-e",
        "set targetLabel to wantedLabel as text",
        "-e",
        "exit repeat",
        "-e",
        "end try",
        "-e",
        "end repeat",
        "-e",
        "if targetButton is missing value then",
        "-e",
        "set allElements to get entire contents of front window of targetProcess",
        "-e",
        "repeat with candidate in allElements",
        "-e",
        'set candidateRole to "?"',
        "-e",
        'set candidateClass to "?"',
        "-e",
        'set candidateName to "?"',
        "-e",
        "set uiElement to candidate",
        "-e",
        "try",
        "-e",
        "set candidateRole to role of uiElement as text",
        "-e",
        "end try",
        "-e",
        "try",
        "-e",
        "set candidateClass to class of uiElement as text",
        "-e",
        "end try",
        "-e",
        "try",
        "-e",
        "set candidateName to name of uiElement as text",
        "-e",
        "end try",
        "-e",
        "if (count of observedElements) < 80 then",
        "-e",
        (
            'set end of observedElements to candidateRole & ":" & '
            'candidateClass & ":" & candidateName'
        ),
        "-e",
        "end if",
        "-e",
        "try",
        "-e",
        (
            'if (class of uiElement is button) or '
            '(role of uiElement is "AXButton") then'
        ),
        "-e",
        "set candidateLabels to {}",
        "-e",
        "try",
        "-e",
        "set end of candidateLabels to name of uiElement as text",
        "-e",
        "end try",
        "-e",
        "try",
        "-e",
        "set end of candidateLabels to value of uiElement as text",
        "-e",
        "end try",
        "-e",
        "try",
        "-e",
        "set end of candidateLabels to title of uiElement as text",
        "-e",
        "end try",
        "-e",
        "try",
        "-e",
        "set end of candidateLabels to description of uiElement as text",
        "-e",
        "end try",
        "-e",
        "repeat with candidateLabel in candidateLabels",
        "-e",
        "if wantedLabels contains (candidateLabel as text) then",
        "-e",
        "set targetButton to uiElement",
        "-e",
        "set targetLabel to candidateLabel as text",
        "-e",
        "exit repeat",
        "-e",
        "end if",
        "-e",
        "end repeat",
        "-e",
        "end if",
        "-e",
        "end try",
        "-e",
        "if targetButton is not missing value then exit repeat",
        "-e",
        "end repeat",
        "-e",
        "end if",
        "-e",
        "if targetButton is missing value then",
        "-e",
        'set AppleScript\'s text item delimiters to ";"',
        "-e",
        (
            'error "accessible dialog button not found; observed=" & '
            '(observedElements as text)'
        ),
        "-e",
        "end if",
        "-e",
        'perform action "AXPress" of targetButton',
        "-e",
        (
            'return (unix id of targetProcess as text) & "|" & '
            '(targetLabel as text)'
        ),
        "-e",
        "end tell",
        "-e",
        "end run",
        "--",
        *labels,
    ]


def _run_external_dialog_close(
    button_name: str,
    button_labels: list[str],
    *,
    runner: Any = subprocess.run,
) -> dict[str, Any]:
    role = button_name.casefold()
    if role not in DIALOG_NATIVE_BUTTON_ROLES:
        raise RuntimeError(
            f"unsupported fail-closed dialog button role: {button_name}"
        )
    pids = _runtime_pids()
    command = _build_dialog_button_command(pids, button_labels)
    completed = runner(
        command,
        capture_output=True,
        text=True,
        timeout=DEFAULT_EXTERNAL_DIALOG_TIMEOUT_SECONDS,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            "external dialog action command failed: "
            f"returncode={completed.returncode}, "
            f"stdout={completed.stdout.strip()}, "
            f"stderr={completed.stderr.strip()}"
        )
    try:
        pid_text, observed_label = completed.stdout.strip().split("|", 1)
        observed_pid = int(pid_text)
    except (ValueError, TypeError) as error:
        raise RuntimeError(
            "external dialog action returned invalid evidence"
        ) from error
    if observed_pid not in pids:
        raise RuntimeError(
            "external dialog action failed runtime PID verification: "
            f"pid={observed_pid}, expected={sorted(pids)}"
        )
    return {
        "button_role": role,
        "button_labels": button_labels,
        "observed_label": observed_label,
        "runtime_pid": observed_pid,
    }


def _semantic_timeout_seconds() -> float:
    value = float(
        os.environ.get(
            "GUI_CLI_SEMANTIC_ACTION_TIMEOUT_SECONDS",
            str(DEFAULT_SEMANTIC_TIMEOUT_SECONDS),
        )
    )
    if value <= 0:
        raise RuntimeError("semantic GUI action timeout must be positive")
    return value


def _post_commit_settle_seconds() -> float:
    value = float(
        os.environ.get(
            "GUI_CLI_POST_COMMIT_SETTLE_SECONDS",
            str(DEFAULT_POST_COMMIT_SETTLE_SECONDS),
        )
    )
    if value < 0:
        raise RuntimeError("post-commit settle time must be non-negative")
    return value


def _settle_after_dialog_commit(
    instance: Any,
    button_name: str,
    *,
    operation: str,
) -> None:
    role = button_name.casefold()
    if role in NON_COMMIT_DIALOG_BUTTON_ROLES:
        return
    seconds = _post_commit_settle_seconds()
    deadline = time.monotonic() + seconds
    observations = 0
    while True:
        try:
            component = instance.get_component()
            controller = getattr(component, "CurrentController", None)
            if controller is not None:
                getattr(controller, "PageCount", None)
            observations += 1
        except Exception:
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(DEFAULT_ACTION_POLL_SECONDS, remaining))
    _record(
        "dialog_commit_settled",
        operation=operation,
        button_role=role,
        observations=observations,
        settle_seconds=seconds,
    )


def _wait_for_new_top_window(
    instance: Any,
    parent: Any,
    *,
    operation: str,
    outcome: ManagedAction,
    require_action_settlement: bool = True,
    required_child: str | None = None,
) -> Any:
    observed: dict[str, Any] = {"window": None}

    def postcondition() -> bool:
        current = instance._xUITest.getTopFocusWindow()
        if not _same_ui_object(parent, current):
            if required_child is not None:
                try:
                    if required_child not in current.getChildren():
                        return False
                except Exception:
                    return False
            observed["window"] = current
            return True
        return False

    if require_action_settlement:
        observed_post_state = wait_for_post_state_and_settlement(
            postcondition,
            outcome,
            timeout_seconds=_semantic_timeout_seconds(),
            return_grace_seconds=DEFAULT_ACTION_RETURN_GRACE_SECONDS,
            poll_seconds=DEFAULT_ACTION_POLL_SECONDS,
        )
    else:
        deadline = time.monotonic() + _semantic_timeout_seconds()
        observed_post_state = False
        while time.monotonic() < deadline:
            if postcondition():
                observed_post_state = True
                break
            if outcome.settled:
                require_settled(
                    outcome,
                    timeout_seconds=0,
                    poll_seconds=DEFAULT_ACTION_POLL_SECONDS,
                )
                if outcome.value is False:
                    raise RuntimeError(f"GUI action rejected: {operation}")
            time.sleep(DEFAULT_ACTION_POLL_SECONDS)
    if not observed_post_state:
        raise RuntimeError(f"semantic GUI post-state not observed: {operation}")
    if outcome.value is False:
        raise RuntimeError(f"GUI action rejected: {operation}")
    _record("semantic_post_state_observed", operation=operation)
    return observed["window"]


def _wait_until_dialog_closed(
    instance: Any,
    dialog: Any,
    *,
    operation: str,
    outcome: ManagedAction,
    settle_after_post_state: Any = None,
) -> None:
    def postcondition() -> bool:
        current = instance._xUITest.getTopFocusWindow()
        return not _same_ui_object(dialog, current)

    if not wait_for_post_state_and_settlement(
        postcondition,
        outcome,
        timeout_seconds=_semantic_timeout_seconds(),
        return_grace_seconds=DEFAULT_DIALOG_CLOSE_RETURN_GRACE_SECONDS,
        poll_seconds=DEFAULT_ACTION_POLL_SECONDS,
        settle_after_post_state=settle_after_post_state,
    ):
        raise RuntimeError(f"dialog close post-state not observed: {operation}")
    _record("semantic_dialog_closed", operation=operation)


def _close_dialog_semantically(
    instance: Any,
    dialog: Any,
    button_name: str,
    *,
    operation: str,
) -> None:
    button = dialog.getChild(button_name)
    state = _public_state(button)
    if state.get("Enabled") not in (True, "true"):
        raise RuntimeError(
            f"dialog close control is not enabled: {button_name}"
        )
    role = button_name.casefold()
    if role in DIALOG_NATIVE_BUTTON_ROLES and sys.platform == "darwin":
        labels = _dialog_button_labels(button_name, state)
        outcome = _start_action(
            lambda: _run_external_dialog_close(button_name, labels),
            operation=operation,
        )
        _wait_until_dialog_closed(
            instance,
            dialog,
            operation=operation,
            outcome=outcome,
        )
        completion_basis = (
            "verified_native_button_press_and_semantic_dialog_closed"
        )
    else:
        outcome = _start_action(
            lambda: button.executeAction("CLICK", tuple()),
            operation=operation,
        )
        completion_basis = "semantic_dialog_closed"
        _wait_until_dialog_closed(
            instance,
            dialog,
            operation=operation,
            outcome=outcome,
        )
    _settle_after_dialog_commit(
        instance,
        button_name,
        operation=operation,
    )
    _record(
        "dialog_control_action_verified",
        operation=operation,
        button_role=role,
        completion_basis=completion_basis,
        control_backend=(
            "macos_accessibility"
            if role in DIALOG_NATIVE_BUTTON_ROLES and sys.platform == "darwin"
            else "uitest_semantic_click"
        ),
    )


def _close_auxiliary_windows_before_document(
    instance: Any,
    document_window: Any,
) -> None:
    close_roles = ("discard", "no", "close", "btnclose", "cancel")
    for depth in range(MAX_AUXILIARY_WINDOWS_ON_FAILURE):
        current = instance._xUITest.getTopFocusWindow()
        if _same_ui_object(document_window, current):
            _record(
                "failure_unwind_document_reached",
                auxiliary_windows_closed=depth,
            )
            return

        try:
            children = set(current.getChildren())
        except Exception:
            children = set()
        button_name = next(
            (role for role in close_roles if role in children),
            None,
        )
        operation = f"failure_unwind_auxiliary:{depth + 1}"
        if button_name is not None:
            _close_dialog_semantically(
                instance,
                current,
                button_name,
                operation=f"{operation}:{button_name}",
            )
            continue

        outcome = _start_action(
            lambda: instance._xUITest.executeCommand(".uno:CloseWin"),
            operation=f"{operation}:close_window",
        )

        def top_window_changed() -> bool:
            return not _same_ui_object(
                current,
                instance._xUITest.getTopFocusWindow(),
            )

        if not wait_for_post_state_and_settlement(
            top_window_changed,
            outcome,
            timeout_seconds=_semantic_timeout_seconds(),
            return_grace_seconds=DEFAULT_ACTION_RETURN_GRACE_SECONDS,
            poll_seconds=DEFAULT_ACTION_POLL_SECONDS,
        ):
            raise RuntimeError(
                "auxiliary window did not close during failure unwind"
            )
        if outcome.value is False:
            raise RuntimeError(
                "auxiliary window close was rejected during failure unwind"
            )
        _record(
            "failure_unwind_auxiliary_closed",
            depth=depth + 1,
            completion_basis="semantic_top_window_changed",
        )

    raise RuntimeError(
        "failure unwind exceeded the auxiliary-window safety bound"
    )


def install_installed_uitest_compatibility(uitest_class: type) -> None:

    @contextmanager
    def execute_dialog_through_command(
        instance: Any,
        command: str,
        printNames: bool = False,
        close_button: str = "ok",
        eventName: Any = "DialogExecute",
        _pin_window_root: bool = False,
    ):
        del printNames, eventName
        parent = instance._xUITest.getTopFocusWindow()
        outcome = _start_action(
            lambda: instance._xUITest.executeDialog(command),
            operation=f"dialog:{command}",
        )
        dialog = _wait_for_new_top_window(
            instance,
            parent,
            operation=f"dialog:{command}",
            outcome=outcome,
        )
        if _pin_window_root:
            pin_window_root = getattr(dialog, "pin_window_root", None)
            if callable(pin_window_root):
                dialog = pin_window_root()
        save_target: Path | None = None
        try:
            yield dialog
        except BaseException:
            current = instance._xUITest.getTopFocusWindow()
            try:
                can_cancel = "cancel" in current.getChildren()
            except Exception:
                can_cancel = False
            if not close_button and can_cancel:
                _close_dialog_semantically(
                    instance,
                    current,
                    "cancel",
                    operation=f"dialog_close:{command}:cancel",
                )
            raise
        finally:
            if close_button:
                if command == ".uno:SaveAs" and close_button == "open":
                    filename = _public_state(
                        dialog.getChild("file_name")
                    ).get("Text")
                    if not isinstance(filename, str) or not filename:
                        raise RuntimeError(
                            "Save As target path is unavailable"
                        )
                    save_target = _local_path(filename)
                _close_dialog_semantically(
                    instance,
                    dialog,
                    close_button,
                    operation=f"dialog_close:{command}:{close_button}",
                )
                if save_target is not None:
                    _wait_until_file_persisted(
                        save_target,
                        operation=f"save_as:{command}",
                    )

    @contextmanager
    def execute_modeless_dialog_through_command(
        instance: Any,
        command: str,
        printNames: bool = False,
        close_button: str = "ok",
    ):
        with execute_dialog_through_command(
            instance,
            command,
            printNames,
            close_button,
            list(MODELLESS_EVENT_NAMES),
            True,
        ) as dialog:
            yield dialog

    @contextmanager
    def execute_blocking_action(
        instance: Any,
        action: Any,
        args: tuple[Any, ...] = (),
        close_button: str = "ok",
        printNames: bool = False,
    ):
        del printNames
        parent = instance._xUITest.getTopFocusWindow()
        action_name = getattr(action, "__name__", type(action).__name__)
        operation = f"blocking_action:{action_name}"
        outcome = _start_action(lambda: action(*args), operation=operation)
        dialog = _wait_for_new_top_window(
            instance,
            parent,
            operation=operation,
            outcome=outcome,
            require_action_settlement=False,
            required_child=close_button or None,
        )
        try:
            yield dialog
        except BaseException:
            current = instance._xUITest.getTopFocusWindow()
            try:
                can_cancel = "cancel" in current.getChildren()
            except Exception:
                can_cancel = False
            if not close_button and can_cancel:
                _close_dialog_semantically(
                    instance,
                    current,
                    "cancel",
                    operation=f"{operation}:cancel",
                )
            raise
        finally:
            if close_button:
                _close_dialog_semantically(
                    instance,
                    dialog,
                    close_button,
                    operation=f"{operation}:{close_button}",
                )
            require_settled(
                outcome,
                timeout_seconds=_semantic_timeout_seconds(),
                poll_seconds=DEFAULT_ACTION_POLL_SECONDS,
            )

    @contextmanager
    def execute_dialog_through_action(
        instance: Any,
        ui_object: Any,
        action: str,
        parameters: Any = None,
        event_name: str = "DialogExecute",
        close_button: str = "ok",
    ):
        del event_name
        if parameters is None:
            parameters = tuple()
        with execute_blocking_action(
            instance,
            ui_object.executeAction,
            args=(action, parameters),
            close_button=close_button,
        ) as dialog:
            yield dialog

    @contextmanager
    def create_doc_in_start_center(instance: Any, app: str):
        parent = instance._xUITest.getTopFocusWindow()
        operation = f"create_document:{app}"
        button = None
        try:
            button = parent.getChild(app + "_all")
        except Exception:
            button = None
        if button is not None:
            creation_backend = "start_center_button"
            outcome = _start_action(
                lambda: button.executeAction("CLICK", tuple()),
                operation=operation,
            )
        else:
            factory_url = DOCUMENT_FACTORY_URLS.get(app)
            if factory_url is None:
                raise RuntimeError(
                    f"no semantic document factory is registered for: {app}"
                )
            from libreoffice.uno.propertyvalue import mkPropertyValues

            desktop = instance.get_desktop()
            load_props = mkPropertyValues({"OnMainThread": True})
            creation_backend = "private_factory"
            outcome = _start_action(
                lambda: desktop.loadComponentFromURL(
                    factory_url,
                    "_default",
                    0,
                    load_props,
                ),
                operation=operation,
            )
        _record(
            "document_creation_dispatched",
            operation=operation,
            backend=creation_backend,
        )
        if creation_backend == "start_center_button":
            document_window = _wait_for_new_top_window(
                instance,
                parent,
                operation=operation,
                outcome=outcome,
            )
        else:
            require_settled(
                outcome,
                timeout_seconds=_semantic_timeout_seconds(),
                poll_seconds=DEFAULT_ACTION_POLL_SECONDS,
            )
            if outcome.value is None:
                raise RuntimeError(
                    f"document factory returned no component for: {app}"
                )
            document_window = instance._xUITest.getTopFocusWindow()
            _record(
                "semantic_post_state_observed",
                operation=operation,
                basis="factory_component_returned",
            )
        component = None
        deadline = time.monotonic() + _semantic_timeout_seconds()
        while time.monotonic() < deadline:
            try:
                component = instance.get_component()
            except Exception:
                component = None
            if component is not None:
                _record(
                    "semantic_document_available",
                    operation=operation,
                    backend=creation_backend,
                )
                break
            time.sleep(0.05)
        if component is None:
            raise RuntimeError(
                f"active document not observed after creating {app}"
            )
        try:
            yield component
        except BaseException:
            _close_auxiliary_windows_before_document(
                instance,
                document_window,
            )
            _close_document_semantically(instance, component)
            raise
        else:
            _close_document_semantically(instance, component)

    @contextmanager
    def load_file(
        instance: Any,
        url: str,
        load_props: Any = None,
    ):
        if load_props is None:
            from libreoffice.uno.propertyvalue import mkPropertyValues

            load_props = mkPropertyValues({"OnMainThread": True})
        parent = instance._xUITest.getTopFocusWindow()
        desktop = instance.get_desktop()
        outcome = _start_action(
            lambda: desktop.loadComponentFromURL(
                url,
                "_default",
                0,
                load_props,
            ),
            operation="load_file",
        )
        document_window = _wait_for_new_top_window(
            instance,
            parent,
            operation="load_file",
            outcome=outcome,
        )
        component = None
        observed_urls: set[str] = set()
        deadline = time.monotonic() + _semantic_timeout_seconds()
        while time.monotonic() < deadline:
            try:
                frames = instance.get_frames()
                for frame in frames:
                    controller = frame.getController()
                    candidate = controller.getModel()
                    candidate_url = str(getattr(candidate, "URL", ""))
                    observed_urls.add(candidate_url)
                    if candidate_url == url:
                        desktop.setActiveFrame(frame)
                        component = candidate
                        break
            except Exception:
                component = None
            if component is not None:
                _record(
                    "semantic_document_available",
                    operation="load_file",
                    url=url,
                )
                break
            if outcome.settled and outcome.error is not None:
                raise RuntimeError(
                    f"{type(outcome.error).__name__}: {outcome.error}"
                )
            time.sleep(0.05)
        if component is None:
            raise RuntimeError(
                f"loaded document not observed for URL: {url}; "
                f"observed URLs: {sorted(observed_urls)}"
            )
        try:
            yield component
        except BaseException:
            _close_auxiliary_windows_before_document(
                instance,
                document_window,
            )
            _close_document_semantically(instance, component)
            raise
        else:
            _close_document_semantically(instance, component)

    uitest_class.execute_dialog_through_command = (
        execute_dialog_through_command
    )
    uitest_class.execute_modeless_dialog_through_command = (
        execute_modeless_dialog_through_command
    )
    uitest_class.execute_blocking_action = execute_blocking_action
    uitest_class.execute_dialog_through_action = execute_dialog_through_action
    uitest_class.create_doc_in_start_center = create_doc_in_start_center
    uitest_class.load_file = load_file
