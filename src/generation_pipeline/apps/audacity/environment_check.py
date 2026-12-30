#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any


def run(
    argv: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )


def count_files(root: Path, pattern: str) -> int:
    return sum(1 for _ in root.rglob(pattern))


def snapshot_files(root: Path, pattern: str) -> dict[str, int]:
    return {
        str(path.resolve()): path.stat().st_mtime_ns
        for path in root.rglob(pattern)
        if path.is_file()
    }


def process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    if stat.is_file():
        try:
            state = stat.read_text(encoding="utf-8").rsplit(")", 1)[1].strip().split()[0]
        except (IndexError, OSError):
            return False
        return state != "Z"
    return True


def window_ids(pid: int, env: dict[str, str]) -> list[str]:
    by_pid = run(["xdotool", "search", "--pid", str(pid)], env=env, timeout=5)
    values = [line.strip() for line in by_pid.stdout.splitlines() if line.strip()]
    if values:
        return values
    by_name = run(["xdotool", "search", "--name", "Audacity"], env=env, timeout=5)
    return [line.strip() for line in by_name.stdout.splitlines() if line.strip()]


def window_records(ids: list[str], env: dict[str, str]) -> list[dict[str, str]]:
    records = []
    for value in ids:
        name = run(["xdotool", "getwindowname", value], env=env, timeout=5)
        geometry = run(
            ["xdotool", "getwindowgeometry", "--shell", value],
            env=env,
            timeout=5,
        )
        records.append(
            {
                "id": value,
                "name": name.stdout.strip(),
                "geometry": geometry.stdout.strip(),
            }
        )
    return records


def runtime_environment(
    *, build_root: Path, profile_root: Path
) -> dict[str, str]:
    home = profile_root / "home"
    config = profile_root / "xdg-config"
    cache = profile_root / "xdg-cache"
    data = profile_root / "xdg-data"
    temporary = profile_root / "tmp"
    for path in (home, config, cache, data, temporary):
        path.mkdir(parents=True, exist_ok=True)
    alsa = profile_root / "asound.conf"
    alsa.write_text(
        "pcm.null { type null }\n"
        "pcm.!default { type null }\n",
        encoding="utf-8",
    )
    library_root = build_root / "RelWithDebInfo/lib/audacity"
    environment = os.environ.copy()
    if not environment.get("DISPLAY"):
        runtime_root = Path(f"/run/user/{os.getuid()}")
        authorities = sorted(runtime_root.glob(".mutter-Xwaylandauth.*"))
        if len(authorities) == 1:
            environment.update(
                {
                    "DISPLAY": ":0",
                    "XAUTHORITY": str(authorities[0]),
                    "XDG_RUNTIME_DIR": str(runtime_root),
                    "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime_root / 'bus'}",
                }
            )
    environment.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(config),
            "XDG_CACHE_HOME": str(cache),
            "XDG_DATA_HOME": str(data),
            "TMPDIR": str(temporary),
            "TMP": str(temporary),
            "TEMP": str(temporary),
            "ALSA_CONFIG_PATH": str(alsa),
            "JACK_NO_START_SERVER": "1",
            "AUDACITY_MODULES_PATH": str(library_root / "modules"),
            "LD_LIBRARY_PATH": os.pathsep.join(
                [str(library_root), environment.get("LD_LIBRARY_PATH", "")]
            ).rstrip(os.pathsep),
        }
    )
    return environment


