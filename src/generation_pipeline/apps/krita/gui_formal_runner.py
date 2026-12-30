#!/usr/bin/env python3

from __future__ import annotations

import argparse
import ast
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time
from typing import Any


def parse_a11y_address(output: str) -> str:
    value = ast.literal_eval(output.strip())
    if not isinstance(value, tuple) or len(value) != 1 or not isinstance(value[0], str):
        raise ValueError(f"unexpected org.a11y.Bus.GetAddress result: {output!r}")
    if not value[0].startswith("unix:"):
        raise ValueError(f"accessibility bus is not a local Unix address: {value[0]!r}")
    return value[0]


def _wait_for_path(path: Path, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(f"path did not appear: {path}")
        time.sleep(0.1)


def _prepare_profile(profile_root: Path) -> dict[str, str]:
    if profile_root.exists():
        raise FileExistsError(profile_root)
    home = profile_root / "home"
    config = profile_root / "config"
    cache = profile_root / "cache"
    data = profile_root / "data"
    runtime = profile_root / "runtime"
    for path in (home, config, cache, data, runtime):
        path.mkdir(parents=True)
    runtime.chmod(stat.S_IRWXU)
    return {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(config),
        "XDG_CACHE_HOME": str(cache),
        "XDG_DATA_HOME": str(data),
        "XDG_RUNTIME_DIR": str(runtime),
    }


def _stop_process(process: subprocess.Popen[Any] | None, timeout: float = 10.0) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=timeout)


