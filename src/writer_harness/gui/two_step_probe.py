from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import time
from typing import Any


HERE = Path(__file__).resolve().parent
HARNESS_DIR = HERE.parent
PROJECT = HARNESS_DIR.parent
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(HERE))
from generation_pipeline.runtime import load_execution_context, select_test_method
from generation_pipeline.apps.libreoffice.writer_gui_batch import (
    DEFAULT_QUALIFIED_SOURCE_PROFILE,
    DEFAULT_TRUSTED_GUI_APP,
    apply_environment_definitions,
    libreoffice_program_dir,
    resolve_libreoffice_executable,
    resolve_libreoffice_process_executable,
    validate_initialized_source_profile,
    validate_macos_gui_app,
)
from generation_pipeline.gui_runtime_safety import (
    alive_pids,
    discover_case_pids,
    matching_executable_pids,
    snapshot_crash_reports,
    verify_runtime_identity,
    wait_for_new_office_crash_reports,
)
from generation_pipeline.ui_control_state_diagnostic import (
    validate_control_diagnostic_plan,
)
from adapted_writer_creation import (
    COMPLETION_RECORD as ADAPTED_WRITER_COMPLETION_RECORD,
    READY_MARKER as ADAPTED_WRITER_READY_MARKER,
    SEMANTIC_COMPLETION_CONDITIONS,
)
RUNS = HERE / "runs"
APP = DEFAULT_TRUSTED_GUI_APP
PROFILE = HARNESS_DIR / "gui-profile"
OFFICIAL_UITEST_PROFILE = HERE / "official-uitest-profile"
GRACEFUL_SHUTDOWN_HELPER = HERE / "graceful_shutdown_uno.py"
QUALIFIED_UITEST_PROFILE = DEFAULT_QUALIFIED_SOURCE_PROFILE
STAGES = [
    "python_started",
    "uno_import_started",
    "uno_imported",
    "uno_context_started",
    "uno_context_created",
]
UITEST_LOG_CHECKS = {
    "pipe_connection_attempted": "OfficeConnection: connecting to: uno:pipe,name=",
    "pipe_connected_checkpoint": "GUI_STARTUP_CHECKPOINT pipe_connected",
    "one_test_run": "Tests run: 1",
    "zero_failures": "Tests failed: 0",
    "zero_errors": "Tests errors: 0",
}
SOURCE_GUI_LOG_CHECKS = {
    "pipe_connection_attempted": "OfficeConnection: connecting to: uno:pipe,name=",
    "one_test_run": "Tests run: 1",
    "zero_failures": "Tests failed: 0",
    "zero_errors": "Tests errors: 0",
}
FULL_GUI_LOG_CHECKS = {
    "pipe_connection_attempted": "OfficeConnection: connecting to: uno:pipe,name=",
    "action_artifacts_checkpoint": "GUI_CHECKPOINT action_artifacts_complete",
    "one_test_run": "Tests run: 1",
    "zero_failures": "Tests failed: 0",
    "zero_errors": "Tests errors: 0",
}
ACTION_GUI_LOG_CHECKS = dict(FULL_GUI_LOG_CHECKS)
MAX_UNO_PIPE_NAME_LENGTH = 80
ACTION_LIBRARY_NAME = "ZZGuiCliHarness"
ACTION_MODULE_NAME = "ActionLauncher"
ACTION_LAUNCHER_SOURCE = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE script:module PUBLIC "-//OpenOffice.org//DTD OfficeDocument 1.0//EN" "module.dtd">
<script:module xmlns:script="http://openoffice.org/2000/script" script:name="ActionLauncher" script:language="StarBasic">REM  *****  BASIC  *****

Sub LaunchActionHelper
    Dim pythonPath As String
    Dim helperPath As String
    Dim requestPath As String
    Dim helperArgs As String

    pythonPath = Environ(&quot;GUI_CLI_LO_PYTHON_BINARY&quot;)
    helperPath = Environ(&quot;GUI_CLI_PROCESS_ACTION_HELPER&quot;)
    requestPath = Environ(&quot;GUI_CLI_ACTION_OUTPUT_DIR&quot;) &amp; &quot;/process_action_request.json&quot;
    helperArgs = Chr(34) &amp; helperPath &amp; Chr(34) &amp; &quot; --request &quot; &amp; Chr(34) &amp; requestPath &amp; Chr(34)
    Shell(pythonPath, 0, helperArgs, False)
