#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from typing import Iterable
import xml.etree.ElementTree as ET

PROJECT = Path(__file__).resolve().parents[2]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))

from generation_pipeline.apps.libreoffice.writer_gui_batch import (
    apply_environment_definitions,
    libreoffice_program_dir,
    resolve_libreoffice_executable,
)


HERE = Path(__file__).resolve().parent
DEFAULT_RUNS = HERE / "runs" / "upstream_linux"
OBSERVER_BOOTSTRAP = HERE / "official_uitest_observer_bootstrap.py"
OOR_NAMESPACE = "http://openoffice.org/2001/registry"
_PROFILE_PROPERTY = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def normalize_official_test_symbol(gui_test: Path, test_symbol: str) -> str:
    parts = test_symbol.split(".")
    if len(parts) == 2 and all(parts):
        return f"{gui_test.stem}.{test_symbol}"
    if len(parts) >= 3 and parts[0] == gui_test.stem and all(parts):
        return test_symbol
    raise ValueError(
        "--test-symbol must be Class.method or module.Class.method "
        f"for {gui_test.name}"
    )


def parse_session_environment(text: str) -> dict[str, str]:
    allowed = {
        "DBUS_SESSION_BUS_ADDRESS",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "XAUTHORITY",
        "XDG_RUNTIME_DIR",
    }
    result: dict[str, str] = {}
    for line in text.splitlines():
        name, separator, value = line.partition("=")
        if separator and name in allowed and value:
            result[name] = value
    return result


def user_session_environment() -> dict[str, str]:
    completed = subprocess.run(
        ["systemctl", "--user", "show-environment"],
        check=True,
        capture_output=True,
        text=True,
    )
    return parse_session_environment(completed.stdout)


def apply_profile_settings(
    registry_path: Path, settings: Iterable[str]
) -> dict[str, str]:
    parsed: dict[str, str] = {}
    values = list(settings)
    if not values:
        return parsed
    tree = ET.parse(registry_path)
    root = tree.getroot()
    path_key = f"{{{OOR_NAMESPACE}}}path"
    name_key = f"{{{OOR_NAMESPACE}}}name"
    operation_key = f"{{{OOR_NAMESPACE}}}op"
    for setting in values:
        identity, separator, value = setting.partition("=")
        path, property_separator, property_name = identity.rpartition("#")
        if (
            not separator
            or not property_separator
            or not path.startswith("/org.openoffice.")
            or not _PROFILE_PROPERTY.fullmatch(property_name)
            or not value
        ):
            raise ValueError(f"invalid profile setting: {setting}")
        item = next(
            (node for node in root.findall("item") if node.get(path_key) == path),
            None,
        )
        if item is None:
            item = ET.SubElement(root, "item", {path_key: path})
        prop = next(
            (
                node
                for node in item.findall("prop")
                if node.get(name_key) == property_name
            ),
            None,
        )
        if prop is None:
            prop = ET.SubElement(
                item,
                "prop",
                {name_key: property_name, operation_key: "fuse"},
            )
        value_node = prop.find("value")
        if value_node is None:
            value_node = ET.SubElement(prop, "value")
        value_node.text = value
        parsed[f"{path}#{property_name}"] = value
    ET.register_namespace("oor", OOR_NAMESPACE)
    tree.write(registry_path, encoding="UTF-8", xml_declaration=True)
    return dict(sorted(parsed.items()))


def build_environment(
    source_root: Path,
    runtime: Path,
    run_dir: Path,
    test_symbol: str,
    *,
    session_environment: dict[str, str],
    definitions: Iterable[str] = (),
    observation_plan: Path | None = None,
    observation_output: Path | None = None,
) -> dict[str, str]:
    program = libreoffice_program_dir(runtime)
    env = os.environ.copy()
    env.update(session_environment)
    env.update(
        {
            "SAL_USE_VCLPLUGIN": "gen",
            "LIBO_LANG": "C",
            "LC_ALL": "C",
            "URE_BOOTSTRAP": (
                "vnd.sun.star.pathname:" + str(program / "fundamentalrc")
            ),
            "PYTHONPATH": os.pathsep.join(
                (
                    str(PROJECT),
                    str(source_root / "uitest"),
                    str(source_root / "unotest/source/python"),
                    str(program),
                )
            ),
            "TestUserDir": run_dir.resolve().as_uri(),
            "PYTHONDONTWRITEBYTECODE": "0",
            "LO_RUNNING_UI_TEST": "1",
            "UITEST_TEST_NAME": test_symbol,
        }
    )
    env.setdefault("BUILD_TYPE", "")
    env.setdefault("ENABLE_HTMLHELP", "FALSE")
    default_tdoc = source_root / "sw/qa/uitest/data"
    if default_tdoc.is_dir():
        env["TDOC"] = str(default_tdoc)
    apply_environment_definitions(env, definitions)
    if observation_plan is not None:
        if observation_output is None:
            raise ValueError("observation output is required with a plan")
        env["GUI_CLI_INTENT_OBSERVATION_PLAN"] = str(
            observation_plan.resolve()
        )
        env["GUI_CLI_ACTION_OUTPUT_DIR"] = str(observation_output.resolve())
    required = ("DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR")
    missing = [name for name in required if not env.get(name)]
    if missing:
        raise ValueError(
            "graphical user-session environment is incomplete: "
            + ", ".join(missing)
        )
    if not Path(env["XAUTHORITY"]).is_file():
        raise ValueError(f"XAUTHORITY file does not exist: {env['XAUTHORITY']}")
    return env