def _unique_visible_window_id(krita_pid: int, env: dict[str, str]) -> str:
    completed = subprocess.run(
        [
            "xdotool",
            "search",
            "--onlyvisible",
            "--pid",
            str(krita_pid),
            "--class",
            "krita",
        ],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    window_ids = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    if len(window_ids) != 1 or not window_ids[0].isdigit():
        raise RuntimeError(
            f"expected one visible Krita window for pid {krita_pid}, got {window_ids!r}"
        )
    return window_ids[0]


def run_formal_case(
    *,
    plan: Path,
    document: Path,
    driver_output: Path,
    run_report: Path,
    profile_root: Path,
    log_root: Path,
    krita_binary: Path,
    driver: Path,
    cleanup_plan: Path,
    display_number: int,
    live_observer_plugin_root: Path | None = None,
    live_observer_trigger: Path | None = None,
    live_observer_output: Path | None = None,
    gui_observer_plan: Path | None = None,
    gui_observer_output: Path | None = None,
    python_plugin_module: str = "krita_live_observer",
) -> dict[str, Any]:
    for source in (plan, document, krita_binary, driver, cleanup_plan):
        if not source.exists():
            raise FileNotFoundError(source)
    for output in (driver_output, run_report):
        if output.exists() or not output.parent.is_dir():
            raise ValueError(f"output must be fresh with an existing parent: {output}")
    if log_root.exists():
        raise FileExistsError(log_root)
    log_root.mkdir(parents=True)
    env = os.environ.copy()
    profile_environment = _prepare_profile(profile_root)
    env.update(profile_environment)
    if live_observer_plugin_root is not None:
        if (live_observer_trigger is None) != (live_observer_output is None):
            raise ValueError("live observer trigger and output must be provided together")
        if live_observer_output is not None and (live_observer_output.exists() or not live_observer_output.parent.is_dir()):
            raise ValueError("live observer output must be fresh")
        plugin_destination = Path(profile_environment["XDG_DATA_HOME"]) / "krita/pykrita"
        plugin_destination.mkdir(parents=True)
        for source in live_observer_plugin_root.iterdir():
            destination = plugin_destination / source.name
            shutil.copytree(source, destination) if source.is_dir() else shutil.copy2(source, destination)
        if not python_plugin_module.replace("_", "").isalnum():
            raise ValueError("invalid Python plugin module name")
        (Path(profile_environment["XDG_CONFIG_HOME"]) / "kritarc").write_text(
            f"[python]\nenable_{python_plugin_module}=true\n", encoding="utf-8"
        )
        if live_observer_trigger is not None:
            env["KRITA_LIVE_OBSERVER_TRIGGER"] = str(live_observer_trigger)
            env["KRITA_LIVE_OBSERVER_OUTPUT"] = str(live_observer_output)
    env.update(
        {
            "DISPLAY": f":{display_number}",
            "QT_ACCESSIBILITY": "1",
        }
    )
    socket_path = Path(f"/tmp/.X11-unix/X{display_number}")
    if socket_path.exists():
        raise RuntimeError(f"display is already occupied: {env['DISPLAY']}")

    xvfb: subprocess.Popen[Any] | None = None
    dbus: subprocess.Popen[Any] | None = None
    driver_process: subprocess.Popen[Any] | None = None
    cleanup_process: subprocess.Popen[Any] | None = None
    krita: subprocess.Popen[Any] | None = None
    clean_exit = False
    cleanup_method = "atspi_file_quit"
    driver_returncode: int | None = None
    krita_returncode: int | None = None
    xvfb_log_path = log_root / "xvfb.log"
    dbus_log_path = log_root / "dbus.log"
    driver_log_path = log_root / "gui_driver.log"
    cleanup_log_path = log_root / "cleanup_driver.log"
    cleanup_output_path = log_root / "cleanup-result.json"
    krita_log_path = log_root / "krita.log"
    try:
        with (
            xvfb_log_path.open("w", encoding="utf-8") as xvfb_log,
            dbus_log_path.open("w", encoding="utf-8") as dbus_log,
            driver_log_path.open("w", encoding="utf-8") as driver_log,
            cleanup_log_path.open("w", encoding="utf-8") as cleanup_log,
            krita_log_path.open("w", encoding="utf-8") as krita_log,
        ):
            xvfb = subprocess.Popen(
                [
                    "Xvfb",
                    env["DISPLAY"],
                    "-screen",
                    "0",
                    "1280x800x24",
                    "-noreset",
                    "-nolisten",
                    "tcp",
                ],
                env=env,
                stdout=xvfb_log,
                stderr=subprocess.STDOUT,
            )
            _wait_for_path(socket_path, 15.0)
            dbus = subprocess.Popen(
                [
                    "dbus-daemon",
                    "--session",
                    "--nofork",
                    "--print-address=1",
                    "--print-pid=1",
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=dbus_log,
                text=True,
            )
            assert dbus.stdout is not None
            dbus_address = dbus.stdout.readline().strip()
            dbus_pid = dbus.stdout.readline().strip()
            if not dbus_address or not dbus_pid.isdigit():
                raise RuntimeError("isolated D-Bus session did not publish address and pid")
            env["DBUS_SESSION_BUS_ADDRESS"] = dbus_address
            response = subprocess.run(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.a11y.Bus",
                    "--object-path",
                    "/org/a11y/bus",
                    "--method",
                    "org.a11y.Bus.GetAddress",
                ],
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            env["AT_SPI_BUS_ADDRESS"] = parse_a11y_address(response.stdout)
            subprocess.run(
                [
                    "xprop",
                    "-root",
                    "-format",
                    "AT_SPI_BUS",
                    "8s",
                    "-set",
                    "AT_SPI_BUS",
                    env["AT_SPI_BUS_ADDRESS"],
                ],
                env=env,
                check=True,
                stdout=xvfb_log,
                stderr=subprocess.STDOUT,
            )
            driver_process = subprocess.Popen(
                [
                    "/usr/bin/python3",
                    str(driver),
                    "--plan",
                    str(plan),
                    "--output",
                    str(driver_output),
                    "--application-name",
                    "Krita",
                    "--wait-seconds",
                    "90",
                    "--settle-seconds",
                    "10",
                ],
                env=env,
                stdout=driver_log,
                stderr=subprocess.STDOUT,
            )
            krita = subprocess.Popen(
                [str(krita_binary), str(document)],
                env=env,
                stdout=krita_log,
                stderr=subprocess.STDOUT,
            )
            driver_returncode = driver_process.wait(timeout=180)
            if driver_returncode != 0:
                raise RuntimeError(f"GUI driver exited with {driver_returncode}")
            if live_observer_trigger is not None:
                live_observer_trigger.write_text("observe\n", encoding="utf-8")
                _wait_for_path(live_observer_output, 20.0)
            if gui_observer_plan is not None:
                if gui_observer_output is None or gui_observer_output.exists():
                    raise ValueError("GUI observer output must be a fresh path")
                observed = subprocess.run(
                    ["/usr/bin/python3", str(driver), "--plan", str(gui_observer_plan), "--output", str(gui_observer_output), "--application-name", "Krita", "--wait-seconds", "30"],
                    env=env, stdout=driver_log, stderr=subprocess.STDOUT, timeout=60,
                )
                if observed.returncode != 0:
                    raise RuntimeError("GUI observer plan failed")
            window_id = _unique_visible_window_id(krita.pid, env)
            subprocess.run(
                ["xdotool", "windowfocus", "--sync", window_id],
                env=env,
                check=True,
                stdout=krita_log,
                stderr=subprocess.STDOUT,
            )
            subprocess.run(
                ["xdotool", "key", "--window", window_id, "--clearmodifiers", "ctrl+s"],
                env=env,
                check=True,
                stdout=krita_log,
                stderr=subprocess.STDOUT,
            )
            time.sleep(3.0)
            cleanup_process = subprocess.Popen(
                [
                    "/usr/bin/python3",
                    str(driver),
                    "--plan",
                    str(cleanup_plan),
                    "--output",
                    str(cleanup_output_path),
                    "--application-name",
                    "Krita",
                    "--wait-seconds",
                    "30",
                ],
                env=env,
                stdout=cleanup_log,
                stderr=subprocess.STDOUT,
            )
            cleanup_returncode = cleanup_process.wait(timeout=60)
            if cleanup_returncode != 0:
                raise RuntimeError(f"cleanup GUI driver exited with {cleanup_returncode}")
            try:
                krita_returncode = krita.wait(timeout=60)
            except subprocess.TimeoutExpired as error:
                raise RuntimeError("Krita did not exit cleanly after GUI quit") from error
            clean_exit = krita_returncode == 0
            if not clean_exit:
                raise RuntimeError(f"Krita exited with {krita_returncode}")
    finally:
        _stop_process(driver_process)
        _stop_process(cleanup_process)
        _stop_process(krita)
        _stop_process(dbus)
        _stop_process(xvfb)

    report = {
        "schema_version": "krita_isolated_gui_formal_run_v1",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "plan": str(plan),
        "document": str(document),
        "driver_output": str(driver_output),
        "display": env["DISPLAY"],
        "profile_root": str(profile_root),
        "clean_exit": clean_exit,
        "driver_returncode": driver_returncode,
        "krita_returncode": krita_returncode,
        "cleanup_method": cleanup_method,
        "cleanup_plan": str(cleanup_plan),
        "cleanup_driver_output": str(cleanup_output_path),
        "persistent_checkpoint": "bounded_gui_ctrl_s_before_quit",
        "target_inputs_used": 0,
        "evaluation_inputs_used": 0,
        "live_observer_output": None if live_observer_output is None else str(live_observer_output),
        "gui_observer_output": None if gui_observer_output is None else str(gui_observer_output),
        "gate": "pass" if clean_exit and driver_returncode == 0 else "fail",
    }
    run_report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--document", type=Path, required=True)
    parser.add_argument("--driver-output", type=Path, required=True)
    parser.add_argument("--run-report", type=Path, required=True)
    parser.add_argument("--profile-root", type=Path, required=True)
    parser.add_argument("--log-root", type=Path, required=True)
    parser.add_argument("--krita-binary", type=Path, required=True)
    parser.add_argument("--driver", type=Path, required=True)
    parser.add_argument("--cleanup-plan", type=Path, required=True)
    parser.add_argument("--display-number", type=int, required=True)
    parser.add_argument("--live-observer-plugin-root", type=Path)
    parser.add_argument("--live-observer-trigger", type=Path)
    parser.add_argument("--live-observer-output", type=Path)
    parser.add_argument("--gui-observer-plan", type=Path)
    parser.add_argument("--gui-observer-output", type=Path)
    parser.add_argument("--python-plugin-module", default="krita_live_observer")
    args = parser.parse_args()
    if not 20 <= args.display_number <= 199:
        parser.error("display number must be in [20, 199]")
    report = run_formal_case(**vars(args))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
