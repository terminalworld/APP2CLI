from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Callable, Iterable


OFFICE_PROCESS_MARKERS = ("soffice", "/LibreOffice")
CRASH_SUFFIXES = (".ips", ".crash")


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def process_rows(*, runner: Any = subprocess.run) -> list[dict[str, Any]]:
    completed = runner(
        ["ps", "-axo", "pid=,command="],
        check=True,
        capture_output=True,
        text=True,
    )
    rows = []
    for line in completed.stdout.splitlines():
        fields = line.lstrip().split(maxsplit=1)
        if len(fields) != 2 or not fields[0].isdigit():
            continue
        rows.append({"pid": int(fields[0]), "command": fields[1]})
    return rows


def discover_case_pids(
    *,
    pipe_name: str,
    profile: Path,
    rows: Iterable[dict[str, Any]] | None = None,
    runner: Any = subprocess.run,
) -> set[int]:
    if not pipe_name:
        raise ValueError("pipe_name is required for case process discovery")
    profile_token = "-env:UserInstallation=" + profile.resolve().as_uri()
    pipe_token = f"--accept=pipe,name={pipe_name};urp"
    source = list(rows) if rows is not None else process_rows(runner=runner)
    return {
        int(row["pid"])
        for row in source
        if any(marker in str(row["command"]) for marker in OFFICE_PROCESS_MARKERS)
        and pipe_token in str(row["command"])
        and profile_token in str(row["command"])
    }


def pid_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if sys.platform.startswith("linux"):
        try:
            state = (
                Path(f"/proc/{pid}/stat")
                .read_text(encoding="utf-8")
                .rsplit(")", 1)[1]
                .strip()
                .split()[0]
            )
        except (IndexError, OSError):
            return False
        if state == "Z":
            return False
    return True


def alive_pids(
    pids: Iterable[int],
    *,
    exists: Callable[[int], bool] = pid_exists,
) -> set[int]:
    return {int(pid) for pid in pids if exists(int(pid))}


def proc_pidpath(pid: int) -> Path:
    if sys.platform == "darwin":
        import ctypes

        libc = ctypes.CDLL("/usr/lib/libproc.dylib")
        buffer = ctypes.create_string_buffer(4096)
        length = int(libc.proc_pidpath(int(pid), buffer, len(buffer)))
        if length <= 0:
            raise RuntimeError(f"proc_pidpath failed for PID {pid}")
        return Path(os.fsdecode(buffer.value))
    link = Path(f"/proc/{pid}/exe")
    if link.exists():
        return link.resolve()
    raise RuntimeError(f"executable path unavailable for PID {pid}")


def executable_identity(path: Path) -> dict[str, Any]:
    resolved = path.resolve(strict=True)
    stat = resolved.stat()
    return {
        "path": str(path),
        "realpath": str(resolved),
        "device": int(stat.st_dev),
        "inode": int(stat.st_ino),
        "size": int(stat.st_size),
        "sha256": file_sha256(resolved),
    }


def verify_runtime_identity(
    expected_executable: Path,
    pids: Iterable[int],
    *,
    allowed_executables: Iterable[Path] = (),
    resolver: Callable[[int], Path] = proc_pidpath,
) -> dict[str, Any]:
    expected = executable_identity(expected_executable)
    allowed = [expected]
    allowed.extend(executable_identity(path) for path in allowed_executables)
    runtime = []
    for pid in sorted({int(value) for value in pids}):
        path = resolver(pid)
        identity = executable_identity(path)
        runtime.append({"pid": pid, **identity})
    comparable = ("realpath", "device", "inode", "size", "sha256")
    expected_observed = any(
        all(item[key] == expected[key] for key in comparable) for item in runtime
    )
    matches = expected_observed and all(
        any(
            all(item[key] == candidate[key] for key in comparable)
            for candidate in allowed
        )
        for item in runtime
    )
    return {
        "schema_version": 1,
        "expected": expected,
        "allowed": allowed,
        "runtime": runtime,
        "runtime_pids": [item["pid"] for item in runtime],
        "passed": matches,
        "failure_code": None if matches else "runtime_identity_mismatch",
    }