End Sub</script:module>"""


def build_pipe_name(run_id: str) -> str:
    raw = "gui_startup_" + run_id
    if len(raw) <= MAX_UNO_PIPE_NAME_LENGTH:
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    head_length = MAX_UNO_PIPE_NAME_LENGTH - len(digest) - 1
    return f"{raw[:head_length].rstrip('_')}_{digest}"


def build_external_writer_action_command(
    expected_test_pids: set[int] | None = None,
) -> list[str]:
    expected = sorted(expected_test_pids or ())
    command = [
        "osascript",
    ]
    if expected:
        command.extend(
            [
                "-e",
                'tell application "System Events"',
                "-e",
                "set expectedPids to {" + ", ".join(map(str, expected)) + "}",
                "-e",
                "set targetProcess to missing value",
                "-e",
                "repeat with candidatePid in expectedPids",
                "-e",
                "try",
                "-e",
                "set targetProcess to first application process whose unix id is candidatePid",
                "-e",
                "exit repeat",
                "-e",
                "end try",
                "-e",
                "end repeat",
                "-e",
                'if targetProcess is missing value then error "test LibreOffice process not found"',
                "-e",
                "set frontmost of targetProcess to true",
                "-e",
                "delay 0.5",
            ]
        )
    else:
        command.extend(
            [
                "-e",
                'tell application "LibreOffice" to activate',
                "-e",
                "delay 0.5",
                "-e",
                'tell application "System Events"',
            ]
        )
    command.extend(
        [
            "-e",
            "set beforeProcess to first application process whose frontmost is true",
            "-e",
            "set beforeName to name of beforeProcess",
            "-e",
            "set beforePid to unix id of beforeProcess",
            "-e",
            'keystroke "n" using command down',
            "-e",
            "delay 0.2",
            "-e",
            "set afterProcess to first application process whose frontmost is true",
            "-e",
            "set afterName to name of afterProcess",
            "-e",
            "set afterPid to unix id of afterProcess",
            "-e",
            "end tell",
            "-e",
            (
                'return beforeName & "|" & (beforePid as text) & "|" & '
                'afterName & "|" & (afterPid as text)'
            ),
        ]
    )
    return command


def parse_external_writer_focus(
    stdout: str, expected_test_pids: set[int]
) -> dict[str, Any]:
    parts = stdout.strip().split("|")
    if len(parts) != 4:
        return {
            "status": "unavailable",
            "error": "unexpected_focus_evidence_format",
            "expected_test_pids": sorted(expected_test_pids),
            "before_keystroke": None,
            "after_keystroke": None,
        }
    try:
        before_pid = int(parts[1])
        after_pid = int(parts[3])
    except ValueError:
        return {
            "status": "unavailable",
            "error": "invalid_frontmost_pid",
            "expected_test_pids": sorted(expected_test_pids),
            "before_keystroke": None,
            "after_keystroke": None,
        }
    before = {
        "name": parts[0],
        "pid": before_pid,
        "matches_test_instance": before_pid in expected_test_pids,
    }
    after = {
        "name": parts[2],
        "pid": after_pid,
        "matches_test_instance": after_pid in expected_test_pids,
    }
    return {
        "status": "observed",
        "error": "",
        "expected_test_pids": sorted(expected_test_pids),
        "before_keystroke": before,
        "after_keystroke": after,
    }


def run_external_writer_action(
    runner: Any = subprocess.run,
    *,
    expected_test_pids: set[int] | None = None,
) -> dict[str, Any]:
    expected = set(expected_test_pids or ())
    command = build_external_writer_action_command(expected)
    started = time.monotonic()
    try:
        completed = runner(
            command,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        focus_evidence = parse_external_writer_focus(
            completed.stdout, expected
        )
        focus_matches = (
            not expected
            or (
                focus_evidence.get("status") == "observed"
                and focus_evidence["before_keystroke"][
                    "matches_test_instance"
                ]
                is True
                and focus_evidence["after_keystroke"][
                    "matches_test_instance"
                ]
                is True
            )
        )
        return {
            "schema_version": 1,
            "action": "macos_command_n",
            "argv": command,
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
            "timed_out": False,
            "duration_seconds": time.monotonic() - started,
            "passed": completed.returncode == 0 and focus_matches,
            "focus_evidence": focus_evidence,
        }
    except subprocess.TimeoutExpired as error:
        return {
            "schema_version": 1,
            "action": "macos_command_n",
            "argv": command,
            "returncode": None,
            "stdout": error.stdout or "",
            "stderr": error.stderr or "",
            "timed_out": True,
            "duration_seconds": time.monotonic() - started,
            "passed": False,
            "focus_evidence": {
                "status": "unavailable",
                "error": "external_action_timed_out",
                "expected_test_pids": sorted(expected),
                "before_keystroke": None,
                "after_keystroke": None,
            },
        }


def attach_adapted_harness_result(
    result: dict[str, Any],
    *,
    run_dir: Path,
    enabled: bool,
    external_action: dict[str, Any] | None,
) -> dict[str, Any]:
    result["adapted_harness"] = enabled
    result["source_method_unchanged"] = True
    if not enabled:
        result["adaptation"] = None
        return result

    ready_path = run_dir / ADAPTED_WRITER_READY_MARKER
    completion_path = run_dir / ADAPTED_WRITER_COMPLETION_RECORD
    completion = (
        json.loads(completion_path.read_text(encoding="utf-8"))
        if completion_path.is_file()
        else None
    )
    checks = {
        "observer_ready": ready_path.is_file(),
        "external_action_passed": (
            isinstance(external_action, dict)
            and external_action.get("passed") is True
        ),
        "semantic_completion_passed": (
            isinstance(completion, dict)
            and completion.get("status") == "passed"
        ),
    }
    result["adaptation"] = {
        "action": "macos_command_n",
        "semantic_completion_conditions": SEMANTIC_COMPLETION_CONDITIONS,
        "checks": checks,
        "external_action": external_action,
        "completion": completion,
    }
    if not all(checks.values()):
        result["passed"] = False
        if result.get("classification") != "source_test_import_failure":
            result["classification"] = "adapted_harness_failure"
            result["first_missing_stage"] = next(
                name for name, passed in checks.items() if not passed
            )
    return result


def attach_intent_observation_result(
    result: dict[str, Any], *, run_dir: Path, requested: bool
) -> dict[str, Any]:
    result["intent_observation_requested"] = requested
    if not requested:
        result["intent_observation"] = None
        return result
    path = run_dir / "intent_gui_observations.json"
    evidence = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    intents = evidence.get("intents", []) if isinstance(evidence, dict) else []
    checks = {
        "evidence_artifact_exists": evidence is not None,
        "source_test_unchanged": (
            isinstance(evidence, dict)
            and evidence.get("source_test_unchanged") is True
        ),
        "all_planned_intents_complete": bool(intents)
        and all(item.get("status") == "evidence_complete" for item in intents),
    }
    result["intent_observation"] = {
        "path": str(path),
        "checks": checks,
        "evidence": evidence,
    }
    if not all(checks.values()):
        result["passed"] = False
        if result.get("classification") == "passed":
            result["classification"] = "intent_observation_failure"
            result["first_missing_stage"] = next(
                name for name, passed in checks.items() if not passed
            )
    return result


def attach_ui_control_diagnostic_result(
    result: dict[str, Any], *, run_dir: Path, requested: bool
) -> dict[str, Any]:
    result["ui_control_diagnostic_requested"] = requested
    path = run_dir / "ui_control_state_diagnostic.json"
    evidence = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    result["ui_control_diagnostic"] = {
        "path": str(path),
        "artifact_exists": evidence is not None,
        "evidence": evidence,
    }
    return result


def attach_source_progress_result(
    result: dict[str, Any], *, run_dir: Path, requested: bool
) -> dict[str, Any]:
    result["source_progress_requested"] = requested
    path = run_dir / "source_progress.json"
    evidence = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    result["source_progress"] = {
        "path": str(path),
        "artifact_exists": evidence is not None,
        "evidence": evidence,
    }
    return result


def attach_connector_result(
    result: dict[str, Any], *, run_dir: Path, requested: bool
) -> dict[str, Any]:
    result["same_app_connector_requested"] = requested
    if not requested:
        result["same_app_connector"] = None
        return result
    path = run_dir / "same_app_connector_complete.json"
    record = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    connector_result = record.get("result") if isinstance(record, dict) else None
    request = (
        connector_result.get("request")
        if isinstance(connector_result, dict)
        else None
    )
    operation_result = (
        isinstance(request, dict)
        and request.get("verification_mode") == "operation_result"
    )
    verification_contract_satisfied = (
        isinstance(connector_result, dict)
        and (
            (
                operation_result
                and connector_result.get("pre_observation") is None
                and connector_result.get("post_observation") is None
                and isinstance(connector_result.get("command_result"), dict)
            )
            or (
                not operation_result
                and isinstance(connector_result.get("post_observation"), dict)
            )
        )
    )
    checks = {
        "connector_artifact_exists": record is not None,
        "connector_execution_passed": (
            isinstance(connector_result, dict)
            and connector_result.get("passed") is True
        ),
        "live_libreoffice_backend": (
            isinstance(connector_result, dict)
            and connector_result.get("backend") == "libreoffice_uno_v1"
        ),
        "verification_contract_satisfied": verification_contract_satisfied,
    }
    result["same_app_connector"] = {
        "path": str(path),
        "checks": checks,
        "record": record,
    }
    if not all(checks.values()):
        result["passed"] = False
        result["classification"] = "same_app_connector_failure"
        result["first_missing_stage"] = next(
            name for name, passed in checks.items() if not passed
        )
    return result


def write_json(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def matching_office_pids(
    app: Path = APP,
    *,
    pipe_name: str | None = None,
    profile: Path | None = None,
) -> set[int]:
    if pipe_name is not None or profile is not None:
        if pipe_name is None or profile is None:
            raise ValueError("pipe_name and profile must be supplied together")
        return discover_case_pids(pipe_name=pipe_name, profile=profile)
    completed = subprocess.run(
        ["ps", "-axo", "pid=,command="],
        check=True,
        capture_output=True,
        text=True,
    )
    app_text = str(app)
    return {
        int(line.lstrip().split(maxsplit=1)[0])
        for line in completed.stdout.splitlines()
        if app_text in line and ("soffice" in line or "/LibreOffice" in line)
    }


def build_open_command(
    pipe_name: str,
    app: Path = APP,
    profile: Path = PROFILE,
    *,
    platform_name: str | None = None,
) -> list[str]:
    profile_arg = "-env:UserInstallation=" + profile.resolve().as_uri()
    arguments = [
        f"--accept=pipe,name={pipe_name};urp",
        "--quickstart=no",
        "--nofirststartwizard",
        "--norestore",
        "--nologo",
        profile_arg,
    ]
    platform_name = platform_name or sys.platform
    if platform_name == "darwin" and app.is_dir():
        return ["open", "-n", str(app), "--args", *arguments]
    return [str(resolve_libreoffice_executable(app)), *arguments]


def default_profile_template(mode: str) -> Path:
    return QUALIFIED_UITEST_PROFILE if mode == "source" else PROFILE


def build_macro_command(
    entry_point: str = "Main", app: Path = APP, profile: Path = PROFILE
) -> list[str]:
    profile_arg = "-env:UserInstallation=" + profile.resolve().as_uri()
    return [
        str(resolve_libreoffice_executable(app)),
        profile_arg,
        f"macro:///Standard.GuiCliLauncher.{entry_point}()",
    ]


def launch_office(
    command: list[str],
    *,
    env: dict[str, str],
    platform_name: str | None = None,
    runner: Any = subprocess.run,
    process_factory: Any = subprocess.Popen,
) -> subprocess.CompletedProcess[str]:
    platform_name = platform_name or sys.platform
    if platform_name == "darwin":
        return runner(command, env=env, capture_output=True, text=True)
    process = process_factory(
        command,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        returncode = process.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 0, "", "")
    return subprocess.CompletedProcess(command, returncode, "", "")


def build_direct_runtime_environment(
    app: Path,
    *,
    base_environment: dict[str, str] | None = None,
) -> dict[str, str]:
    env = dict(base_environment or os.environ)
    executable = resolve_libreoffice_executable(app)
    program = libreoffice_program_dir(app)
    mac_contents = app / "Contents"
    mac_framework = (
        mac_contents / "Frameworks/LibreOfficePython.framework"
    )
    if mac_framework.is_dir():
        resources = mac_contents / "Resources"
        frameworks = mac_contents / "Frameworks"
        python_lib = mac_framework / "Versions/3.12/lib/python3.12"
        python_binary = (
            mac_framework
            / "Versions/3.12/Resources/Python.app/Contents/MacOS/LibreOfficePython"
        )
        env.update(
            {
                "GUI_CLI_LO_PYTHON_BINARY": str(python_binary),
                "UNO_PATH": str(resources),
                "URE_BOOTSTRAP": (
                    "vnd.sun.star.pathname:" + str(resources / "fundamentalrc")
                ),
                "PYTHONHOME": str(mac_framework),
                "PYTHONPATH": os.pathsep.join(
                    [
                        str(resources),
                        str(frameworks),
                        str(python_lib),
                        str(python_lib / "lib-dynload"),
                        str(python_lib / "site-packages"),
                        str(PROJECT / "third_party/python-packages"),
                    ]
                ),
            }
        )
        return env

    fundamentalrc = program / "fundamentalrc"
    uno_module = program / "uno.py"
    pyuno_module = program / "pyuno.so"
    packaged_python = program / "python"
    if packaged_python.is_file():
        python_launcher = packaged_python
        python_executable = (
            program / "python.bin"
            if (program / "python.bin").is_file()
            else packaged_python
        )
    else:
        python_launcher = Path(sys.executable).resolve()
        python_executable = python_launcher
    if (
        not python_launcher.is_file()
        or not fundamentalrc.is_file()
        or not uno_module.is_file()
        or not pyuno_module.is_file()
    ):
        raise ValueError(
            "Linux LibreOffice runtime lacks a usable Python/PyUNO environment: "
            f"{program}"
        )
    inherited_pythonpath = env.get("PYTHONPATH", "")
    python_paths = [
        str(program),
        str(PROJECT / "third_party/python-packages"),
    ]
    if inherited_pythonpath:
        python_paths.append(inherited_pythonpath)
    env.pop("PYTHONHOME", None)
    env.update(
        {
            "GUI_CLI_LO_PYTHON_BINARY": str(python_launcher),
            "GUI_CLI_LO_PYTHON_EXECUTABLE": str(python_executable),
            "UNO_PATH": str(program),
            "URE_BOOTSTRAP": "vnd.sun.star.pathname:" + str(fundamentalrc),
            "PYTHONPATH": os.pathsep.join(python_paths),
            "GUI_CLI_RUNTIME_EXECUTABLE": str(executable),
        }
    )
    return env


def uitest_name_for_selected(
    selected: Any, execution_path: Path | None = None
) -> str:
    return ".".join(
        [
            (
                execution_path.resolve().stem
                if execution_path is not None
                else selected.source_path.stem
            ),
            selected.class_name,
            selected.method_name,
        ]
    )


def prepare_isolated_profile(
    profile_template: Path,
    isolated_profile: Path,
    launcher_profile: Path = PROFILE,
) -> None:
    isolated_profile.mkdir()
    shutil.copytree(profile_template / "user", isolated_profile / "user")
    launcher_source = (
        launcher_profile / "user/basic/Standard/Module1.xba"
    )
    launcher_basic = launcher_profile / "user/basic"
    isolated_basic = isolated_profile / "user/basic"
    for relative in (
        Path("script.xlc"),
        Path("Standard/script.xlb"),
    ):
        destination = isolated_basic / relative
        if destination.is_file():
            continue
        source = launcher_basic / relative
        if not source.is_file():
            raise ValueError(f"launcher Basic metadata is missing: {source}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    standard = isolated_profile / "user/basic/Standard"
    script_index = standard / "script.xlb"
    if not launcher_source.is_file() or not script_index.is_file():
        raise ValueError(
            "profile cannot host isolated Basic launcher: "
            f"launcher={launcher_source}, index={script_index}"
        )
    launcher_text = launcher_source.read_text(encoding="utf-8")
    module_marker = 'script:name="Module1"'
    if module_marker not in launcher_text:
        raise ValueError(f"launcher module marker is missing: {launcher_source}")
    launcher_text = launcher_text.replace(
        module_marker,
        'script:name="GuiCliLauncher"',
        1,
    )
    (standard / "GuiCliLauncher.xba").write_text(
        launcher_text,
        encoding="utf-8",
    )
    index_text = script_index.read_text(encoding="utf-8")
    launcher_element = ' <library:element library:name="GuiCliLauncher"/>'
    if launcher_element not in index_text:
        closing = "</library:library>"
        if closing not in index_text:
            raise ValueError(f"invalid Basic module index: {script_index}")
        index_text = index_text.replace(
            closing,
            launcher_element + "\n" + closing,
            1,
        )
        script_index.write_text(index_text, encoding="utf-8")

    basic = isolated_profile / "user/basic"
    libraries_index = basic / "script.xlc"
    if not libraries_index.is_file():
        raise ValueError(f"invalid Basic library index: {libraries_index}")
    action_library = basic / ACTION_LIBRARY_NAME
    action_library.mkdir()
    (action_library / f"{ACTION_MODULE_NAME}.xba").write_text(
        ACTION_LAUNCHER_SOURCE,
        encoding="utf-8",
    )
    (action_library / "script.xlb").write_text(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        "<!DOCTYPE library:library PUBLIC "
        "\"-//OpenOffice.org//DTD OfficeDocument 1.0//EN\" "
        "\"library.dtd\">\n"
        "<library:library "
        "xmlns:library=\"http://openoffice.org/2000/library\" "
        f"library:name=\"{ACTION_LIBRARY_NAME}\" "
        "library:readonly=\"true\" "
        "library:passwordprotected=\"false\">\n"
        f" <library:element library:name=\"{ACTION_MODULE_NAME}\"/>\n"
        "</library:library>\n",
        encoding="utf-8",
    )
    libraries_text = libraries_index.read_text(encoding="utf-8")
    library_element = (
        f' <library:library library:name="{ACTION_LIBRARY_NAME}" '
        'library:link="false"/>'
    )
    closing = "</library:libraries>"
    if closing not in libraries_text:
        raise ValueError(f"invalid Basic library index: {libraries_index}")
    libraries_index.write_text(
        libraries_text.replace(
            closing,
            library_element + "\n" + closing,
            1,
        ),
        encoding="utf-8",
    )


def stop_pids(pids: set[int], app: Path = APP) -> dict[str, Any]:
    result: dict[str, Any] = {
        "target_pids": sorted(pids),
        "terminate_sent": [],
        "kill_sent": [],
        "remaining": [],
    }
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            result["terminate_sent"].append(pid)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        remaining = alive_pids(pids)
        if not remaining:
            return result
        time.sleep(0.2)
    remaining = alive_pids(pids)
    for pid in remaining:
        try:
            os.kill(pid, signal.SIGKILL)
            result["kill_sent"].append(pid)
        except ProcessLookupError:
            pass
    time.sleep(0.5)
    result["remaining"] = sorted(alive_pids(pids))
    return result


def request_graceful_shutdown(
    *,
    pipe_name: str,
    pids: set[int],
    env: dict[str, str],
    timeout_seconds: float = 15.0,
) -> dict[str, Any]:
    python_executable = env.get("GUI_CLI_LO_PYTHON_EXECUTABLE")
    if not python_executable:
        return {
            "requested": False,
            "passed": False,
            "reason": "runtime_python_unavailable",
            "remaining": sorted(alive_pids(pids)),
        }
    try:
        completed = subprocess.run(
            [
                python_executable,
                str(GRACEFUL_SHUTDOWN_HELPER),
                "--pipe-name",
                pipe_name,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=min(timeout_seconds, 10.0),
        )
    except subprocess.TimeoutExpired as error:
        return {
            "requested": True,
            "passed": False,
            "reason": "request_timeout",
            "stdout": error.stdout if isinstance(error.stdout, str) else "",
            "stderr": error.stderr if isinstance(error.stderr, str) else "",
            "remaining": sorted(alive_pids(pids)),
        }
    deadline = time.monotonic() + timeout_seconds
    remaining = alive_pids(pids)
    while completed.returncode == 0 and remaining and time.monotonic() < deadline:
        time.sleep(0.2)
        remaining = alive_pids(pids)
    return {
        "requested": True,
        "passed": completed.returncode == 0 and not remaining,
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "remaining": sorted(remaining),
    }


def attach_runtime_safety_result(
    result: dict[str, Any],
    *,
    runtime_identity: dict[str, Any],
    crash_reports: list[dict[str, Any]],
) -> dict[str, Any]:
    checks = {
        "runtime_identity_exact": runtime_identity.get("passed") is True,
        "no_correlated_crash_report": not crash_reports,
        "teardown_complete": not result.get("cleanup", {}).get("remaining"),
    }
    result["runtime_safety"] = {
        "checks": checks,
        "runtime_identity": runtime_identity,
        "crash_reports": crash_reports,
    }
    if not all(checks.values()):
        result["passed"] = False
        result["classification"] = "runtime_safety_failure"
        result["first_missing_stage"] = next(
            name for name, passed in checks.items() if not passed
        )
    return result


def build_result(
    *,
    run_dir: Path,
    mode: str,
    open_returncode: int,
    macro_returncode: int | None,
    macro_timed_out: bool,
    timed_out: bool,
    runner_returncode: int | None,
    cleanup: dict[str, Any],
    duration_seconds: float,
    open_stderr: str,
    macro_stderr: str,
    parent_mode: str = "shell",
    expected_test_symbol: str | None = None,
) -> dict[str, Any]:
    shell_started = (run_dir / "shell_started.txt").is_file()
    basic_direct_started = (run_dir / "basic_direct_started.txt").is_file()
    startup_started = shell_started if parent_mode == "shell" else basic_direct_started
    observed = [stage for stage in STAGES if (run_dir / f"{stage}.json").is_file()]
    first_missing = None
    uitest_checks: dict[str, bool] | None = None
    source_import_failure = False
    if mode == "uno":
        first_missing = next((stage for stage in STAGES if stage not in observed), None)
        mode_passed = first_missing is None
    else:
        log_path = run_dir / "gui_test.log"
        log = log_path.read_text(encoding="utf-8") if log_path.is_file() else ""
        source_import_failure = mode == "source" and "Traceback (most recent call last)" in log and (
            "ImportError:" in log or "ModuleNotFoundError:" in log
        )
        if mode == "uitest":
            expected_log_checks = UITEST_LOG_CHECKS
        elif mode == "source":
            expected_log_checks = SOURCE_GUI_LOG_CHECKS
        elif mode == "actions":
            expected_log_checks = ACTION_GUI_LOG_CHECKS
        else:
            expected_log_checks = FULL_GUI_LOG_CHECKS
        uitest_checks = {
            name: marker in log for name, marker in expected_log_checks.items()
        }
        if mode in {"actions", "full"}:
            manifest_path = run_dir / "gui_artifact_manifest.json"
            expected_artifacts = 3 if mode == "actions" else 4
            artifact_checks = {
                "artifact_manifest": manifest_path.is_file(),
                "expected_odt_artifacts": len(
                    list((run_dir / "artifacts").glob("*.odt"))
                )
                == expected_artifacts,
            }
            if expected_test_symbol is not None and manifest_path.is_file():
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                artifact_checks["exact_test_symbol"] = (
                    manifest.get("test_symbol") == expected_test_symbol
                )
            uitest_checks.update(artifact_checks)
        first_missing = next(
            (name for name, passed in uitest_checks.items() if not passed), None
        )
        mode_passed = all(uitest_checks.values())
        if source_import_failure:
            first_missing = "source_test_imported"

    passed = (
        open_returncode == 0
        and macro_returncode == 0
        and not macro_timed_out
        and startup_started
        and not timed_out
        and runner_returncode == 0
        and mode_passed
        and not cleanup["remaining"]
    )
    source_test_passed = mode == "source" and passed
    classification = "passed" if passed else "two_step_startup_failure"
    if source_import_failure:
        classification = "source_test_import_failure"
    elif (
        mode == "source"
        and timed_out
        and startup_started
        and open_returncode == 0
        and macro_returncode == 0
        and not macro_timed_out
        and isinstance(uitest_checks, dict)
        and uitest_checks.get("pipe_connection_attempted") is True
    ):
        classification = "source_test_timeout"
    return {
        "schema_version": 1,
        "mode": mode,
        "parent_mode": parent_mode,
        "passed": passed,
        "source_test_passed": source_test_passed,
        "classification": classification,
        "open_returncode": open_returncode,
        "macro_returncode": macro_returncode,
        "macro_timed_out": macro_timed_out,
        "shell_started": shell_started,
        "basic_direct_started": basic_direct_started,
        "timed_out": timed_out,
        "runner_returncode": runner_returncode,
        "duration_seconds": duration_seconds,
        "observed_stages": observed,
        "uitest_checks": uitest_checks,
        "first_missing_stage": first_missing,
        "cleanup": cleanup,
        "open_stderr": open_stderr,
        "macro_stderr": macro_stderr,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    parser.add_argument(
        "--mode",
        choices=("uno", "uitest", "source", "actions", "full"),
        default="uno",
    )
    parser.add_argument(
        "--parent-mode", choices=("shell", "direct"), default="shell"
    )
    parser.add_argument("--lo-app", type=Path, default=APP)
    parser.add_argument(
        "--source-root",
        type=Path,
        default=Path(
            os.environ.get(
                "GUI_CLI_LO_SOURCE_ROOT",
                str(PROJECT / "third_party/LibreOffice-core"),
            )
        ),
    )
    parser.add_argument("--profile-template", type=Path)
    parser.add_argument("--gui-test", type=Path)
    parser.add_argument("--evidence-test", type=Path)
    parser.add_argument("--test-symbol")
    parser.add_argument("--execution-context", type=Path)
    parser.add_argument("--intent-observation-plan", type=Path)
    parser.add_argument("--ui-control-diagnostic-plan", type=Path)
    parser.add_argument("--probe-script-provider", action="store_true")
    parser.add_argument("--connector-request", type=Path)
    parser.add_argument("--adapted-writer-creation", action="store_true")
    parser.add_argument(
        "--action-mode",
        choices=("journal_only", "crash_safe_contracts"),
        default="journal_only",
    )
    parser.add_argument("--control-action-contracts", action="store_true")
    parser.add_argument(
        "--external-writer-timeout-seconds", type=int, default=90
    )
    parser.add_argument("--startup-wait-seconds", type=int, default=12)
    parser.add_argument("--probe-timeout-seconds", type=int, default=30)
    parser.add_argument(
        "--define",
        action="append",
        default=[],
        help="pass a qualified NAME=VALUE build definition to the source test",
    )
    args = parser.parse_args()
    action_mode = (
        "crash_safe_contracts"
        if args.control_action_contracts
        else args.action_mode
    )
    if not args.run_id.replace("_", "").isalnum():
        parser.error("--run-id must contain only letters, numbers, underscores")
    if args.adapted_writer_creation and (
        args.mode != "source" or args.parent_mode != "direct"
    ):
        parser.error(
            "--adapted-writer-creation requires source/direct mode"
        )
    if action_mode == "crash_safe_contracts" and (
        args.mode != "source" or args.parent_mode != "direct"
    ):
        parser.error(
            "--control-action-contracts requires source/direct mode"
        )
    if args.probe_script_provider and (
        args.mode != "uno" or args.parent_mode != "direct"
    ):
        parser.error("--probe-script-provider requires uno/direct mode")
    if args.connector_request is not None and (
        args.mode != "uno" or args.parent_mode != "direct"
    ):
        parser.error("--connector-request requires uno/direct mode")
    if args.external_writer_timeout_seconds <= 0:
        parser.error("--external-writer-timeout-seconds must be positive")
    if (
        args.intent_observation_plan is not None
        and args.ui_control_diagnostic_plan is not None
    ):
        parser.error(
            "intent and UI-control trace plans cannot be combined in one run"
        )
    app = args.lo_app.resolve()
    try:
        resolve_libreoffice_executable(app)
        runtime_process_executable = resolve_libreoffice_process_executable(app)
    except ValueError as error:
        parser.error(str(error))
    profile_template = (
        args.profile_template.resolve()
        if args.profile_template is not None
        else default_profile_template(args.mode).resolve()
    )
    if not (profile_template / "user").is_dir():
        parser.error(
            f"profile template must contain a user directory: {profile_template}"
        )
    runtime_qualification = None
    if args.parent_mode == "direct":
        try:
            runtime_qualification = {
                "app": validate_macos_gui_app(app),
            }
            if args.mode == "source":
                runtime_qualification["profile"] = (
                    validate_initialized_source_profile(profile_template)
                )
        except ValueError as error:
            parser.error(str(error))

    run_dir = RUNS / args.run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    selected = None
    context = None
    if args.gui_test is not None or args.test_symbol is not None:
        if args.gui_test is None or args.test_symbol is None:
            parser.error("--gui-test and --test-symbol must be supplied together")
        selected = select_test_method(args.gui_test.resolve(), args.test_symbol)
    if args.execution_context is not None:
        context = load_execution_context(args.execution_context.resolve())
        if selected is None:
            parser.error("--execution-context requires exact GUI test selection")
        if context["source_test"] != {
            "path": str(selected.source_path),
            "test_symbol": selected.symbol,
        }:
            parser.error("GUI selection does not match Execution Context")
    source_root = args.source_root.resolve()
    if args.mode == "source":
        if not (source_root / "uitest/test_main.py").is_file():
            parser.error(f"LibreOffice source root is invalid: {source_root}")
        if selected is None:
            parser.error("source mode requires exact GUI test selection")
        try:
            selected.source_path.relative_to(source_root)
        except ValueError:
            parser.error(
                "selected GUI test is outside LibreOffice source root: "
                f"{selected.source_path}"
            )
    intent_plan = None
    if args.intent_observation_plan is not None:
        if selected is None or args.mode != "source":
            parser.error(
                "--intent-observation-plan requires source mode and exact GUI selection"
            )
        plan_path = args.intent_observation_plan.resolve()
        if not plan_path.is_file():
            parser.error(f"intent observation plan does not exist: {plan_path}")
        intent_plan = json.loads(plan_path.read_text(encoding="utf-8"))
        if (
            Path(intent_plan.get("source_path", "")).resolve()
            != selected.source_path
            or intent_plan.get("selected_test_symbol") != selected.symbol
        ):
            parser.error("intent observation plan does not match GUI selection")
    control_diagnostic_plan = None
    if args.ui_control_diagnostic_plan is not None:
        if selected is None or args.mode != "source":
            parser.error(
                "--ui-control-diagnostic-plan requires source mode and exact GUI selection"
            )
        control_plan_path = args.ui_control_diagnostic_plan.resolve()
        if not control_plan_path.is_file():
            parser.error(
                f"UI-control diagnostic plan does not exist: {control_plan_path}"
            )
        try:
            control_diagnostic_plan = validate_control_diagnostic_plan(
                json.loads(control_plan_path.read_text(encoding="utf-8")),
                plan_path=control_plan_path,
            )
        except ValueError as error:
            parser.error(str(error))
        if (
            Path(control_diagnostic_plan["source_path"]).resolve()
            != selected.source_path
            or control_diagnostic_plan["symbol"] != selected.symbol
        ):
            parser.error("UI-control diagnostic plan does not match GUI selection")

    isolated_profile = run_dir / "profile"
    prepare_isolated_profile(
        profile_template,
        isolated_profile,
    )
    pipe_name = build_pipe_name(args.run_id)
    env = os.environ.copy()
    env.update(
        {
            "GUI_CLI_ACTION_OUTPUT_DIR": str(run_dir.resolve()),
            "GUI_CLI_ACTION_PIPE": pipe_name,
            "GUI_CLI_PROJECT_ROOT": str(PROJECT),
            "GUI_CLI_LO_SOURCE_ROOT": str(source_root),
            "GUI_CLI_SHELL_UITEST_LAUNCHER": str(
                PROJECT
                / "writer_harness/run_gui_test_from_office.sh"
            ),
            "GUI_CLI_UNO_PROBE": str(HERE / "probe_uno.py"),
            "GUI_CLI_UITEST_BOOTSTRAP": str(
                PROJECT / "writer_harness/gui_test_bootstrap.py"
            ),
            "LO_RUNNING_UI_TEST": "1",
        }
    )
    try:
        apply_environment_definitions(env, args.define)
    except ValueError as error:
        parser.error(str(error))
    if args.adapted_writer_creation:
        env["GUI_CLI_ADAPTED_WRITER_CREATION"] = "1"
        env["GUI_CLI_EXTERNAL_WRITER_TIMEOUT_SECONDS"] = str(
            args.external_writer_timeout_seconds
        )
    if args.gui_test is not None:
        evidence_test = (
            args.evidence_test.resolve()
            if args.evidence_test is not None
            else args.gui_test.resolve()
        )
        if not evidence_test.is_file():
            parser.error(f"evidence test does not exist: {evidence_test}")
        env["GUI_CLI_TEST_FILE"] = str(evidence_test)
        env["GUI_CLI_TEST_SYMBOL"] = args.test_symbol
        env["GUI_CLI_SOURCE_TEST_PATH"] = str(selected.source_path)
        if args.mode == "source":
            env["GUI_CLI_INSTALLED_UITEST_COMPAT"] = "1"
            env["GUI_CLI_CONTROL_ACTION_JOURNAL"] = "1"
            if action_mode == "crash_safe_contracts":
                env["GUI_CLI_CONTROL_ACTION_CONTRACTS"] = "1"
        env["UITEST_TEST_NAME"] = uitest_name_for_selected(
            selected, evidence_test
        )
    if args.intent_observation_plan is not None:
        env["GUI_CLI_INTENT_OBSERVATION_PLAN"] = str(
            args.intent_observation_plan.resolve()
        )
    if args.ui_control_diagnostic_plan is not None:
        env["GUI_CLI_UI_CONTROL_DIAGNOSTIC_PLAN"] = str(
            args.ui_control_diagnostic_plan.resolve()
        )
    if args.mode == "uno":
        if args.parent_mode == "shell":
            env["GUI_CLI_STARTUP_PROBE_DIR"] = str(run_dir.resolve())
        if args.probe_script_provider:
            env["GUI_CLI_PROBE_SCRIPT_PROVIDER"] = "1"
        if args.connector_request is not None:
            request_path = args.connector_request.resolve()
            if not request_path.is_file():
                parser.error(f"connector request does not exist: {request_path}")
            env["GUI_CLI_CONNECTOR_REQUEST"] = str(request_path)
    else:
        env["GUI_CLI_UITEST_MODE"] = (
            "startup" if args.mode == "uitest" else "full"
        )
        if args.mode == "actions":
            env["GUI_CLI_ACTION_SCOPE"] = "actions"
    if args.parent_mode == "direct":
        try:
            env = build_direct_runtime_environment(
                app,
                base_environment=env,
            )
        except ValueError as error:
            parser.error(str(error))
        env.update(
            {
                "GUI_CLI_PROCESS_ACTION_HELPER": str(
                    HERE / "process_action_helper.py"
                ),
                "GUI_CLI_DIRECT_UITEST_LOG": "1",
            }
        )
        if args.mode != "uno":
            env["GUI_CLI_REQUIRE_BOOTSTRAP_CLEANUP"] = "1"
    open_command = build_open_command(pipe_name, app, isolated_profile)
    if args.parent_mode == "direct":
        entry_point = "DirectProbe" if args.mode == "uno" else "DirectUITest"
    else:
        entry_point = "Main"
    macro_command = build_macro_command(entry_point, app, isolated_profile)
    crash_report_root = Path.home() / "Library/Logs/DiagnosticReports"
    crash_reports_before = snapshot_crash_reports(crash_report_root)
    runtime_pids_before = matching_executable_pids(runtime_process_executable)
    if runtime_pids_before:
        parser.error(
            "trusted GUI runtime is already active; refusing an ambiguous run: "
            + ",".join(map(str, sorted(runtime_pids_before)))
        )
    write_json(
        run_dir / "attempt.json",
        {
            "started_at": datetime.now(timezone.utc).isoformat(),
            "startup_wait_seconds": args.startup_wait_seconds,
            "probe_timeout_seconds": args.probe_timeout_seconds,
            "mode": args.mode,
            "parent_mode": args.parent_mode,
            "runtime_app": str(app),
            "runtime_executable": str(runtime_process_executable),
            "source_root": str(source_root),
            "profile_template": str(profile_template),
            "open_command": open_command,
            "macro_command": macro_command,
            "historical_pattern": "open app first, invoke macro second",
            "isolated_profile": str(isolated_profile),
            "gui_test": str(args.gui_test.resolve()) if args.gui_test else None,
            "evidence_test": (
                str(args.evidence_test.resolve()) if args.evidence_test else None
            ),
            "test_symbol": args.test_symbol,
            "execution_context": (
                str(args.execution_context.resolve())
                if args.execution_context
                else None
            ),
            "intent_observation_plan": (
                str(args.intent_observation_plan.resolve())
                if args.intent_observation_plan
                else None
            ),
            "intent_observation_source_sha256": (
                intent_plan.get("source_sha256") if intent_plan else None
            ),
            "ui_control_diagnostic_plan": (
                str(args.ui_control_diagnostic_plan.resolve())
                if args.ui_control_diagnostic_plan
                else None
            ),
            "ui_control_diagnostic_source_sha256": (
                control_diagnostic_plan.get("source_sha256")
                if control_diagnostic_plan
                else None
            ),
            "context_task_id": context["task_id"] if context else None,
            "adapted_harness": args.adapted_writer_creation,
            "installed_uitest_compat": (
                env.get("GUI_CLI_INSTALLED_UITEST_COMPAT") == "1"
            ),
            "source_progress_enabled": (
                args.mode == "source"
                and args.intent_observation_plan is None
                and args.ui_control_diagnostic_plan is None
            ),
            "bootstrap_cleanup_required": (
                env.get("GUI_CLI_REQUIRE_BOOTSTRAP_CLEANUP") == "1"
            ),
            "control_action_journal_enabled": (
                env.get("GUI_CLI_CONTROL_ACTION_JOURNAL") == "1"
            ),
            "control_action_contracts_enabled": (
                env.get("GUI_CLI_CONTROL_ACTION_CONTRACTS") == "1"
            ),
            "action_mode": action_mode,
            "source_method_unchanged": True,
            "semantic_completion_conditions": (
                SEMANTIC_COMPLETION_CONDITIONS
                if args.adapted_writer_creation
                else []
            ),
            "lo_running_ui_test": env["LO_RUNNING_UI_TEST"],
            "probe_script_provider": args.probe_script_provider,
            "runtime_qualification": runtime_qualification,
            "connector_request": (
                str(args.connector_request.resolve())
                if args.connector_request is not None
                else None
            ),
        },
    )

    started = time.monotonic()
    open_result = launch_office(open_command, env=env)
    case_pids: set[int] = set()
    allowed_runtime_executables = [
        path
        for path in (runtime_process_executable.parent / "oosplash",)
        if path.is_file()
    ]
    runtime_identity = verify_runtime_identity(
        runtime_process_executable,
        case_pids,
        allowed_executables=allowed_runtime_executables,
    )
    macro_returncode = None
    macro_stderr = ""
    macro_timed_out = False
    if open_result.returncode == 0:
        time.sleep(args.startup_wait_seconds)
        case_pids = matching_office_pids(
            app,
            pipe_name=pipe_name,
            profile=isolated_profile,
        )
        runtime_identity = verify_runtime_identity(
            runtime_process_executable,
            case_pids,
            allowed_executables=allowed_runtime_executables,
        )
        write_json(run_dir / "runtime_identity.json", runtime_identity)
        if runtime_identity["passed"] is True:
            try:
                macro_result = subprocess.run(
                    macro_command,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                macro_returncode = macro_result.returncode
                macro_stderr = macro_result.stderr
                if macro_returncode == 0 and entry_point == "DirectUITest":
                    (run_dir / "macro_dispatch_returned.txt").write_text(
                        "macro_dispatch_returned\n",
                        encoding="utf-8",
                    )
            except subprocess.TimeoutExpired as error:
                macro_timed_out = True
                if isinstance(error.stderr, str):
                    macro_stderr = error.stderr
    write_json(run_dir / "runtime_identity.json", runtime_identity)
    exit_file = run_dir / "exit_code.txt"
    if args.parent_mode == "direct" and args.mode == "uno":
        completion_file = run_dir / (
            "same_app_connector_complete.json"
            if args.connector_request is not None
            else "uno_context_created.json"
        )
    elif args.parent_mode == "direct":
        completion_file = run_dir / "direct_child_returned.txt"
    else:
        completion_file = exit_file
    runtime_stop = runtime_identity["passed"] is not True
    deadline = time.monotonic() + args.probe_timeout_seconds
    external_action = None
    while (
        not runtime_stop
        and not completion_file.is_file()
        and time.monotonic() < deadline
    ):
        if (
            args.adapted_writer_creation
            and external_action is None
            and (run_dir / ADAPTED_WRITER_READY_MARKER).is_file()
        ):
            external_action = run_external_writer_action(
                expected_test_pids=case_pids
            )
            write_json(run_dir / "external_writer_action.json", external_action)
            if external_action["passed"] is not True:
                break
        time.sleep(0.2)
    timed_out = not runtime_stop and not completion_file.is_file()

    returncode = None
    if exit_file.is_file():
        try:
            returncode = int(exit_file.read_text().strip())
        except ValueError:
            pass
    elif args.parent_mode == "direct" and not timed_out:
        returncode = 0
    case_pids |= matching_office_pids(
        app,
        pipe_name=pipe_name,
        profile=isolated_profile,
    )
    graceful_shutdown = request_graceful_shutdown(
        pipe_name=pipe_name,
        pids=case_pids,
        env=env,
    )
    cleanup = stop_pids(alive_pids(case_pids), app)
    cleanup["graceful_shutdown"] = graceful_shutdown
    cleanup["target_pids"] = sorted(case_pids)
    crash_reports = wait_for_new_office_crash_reports(
        crash_report_root,
        crash_reports_before,
        target_pids=case_pids,
    )
    identity_residual = (
        matching_executable_pids(runtime_process_executable)
        - runtime_pids_before
    )
    if identity_residual:
        identity_cleanup = stop_pids(identity_residual, app)
        cleanup["target_pids"] = sorted(
            set(cleanup["target_pids"]) | set(identity_cleanup["target_pids"])
        )
        cleanup["terminate_sent"] = sorted(
            set(cleanup["terminate_sent"])
            | set(identity_cleanup["terminate_sent"])
        )
        cleanup["kill_sent"] = sorted(
            set(cleanup["kill_sent"]) | set(identity_cleanup["kill_sent"])
        )
        cleanup["remaining"] = sorted(
            set(cleanup["remaining"]) | set(identity_cleanup["remaining"])
        )
        cleanup["identity_discovered_pids"] = sorted(identity_residual)
    write_json(run_dir / "crash_reports.json", {"reports": crash_reports})
    result = build_result(
        run_dir=run_dir,
        mode=args.mode,
        open_returncode=open_result.returncode,
        macro_returncode=macro_returncode,
        macro_timed_out=macro_timed_out,
        timed_out=timed_out,
        runner_returncode=returncode,
        cleanup=cleanup,
        duration_seconds=time.monotonic() - started,
        open_stderr=open_result.stderr,
        macro_stderr=macro_stderr,
        parent_mode=args.parent_mode,
        expected_test_symbol=(
            context["source_test"]["test_symbol"] if context else None
        ),
    )
    result = attach_runtime_safety_result(
        result,
        runtime_identity=runtime_identity,
        crash_reports=crash_reports,
    )
    result = attach_adapted_harness_result(
        result,
        run_dir=run_dir,
        enabled=args.adapted_writer_creation,
        external_action=external_action,
    )
    result = attach_intent_observation_result(
        result,
        run_dir=run_dir,
        requested=args.intent_observation_plan is not None,
    )
    result = attach_ui_control_diagnostic_result(
        result,
        run_dir=run_dir,
        requested=args.ui_control_diagnostic_plan is not None,
    )
    result = attach_source_progress_result(
        result,
        run_dir=run_dir,
        requested=(
            args.mode == "source"
            and args.intent_observation_plan is None
            and args.ui_control_diagnostic_plan is None
        ),
    )
    result = attach_connector_result(
        result,
        run_dir=run_dir,
        requested=args.connector_request is not None,
    )
    write_json(run_dir / "probe_result.json", result)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
