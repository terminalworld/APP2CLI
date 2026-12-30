#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import select
import shutil
import stat
import subprocess
import sys
import time
from typing import Any

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from generation_pipeline.apps.audacity.environment_check import (
    process_exists,
    run,
    runtime_environment,
    snapshot_files,
    window_ids,
    window_records,
)


SAFE_COMMAND = 'Help: Command="GetInfo"'


def set_section_value(text: str, section: str, key: str, value: str) -> str:
    lines = text.splitlines()
    header = f"[{section}]"
    try:
        start = lines.index(header)
    except ValueError:
        if lines and lines[-1]:
            lines.append("")
        lines.extend([header, f"{key}={value}"])
        return "\n".join(lines) + "\n"
    end = next(
        (index for index in range(start + 1, len(lines)) if lines[index].startswith("[")),
        len(lines),
    )
    prefix = f"{key}="
    for index in range(start + 1, end):
        if lines[index].startswith(prefix):
            lines[index] = f"{key}={value}"
            break
    else:
        lines.insert(end, f"{key}={value}")
    return "\n".join(lines) + "\n"


def configure_profile(profile_root: Path, module: Path) -> Path:
    config_path = profile_root / "xdg-config/audacity/audacity.cfg"
    text = config_path.read_text(encoding="utf-8")
    text = set_section_value(text, "Module", "mod-script-pipe", "1")
    text = set_section_value(text, "ModulePath", "mod-script-pipe", str(module))
    module_time = datetime.fromtimestamp(module.stat().st_mtime).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )
    text = set_section_value(text, "ModuleDateTime", "mod-script-pipe", module_time)
    text = set_section_value(text, "Directories", "TempDir", str(profile_root / "tmp"))
    config_path.write_text(text, encoding="utf-8")
    return config_path


def wait_for_path(path: Path, deadline: float) -> None:
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    if not path.exists():
        raise TimeoutError(f"pipe did not appear: {path}")


def open_writer(path: Path, deadline: float) -> int:
    while time.monotonic() < deadline:
        try:
            return os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as error:
            if error.errno not in {errno.ENXIO, errno.ENOENT}:
                raise
            time.sleep(0.1)
    raise TimeoutError(f"pipe writer did not connect: {path}")


def safe_pipe_request(
    to_pipe: Path,
    from_pipe: Path,
    timeout: float,
    command: str = SAFE_COMMAND,
) -> str:
    deadline = time.monotonic() + timeout
    wait_for_path(to_pipe, deadline)
    wait_for_path(from_pipe, deadline)
    writer = open_writer(to_pipe, deadline)
    reader = os.open(from_pipe, os.O_RDONLY | os.O_NONBLOCK)
    try:
        os.write(writer, (command + "\n").encode("utf-8"))
        response = bytearray()
        while time.monotonic() < deadline:
            readable, _, _ = select.select([reader], [], [], 0.25)
            if not readable:
                continue
            chunk = os.read(reader, 65536)
            if not chunk:
                time.sleep(0.05)
                continue
            response.extend(chunk)
            if b"\n\n" in response:
                return response.decode("utf-8", errors="replace")
        raise TimeoutError("script-pipe response did not terminate")
    finally:
        os.close(reader)
        os.close(writer)


def pipe_metadata(paths: list[Path]) -> list[dict[str, Any]]:
    records = []
    for path in paths:
        value = path.stat()
        records.append(
            {
                "path": str(path),
                "mode": oct(stat.S_IMODE(value.st_mode)),
                "uid": value.st_uid,
                "is_fifo": stat.S_ISFIFO(value.st_mode),
            }
        )
    return records


def cleanup_owned_fifos(paths: list[Path], uid: int) -> dict[str, Any]:
    removed = []
    rejected = []
    for path in paths:
        if not path.exists():
            continue
        value = path.stat()
        if not stat.S_ISFIFO(value.st_mode) or value.st_uid != uid:
            rejected.append(str(path))
            continue
        path.unlink()
        removed.append(str(path))
    return {"removed": removed, "rejected": rejected}