def execute_inside_xvfb(args: argparse.Namespace) -> dict[str, Any]:
    source_root = args.source_root.resolve()
    build_root = args.build_root.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)
    profile_root = output_root / "isolated-runtime"
    environment = runtime_environment(build_root=build_root, profile_root=profile_root)
    binary = build_root / "RelWithDebInfo/bin/audacity"
    module = build_root / "RelWithDebInfo/lib/audacity/modules/mod-script-pipe.so"
    gcda_before_snapshot = snapshot_files(build_root, "*.gcda")
    pipe_paths = [
        Path(f"/tmp/audacity_script_pipe.to.{os.getuid()}"),
        Path(f"/tmp/audacity_script_pipe.from.{os.getuid()}"),
    ]
    pipes_before = [str(path) for path in pipe_paths if path.exists()]
    stdout_path = output_root / "audacity.stdout.log"
    stderr_path = output_root / "audacity.stderr.log"
    started = time.monotonic()
    with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open(
        "w", encoding="utf-8"
    ) as stderr:
        process = subprocess.Popen(
            [str(binary)], env=environment, stdout=stdout, stderr=stderr, text=True
        )
        ids: list[str] = []
        deadline = time.monotonic() + args.startup_timeout_seconds
        while process.poll() is None and time.monotonic() < deadline:
            ids = window_ids(process.pid, environment)
            if ids:
                records = window_records(ids, environment)
                if any("audacity" in item["name"].lower() for item in records):
                    time.sleep(2.0)
                    ids = window_ids(process.pid, environment)
                    break
            time.sleep(0.25)
        windows = window_records(ids, environment)
        gui_input_sent = False
        if ids:
            for window_id in ids:
                run(
                    ["xdotool", "windowactivate", "--sync", window_id],
                    env=environment,
                    timeout=5,
                )
                run(["xdotool", "key", "--window", window_id, "Escape"], env=environment)
            time.sleep(0.5)
            for window_id in ids:
                result = run(
                    ["xdotool", "key", "--window", window_id, "ctrl+q"],
                    env=environment,
                )
                gui_input_sent = gui_input_sent or result.returncode == 0
        try:
            returncode = process.wait(timeout=args.shutdown_timeout_seconds)
            fallback = None
        except subprocess.TimeoutExpired:
            process.terminate()
            fallback = "sigterm"
            try:
                returncode = process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                fallback = "sigkill"
                returncode = process.wait(timeout=5)
    config_files = sorted(
        str(path.relative_to(profile_root))
        for path in profile_root.rglob("*")
        if path.is_file()
    )
    pipes_after = [str(path) for path in pipe_paths if path.exists()]
    gcda_after_snapshot = snapshot_files(build_root, "*.gcda")
    gcda_changed = sorted(
        path
        for path, mtime in gcda_after_snapshot.items()
        if gcda_before_snapshot.get(path) != mtime
    )
    result = {
        "schema_version": 1,
        "step": "audacity_environment_runtime_preflight",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "source_root": str(source_root),
        "build_root": str(build_root),
        "binary": str(binary),
        "module": str(module),
        "architecture": os.uname().machine,
        "display": environment.get("DISPLAY"),
        "isolated_profile_root": str(profile_root),
        "isolated_temporary_directory": environment["TMPDIR"],
        "audio_policy": "isolated ALSA null PCM; JACK auto-start disabled",
        "window_records": windows,
        "real_gui_input_sent": gui_input_sent,
        "returncode": returncode,
        "fallback_cleanup": fallback,
        "process_remaining": process_exists(process.pid),
        "pipes_before": pipes_before,
        "pipes_after": pipes_after,
        "profile_files": config_files,
        "gcno_count": count_files(build_root, "*.gcno"),
        "gcda_before": len(gcda_before_snapshot),
        "gcda_after": len(gcda_after_snapshot),
        "gcda_changed_count": len(gcda_changed),
        "duration_seconds": round(time.monotonic() - started, 3),
    }
    checks = {
        "aarch64": result["architecture"] == "aarch64",
        "binary_present": binary.is_file(),
        "official_script_pipe_present": module.is_file(),
        "window_reached": bool(windows),
        "no_crash_repair_dialog": not any(
            "crash repair" in item["name"].lower() for item in windows
        ),
        "real_gui_input_sent": gui_input_sent,
        "normal_gui_shutdown": returncode == 0 and fallback is None,
        "no_residual_process": not result["process_remaining"],
        "no_stale_pipe": not pipes_before and not pipes_after,
        "coverage_artifacts_present": result["gcno_count"] > 0,
        "coverage_runtime_written": result["gcda_changed_count"] > 0,
    }
    result["checks"] = checks
    result["passed"] = all(checks.values())
    (output_root / "RUNTIME_PREFLIGHT.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--build-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--startup-timeout-seconds", type=float, default=45)
    parser.add_argument("--shutdown-timeout-seconds", type=float, default=20)
    parser.add_argument("--inside-display", action="store_true")
    args = parser.parse_args()
    if not args.inside_display:
        command = [
            "xvfb-run",
            "-a",
            "--server-args=-screen 0 1280x800x24",
            sys.executable,
            str(Path(__file__).resolve()),
            "--source-root",
            str(args.source_root),
            "--build-root",
            str(args.build_root),
            "--output-root",
            str(args.output_root),
            "--startup-timeout-seconds",
            str(args.startup_timeout_seconds),
            "--shutdown-timeout-seconds",
            str(args.shutdown_timeout_seconds),
            "--inside-display",
        ]
        completed = subprocess.run(command, text=True, check=False)
        raise SystemExit(completed.returncode)
    result = execute_inside_xvfb(args)
    print(json.dumps(result, indent=2, sort_keys=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