def build_command(
    source_root: Path,
    runtime: Path,
    profile: Path,
    gui_test: Path,
    *,
    observation_plan: Path | None = None,
) -> list[str]:
    program = libreoffice_program_dir(runtime)
    test_main = source_root / "uitest/test_main.py"
    command = [
        str(program / "python"),
    ]
    if observation_plan is not None:
        command.extend((str(OBSERVER_BOOTSTRAP), str(test_main)))
    else:
        command.append(str(test_main))
    command.extend(
        [
            "--soffice=path:" + str(resolve_libreoffice_executable(runtime)),
            "--oneprocess",
            "--userdir=" + profile.resolve().as_uri(),
            "--dir=" + str(gui_test.parent),
        ]
    )
    return command


def load_observation_result(run_dir: Path, requested: bool) -> dict | None:
    if not requested:
        return None
    path = run_dir / "intent_gui_observations.json"
    evidence = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    intents = evidence.get("intents", []) if isinstance(evidence, dict) else []
    return {
        "path": str(path),
        "checks": {
            "evidence_artifact_exists": evidence is not None,
            "source_test_unchanged": (
                isinstance(evidence, dict)
                and evidence.get("source_test_unchanged") is True
            ),
            "all_planned_intents_complete": bool(intents)
            and all(
                isinstance(item, dict)
                and item.get("status") == "evidence_complete"
                for item in intents
            ),
        },
        "evidence": evidence,
    }


def terminate_group(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--lo-app", type=Path, required=True)
    parser.add_argument("--gui-test", type=Path, required=True)
    parser.add_argument("--test-symbol", required=True)
    parser.add_argument("--runs-root", type=Path, default=DEFAULT_RUNS)
    parser.add_argument("--timeout-seconds", type=float, default=120.0)
    parser.add_argument("--define", action="append", default=[])
    parser.add_argument(
        "--profile-setting",
        action="append",
        default=[],
        help="apply /org.openoffice.Path#Property=value to the isolated profile",
    )
    parser.add_argument("--intent-observation-plan", type=Path)
    args = parser.parse_args()

    source_root = args.source_root.resolve()
    gui_test = args.gui_test.resolve()
    if not gui_test.is_file() or source_root not in gui_test.parents:
        parser.error("--gui-test must be a file below --source-root")
    try:
        test_symbol = normalize_official_test_symbol(
            gui_test, args.test_symbol
        )
    except ValueError as error:
        parser.error(str(error))
    for required in (
        source_root / "uitest/test_main.py",
        source_root / "qadevOOo/qa/registrymodifications.xcu",
    ):
        if not required.is_file():
            parser.error(f"required upstream UITest file is missing: {required}")
    if args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive")
    observation_plan = (
        args.intent_observation_plan.resolve()
        if args.intent_observation_plan is not None
        else None
    )
    if observation_plan is not None and not observation_plan.is_file():
        parser.error(f"observation plan does not exist: {observation_plan}")

    run_dir = args.runs_root.resolve() / args.run_id
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        parser.error(f"run directory already exists: {run_dir}")
    profile = run_dir / "user"
    profile_config = profile / "user"
    profile_config.mkdir(parents=True)
    shutil.copy2(
        source_root / "qadevOOo/qa/registrymodifications.xcu",
        profile_config / "registrymodifications.xcu",
    )
    try:
        profile_settings = apply_profile_settings(
            profile_config / "registrymodifications.xcu",
            args.profile_setting,
        )
    except (OSError, ET.ParseError, ValueError) as error:
        parser.error(str(error))

    try:
        env = build_environment(
            source_root,
            args.lo_app,
            run_dir,
            test_symbol,
            session_environment=user_session_environment(),
            definitions=args.define,
            observation_plan=observation_plan,
            observation_output=run_dir,
        )
        command = build_command(
            source_root,
            args.lo_app,
            profile,
            gui_test,
            observation_plan=observation_plan,
        )
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        parser.error(str(error))

    process = subprocess.Popen(
        command,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    timed_out = False
    try:
        output, _ = process.communicate(timeout=args.timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        terminate_group(process)
        output, _ = process.communicate()
    (run_dir / "uitest.log").write_text(output, encoding="utf-8")
    source_test_passed = (
        not timed_out
        and process.returncode == 0
        and "Tests failed: 0" in output
        and "Tests errors: 0" in output
    )
    observation = load_observation_result(
        run_dir, requested=observation_plan is not None
    )
    observation_passed = observation is None or all(
        value is True for value in observation["checks"].values()
    )
    passed = source_test_passed and observation_passed
    result = {
        "schema_version": 1,
        "run_id": args.run_id,
        "passed": passed,
        "source_test_passed": source_test_passed,
        "timed_out": timed_out,
        "returncode": process.returncode,
        "test_symbol": test_symbol,
        "requested_test_symbol": args.test_symbol,
        "gui_test": str(gui_test),
        "command": command,
        "sal_use_vclplugin": env["SAL_USE_VCLPLUGIN"],
        "profile_settings": profile_settings,
        "xauthority": env["XAUTHORITY"],
        "intent_observation_requested": observation_plan is not None,
        "intent_observation": observation,
    }
    (run_dir / "result.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    sys.stdout.write(output)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