def is_main_window(record: dict[str, str]) -> bool:
    geometry = {}
    for line in record.get("geometry", "").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            geometry[key] = value
    try:
        width = int(geometry.get("WIDTH", "0"))
        height = int(geometry.get("HEIGHT", "0"))
    except ValueError:
        return False
    return (
        "audacity" in record.get("name", "").lower()
        and width >= 500
        and height >= 300
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--build-root", type=Path, required=True)
    parser.add_argument("--seed-profile", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--startup-timeout-seconds", type=float, default=45)
    args = parser.parse_args()

    source_root = args.source_root.resolve()
    build_root = args.build_root.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=False)
    profile_root = output_root / "isolated-runtime"
    shutil.copytree(args.seed_profile.resolve(), profile_root)
    binary = build_root / "RelWithDebInfo/bin/audacity"
    module = build_root / "RelWithDebInfo/lib/audacity/modules/mod-script-pipe.so"
    config_path = configure_profile(profile_root, module)
    environment = runtime_environment(build_root=build_root, profile_root=profile_root)
    uid = os.getuid()
    pipe_paths = [
        Path(f"/tmp/audacity_script_pipe.to.{uid}"),
        Path(f"/tmp/audacity_script_pipe.from.{uid}"),
    ]
    stale_before = [str(path) for path in pipe_paths if path.exists()]
    gcda_before = snapshot_files(build_root, "*.gcda")
    stdout_path = output_root / "audacity.stdout.log"
    stderr_path = output_root / "audacity.stderr.log"
    started = time.monotonic()
    with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open(
        "w", encoding="utf-8"
    ) as stderr:
        process = subprocess.Popen(
            [str(binary)], env=environment, stdout=stdout, stderr=stderr, text=True
        )
        deadline = time.monotonic() + args.startup_timeout_seconds
        ids: list[str] = []
        windows: list[dict[str, str]] = []
        while process.poll() is None and time.monotonic() < deadline:
            ids = window_ids(process.pid, environment)
            windows = window_records(ids, environment)
            if all(path.exists() for path in pipe_paths) and any(
                is_main_window(record) for record in windows
            ):
                break
            time.sleep(0.1)
        ids = window_ids(process.pid, environment)
        windows = window_records(ids, environment)
        metadata = pipe_metadata(pipe_paths) if all(path.exists() for path in pipe_paths) else []
        response = ""
        pipe_error = None
        try:
            response = safe_pipe_request(pipe_paths[0], pipe_paths[1], 15)
        except Exception as error:
            pipe_error = f"{type(error).__name__}: {error}"
        pipe_cleanup_deadline = time.monotonic() + 5
        while any(path.exists() for path in pipe_paths) and time.monotonic() < pipe_cleanup_deadline:
            time.sleep(0.1)
        pipes_closed_before_shutdown = not any(path.exists() for path in pipe_paths)
        gui_input_sent = False
        for window_id in ids:
            run(
                ["xdotool", "windowactivate", "--sync", window_id],
                env=environment,
                timeout=5,
            )
            key = run(
                ["xdotool", "key", "--window", window_id, "ctrl+q"],
                env=environment,
                timeout=5,
            )
            gui_input_sent = gui_input_sent or key.returncode == 0
        try:
            returncode = process.wait(timeout=20)
            fallback = None
        except subprocess.TimeoutExpired:
            process.terminate()
            fallback = "sigterm"
            returncode = process.wait(timeout=5)
    deadline = time.monotonic() + 5
    while any(path.exists() for path in pipe_paths) and time.monotonic() < deadline:
        time.sleep(0.1)
    module_stale_after = [str(path) for path in pipe_paths if path.exists()]
    harness_cleanup = (
        cleanup_owned_fifos(pipe_paths, uid)
        if not process_exists(process.pid)
        else {"removed": [], "rejected": module_stale_after}
    )
    stale_after = [str(path) for path in pipe_paths if path.exists()]
    gcda_after = snapshot_files(build_root, "*.gcda")
    gcda_changed = sum(
        1 for path, mtime in gcda_after.items() if gcda_before.get(path) != mtime
    )
    result = {
        "schema_version": 1,
        "step": "audacity_environment_script_pipe_preflight",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "source_root": str(source_root),
        "build_root": str(build_root),
        "binary": str(binary),
        "module": str(module),
        "config_path": str(config_path),
        "sanitized_command": SAFE_COMMAND,
        "response": response,
        "pipe_error": pipe_error,
        "pipe_metadata": metadata,
        "pipes_closed_before_shutdown": pipes_closed_before_shutdown,
        "stale_pipes_before": stale_before,
        "official_module_stale_pipes_after_shutdown": module_stale_after,
        "official_module_cleanup_gap": bool(module_stale_after),
        "harness_fifo_cleanup": harness_cleanup,
        "stale_pipes_after": stale_after,
        "windows": windows,
        "real_gui_input_sent": gui_input_sent,
        "returncode": returncode,
        "fallback_cleanup": fallback,
        "process_remaining": process_exists(process.pid),
        "gcda_changed_count": gcda_changed,
        "duration_seconds": round(time.monotonic() - started, 3),
    }
    checks = {
        "aarch64": os.uname().machine == "aarch64",
        "module_enabled_in_isolated_profile": "mod-script-pipe=1"
        in config_path.read_text(encoding="utf-8"),
        "no_stale_pipe_before": not stale_before,
        "two_owned_private_fifos": len(metadata) == 2
        and all(
            item["is_fifo"] and item["uid"] == uid and item["mode"] == "0o700"
            for item in metadata
        ),
        "safe_read_only_response": bool(response.strip()) and pipe_error is None,
        "cleanup_gap_disclosed": (
            not module_stale_after
            or bool(harness_cleanup["removed"])
        ),
        "real_gui_input_sent": gui_input_sent,
        "normal_shutdown": returncode == 0 and fallback is None,
        "no_residual_process": not result["process_remaining"],
        "no_stale_pipe_after": not stale_after,
        "coverage_runtime_written": gcda_changed > 0,
    }
    result["checks"] = checks
    result["passed"] = all(checks.values())
    (output_root / "SCRIPT_PIPE_PREFLIGHT.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    if not result["passed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
