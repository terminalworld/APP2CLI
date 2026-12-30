from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import signal
import threading
import time
from typing import Any, Callable


@dataclass(frozen=True)
class ProcessActionResult:
    action_id: int
    pid: int
    request_returned: bool
    completion_basis: str


def _pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class ProcessActionBoundary:
    def __init__(
        self,
        context: Any,
        output_dir: Path,
        *,
        pipe_name: str,
        timeout_seconds: float,
        return_grace_seconds: float,
        poll_seconds: float,
        evidence_directory_name: str = "process_actions",
    ):
        if not pipe_name:
            raise ValueError("process action boundary requires a pipe name")
        if timeout_seconds <= 0:
            raise ValueError("process action timeout must be positive")
        if return_grace_seconds < 0:
            raise ValueError("process action return grace cannot be negative")
        if poll_seconds <= 0:
            raise ValueError("process action poll interval must be positive")
        if not evidence_directory_name.replace("_", "").isalnum():
            raise ValueError("process action evidence directory is invalid")
        self._context = context
        self._output_dir = output_dir.resolve()
        self._pipe_name = pipe_name
        self._timeout_seconds = timeout_seconds
        self._return_grace_seconds = return_grace_seconds
        self._poll_seconds = poll_seconds
        self._evidence_directory_name = evidence_directory_name
        self._lock = threading.Lock()
        self._next_id = 0

    def _new_action_id(self) -> int:
        value = self._next_id
        self._next_id += 1
        return value

    def _runtime_pids(self) -> set[int]:
        identity = json.loads(
            (self._output_dir / "runtime_identity.json").read_text(
                encoding="utf-8"
            )
        )
        if identity.get("passed") is not True:
            raise RuntimeError("process action runtime identity is not qualified")
        return set(map(int, identity["runtime_pids"]))

    def _launch_from_soffice(self) -> None:
        factory = self._context.getValueByName(
            "/singletons/com.sun.star.script.provider."
            "theMasterScriptProviderFactory"
        )
        provider = factory.createScriptProvider("")
        launcher = provider.getScript(
            "vnd.sun.star.script:ZZGuiCliHarness.ActionLauncher."
            "LaunchActionHelper?language=Basic&location=application"
        )
        launcher.invoke((), (), ())

    def _stop(self, pid: int) -> None:
        if not _pid_exists(pid):
            return
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and _pid_exists(pid):
            time.sleep(self._poll_seconds)
        if _pid_exists(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                return
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and _pid_exists(pid):
                time.sleep(self._poll_seconds)
        if _pid_exists(pid):
            raise RuntimeError("process action helper could not be terminated")

    def execute(
        self,
        *,
        control_path: str,
        action: str,
        parameters: dict[str, Any],
        postcondition: Callable[[], bool] | None,
        allow_request_return: bool = False,
        defer_to_source_oracle: bool = False,
        request_operation: str = "execute_action",
    ) -> ProcessActionResult:
        if request_operation not in {"execute_action", "close_document"}:
            raise ValueError(
                f"unsupported process action operation: {request_operation}"
            )

        with self._lock:
            action_id = self._new_action_id()
            evidence_dir = self._output_dir / self._evidence_directory_name
            evidence_dir.mkdir(exist_ok=True)
            stem = f"action_{action_id:04d}"
            started_path = evidence_dir / f"{stem}_started.json"
            returned_path = evidence_dir / f"{stem}_returned.json"
            stages_path = evidence_dir / f"{stem}_stages.jsonl"
            error_path = evidence_dir / f"{stem}_error.json"
            request_record = evidence_dir / f"{stem}_request.json"
            request = {
                "schema_version": 1,
                "operation": request_operation,
                "pipe_name": self._pipe_name,
                "control_path": control_path,
                "action": action,
                "parameters": parameters,
                "started_marker": str(started_path),
                "returned_marker": str(returned_path),
                "stages_journal": str(stages_path),
                "error_marker": str(error_path),
            }
            request_record.write_text(
                json.dumps(request, ensure_ascii=False, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            (self._output_dir / "process_action_request.json").write_text(
                json.dumps(request, ensure_ascii=False, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            pid = None
            try:
                self._launch_from_soffice()
                deadline = time.monotonic() + self._timeout_seconds
                while time.monotonic() < deadline and not started_path.is_file():
                    time.sleep(self._poll_seconds)
                if not started_path.is_file():
                    raise RuntimeError("process action helper did not start")
                started = json.loads(started_path.read_text(encoding="utf-8"))
                pid = int(started["pid"])
                runtime_pids = self._runtime_pids()
                if int(started["parent_pid"]) not in runtime_pids:
                    raise RuntimeError(
                        "process action helper parent is not a qualified soffice"
                    )
                configured_python = Path(
                    os.environ.get(
                        "GUI_CLI_LO_PYTHON_EXECUTABLE",
                        os.environ["GUI_CLI_LO_PYTHON_BINARY"],
                    )
                ).resolve()
                if Path(str(started["executable"])).resolve() != configured_python:
                    raise RuntimeError("process action helper executable identity mismatch")

                observed = False
                returned_observed_at = None
                dispatched_observed_at = None
                while time.monotonic() < deadline:
                    if postcondition is not None and postcondition():
                        observed = True
                        break
                    if error_path.is_file():
                        break
                    if returned_path.is_file():
                        if returned_observed_at is None:
                            returned_observed_at = time.monotonic()
                        if allow_request_return and (
                            postcondition is None
                            or time.monotonic() - returned_observed_at
                            >= self._return_grace_seconds
                        ):
                            break
                    if defer_to_source_oracle and stages_path.is_file():
                        stages = stages_path.read_text(
                            encoding="utf-8", errors="replace"
                        )
                        if '"stage": "action_dispatch_started"' in stages:
                            if dispatched_observed_at is None:
                                dispatched_observed_at = time.monotonic()
                            if (
                                time.monotonic() - dispatched_observed_at
                                >= self._return_grace_seconds
                            ):
                                break
                    time.sleep(self._poll_seconds)
                request_returned = returned_path.is_file()
                dispatch_started = dispatched_observed_at is not None
                if (
                    not observed
                    and not (allow_request_return and request_returned)
                    and not (defer_to_source_oracle and dispatch_started)
                ):
                    if error_path.is_file():
                        error = json.loads(error_path.read_text(encoding="utf-8"))
                        raise RuntimeError(
                            "process action helper failed: "
                            + str(error.get("error", "unknown error"))
                        )
                    raise RuntimeError(
                        "process action semantic postcondition was not observed"
                    )

                if observed:
                    return_deadline = time.monotonic() + self._return_grace_seconds
                    while (
                        time.monotonic() < return_deadline
                        and not returned_path.is_file()
                    ):
                        time.sleep(self._poll_seconds)
                    request_returned = returned_path.is_file()
                return ProcessActionResult(
                    action_id=action_id,
                    pid=pid,
                    request_returned=request_returned,
                    completion_basis=(
                        "semantic_post_state_and_process_teardown"
                        if observed
                        else (
                            "request_return_and_process_teardown"
                            if request_returned
                            else "dispatch_started_and_process_teardown_"
                            "deferred_to_source_oracle"
                        )
                    ),
                )
            finally:
                if pid is not None:
                    self._stop(pid)
