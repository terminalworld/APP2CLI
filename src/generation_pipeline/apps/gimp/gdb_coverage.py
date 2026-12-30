from __future__ import annotations

import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time


class GimpGdbController:
    def __init__(self, *, binary: Path, cwd: Path, environment: dict[str, str], arguments: list[str]):
        self.process = subprocess.Popen(
            ["/usr/bin/gdb", "--quiet", "--nx", "--args", str(binary), *arguments],
            cwd=cwd,
            env=environment,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        if self.process.stdin is None or self.process.stdout is None:
            raise RuntimeError("GDB pipes unavailable")
        self._condition = threading.Condition()
        self._transcript = bytearray()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        self.wait_for(b"(gdb) ", 0, 20)
        self.command("set pagination off")
        self.command("set confirm off")
        self.command("set breakpoint pending on")

    def _read(self):
        assert self.process.stdout is not None
        while True:
            chunk = os.read(self.process.stdout.fileno(), 4096)
            if not chunk:
                break
            with self._condition:
                self._transcript.extend(chunk)
                self._condition.notify_all()

    def mark(self):
        with self._condition:
            return len(self._transcript)

    def transcript(self, start=0):
        with self._condition:
            return bytes(self._transcript[start:]).decode("utf-8", errors="replace")

    def send(self, command: str):
        assert self.process.stdin is not None
        start = self.mark()
        self.process.stdin.write((command + "\n").encode())
        self.process.stdin.flush()
        return start

    def wait_for(self, token: bytes, start: int, timeout: float):
        deadline = time.monotonic() + timeout
        with self._condition:
            while token not in self._transcript[start:]:
                if self.process.poll() is not None:
                    raise RuntimeError(f"GDB exited before {token!r}: {self.transcript(start)}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"GDB did not reach {token!r}: {self.transcript(start)}")
                self._condition.wait(timeout=min(remaining, 0.25))
        return self.transcript(start)

    def command(self, command: str, timeout=30):
        start = self.send(command)
        return self.wait_for(b"(gdb) ", start, timeout)

    def run(self):
        self.send("run")

    def interrupt(self):
        start = self.mark()
        os.kill(self.process.pid, signal.SIGINT)
        return self.wait_for(b"(gdb) ", start, 30)

    def continue_inferior(self):
        return self.send("continue")

    def close(self):
        if self.process.poll() is None:
            try:
                self.send("quit")
                self.process.wait(timeout=10)
            except Exception:
                self.process.terminate()
                self.process.wait(timeout=5)


def _children(pid: int):
    try:
        return [int(value) for value in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]
    except (OSError, ValueError):
        return []


def find_inferior_pid(gdb_pid: int, binary: Path, timeout=45):
    deadline = time.monotonic() + timeout
    target = binary.resolve()
    while time.monotonic() < deadline:
        queue = _children(gdb_pid)
        seen = set()
        while queue:
            pid = queue.pop(0)
            if pid in seen:
                continue
            seen.add(pid)
            try:
                if Path(f"/proc/{pid}/exe").resolve() == target:
                    return pid
            except OSError:
                pass
            queue.extend(_children(pid))
        time.sleep(0.1)
    raise TimeoutError(f"GIMP inferior not found for {binary}")


def _mapping_bias(pid: int, binary: Path) -> int:
    target = binary.resolve()
    biases = []
    for line in Path(f"/proc/{pid}/maps").read_text().splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) < 6 or not fields[5].startswith("/"):
            continue
        try:
            path = Path(fields[5].removesuffix(" (deleted)")).resolve()
        except OSError:
            continue
        if path != target:
            continue
        start = int(fields[0].split("-", 1)[0], 16)
        offset = int(fields[2], 16)
        biases.append(start - offset)
    if not biases:
        raise RuntimeError("GIMP binary mapping not found")
    return min(biases)


def local_symbol_runtime_address(pid: int, binary: Path, symbol: str, kinds: str) -> int:
    completed = subprocess.run(["nm", "-a", str(binary)], text=True, stdout=subprocess.PIPE, check=True)
    offsets = []
    for line in completed.stdout.splitlines():
        match = re.match(rf"^([0-9a-fA-F]+)\s+([{re.escape(kinds)}])\s+{re.escape(symbol)}$", line.strip())
        if match:
            offsets.append(int(match.group(1), 16))
    if len(offsets) != 1:
        raise RuntimeError(f"GIMP local symbol {symbol} not unique: {len(offsets)}")
    return _mapping_bias(pid, binary) + offsets[0]


def gcov_exit_runtime_address(pid: int, binary: Path) -> int:
    return local_symbol_runtime_address(pid, binary, "__gcov_exit", "tT")