def matching_executable_pids(
    expected_executable: Path,
    *,
    rows: Iterable[dict[str, Any]] | None = None,
    runner: Any = subprocess.run,
    resolver: Callable[[int], Path] = proc_pidpath,
) -> set[int]:
    expected = executable_identity(expected_executable)
    comparable = ("realpath", "device", "inode", "size", "sha256")
    source = list(rows) if rows is not None else process_rows(runner=runner)
    matches: set[int] = set()
    for row in source:
        command = str(row.get("command") or "")
        if not any(marker in command for marker in OFFICE_PROCESS_MARKERS):
            continue
        pid = int(row["pid"])
        try:
            actual = executable_identity(resolver(pid))
        except (OSError, RuntimeError):
            continue
        if all(actual[key] == expected[key] for key in comparable):
            matches.add(pid)
    return matches


def snapshot_crash_reports(root: Path) -> dict[str, int]:
    if not root.is_dir():
        return {}
    return {
        str(path.resolve()): path.stat().st_mtime_ns
        for path in root.iterdir()
        if path.is_file() and path.suffix in CRASH_SUFFIXES
    }


def parse_crash_report(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    metadata: dict[str, Any] = {}
    decoder = json.JSONDecoder()
    offset = 0
    while offset < len(text) and len(metadata) < 256:
        while offset < len(text) and text[offset].isspace():
            offset += 1
        if offset >= len(text) or text[offset] != "{":
            break
        try:
            parsed, offset = decoder.raw_decode(text, offset)
            if isinstance(parsed, dict):
                metadata.update(parsed)
        except json.JSONDecodeError:
            break
    process = re.search(r"^Process:\s+([^\s]+)\s+\[(\d+)\]", text, re.MULTILINE)
    incident = re.search(
        r"^Incident Identifier:\s+([A-Fa-f0-9-]+)", text, re.MULTILINE
    )
    pid = metadata.get("pid")
    if pid is None and process is not None:
        pid = int(process.group(2))
    app_name = (
        metadata.get("app_name")
        or metadata.get("name")
        or metadata.get("procName")
    )
    if app_name is None and process is not None:
        app_name = process.group(1)
    return {
        "path": str(path.resolve()),
        "mtime_ns": path.stat().st_mtime_ns,
        "app_name": app_name,
        "pid": int(pid) if isinstance(pid, (int, str)) and str(pid).isdigit() else None,
        "incident_id": metadata.get("incident_id") or (
            metadata.get("incident")
            or (incident.group(1) if incident is not None else None)
        ),
        "capture_time": metadata.get("captureTime"),
        "exception": metadata.get("exception"),
    }


def new_office_crash_reports(
    root: Path,
    before: dict[str, int],
    *,
    target_pids: Iterable[int],
) -> list[dict[str, Any]]:
    targets = {int(pid) for pid in target_pids}
    current = snapshot_crash_reports(root)
    candidates = [
        Path(raw)
        for raw, mtime in current.items()
        if raw not in before or mtime > before[raw]
    ]
    reports = []
    for path in candidates:
        parsed = parse_crash_report(path)
        app_name = str(parsed.get("app_name") or "").lower()
        if "soffice" not in app_name and "libreoffice" not in app_name:
            continue
        if targets and parsed.get("pid") not in targets:
            continue
        reports.append(parsed)
    return sorted(reports, key=lambda item: str(item["path"]))


def wait_for_new_office_crash_reports(
    root: Path,
    before: dict[str, int],
    *,
    target_pids: Iterable[int],
    timeout_seconds: float = 8.0,
    poll_seconds: float = 0.25,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
) -> list[dict[str, Any]]:
    if timeout_seconds < 0:
        raise ValueError("crash-report timeout cannot be negative")
    if poll_seconds <= 0:
        raise ValueError("crash-report poll interval must be positive")
    deadline = monotonic() + timeout_seconds
    while True:
        reports = new_office_crash_reports(
            root,
            before,
            target_pids=target_pids,
        )
        if reports or monotonic() >= deadline:
            return reports
        sleep(poll_seconds)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
