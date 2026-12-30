from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
from typing import Any, Mapping, Sequence


SESSION_ENVIRONMENT_KEYS = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
)


@dataclass(frozen=True)
class SSHExecutionResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool


@dataclass
class SSHProjectExecutor:
    destination: str
    local_project: Path
    remote_project: Path
    environment: dict[str, str] = field(default_factory=dict)
    path_overrides: dict[Path, Path] = field(default_factory=dict)
    multiplex: bool = True
    compression: bool = False
    control_persist_seconds: int = 60
    ssh_options: tuple[str, ...] = (
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=8",
    )
    _session_environment: dict[str, str] | None = field(
        default=None, init=False, repr=False
    )
    _control_directory: Path | None = field(default=None, init=False, repr=False)
    _control_path: Path | None = field(default=None, init=False, repr=False)
    _multiplex_started: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        self.local_project = Path(os.path.abspath(self.local_project))
        if not self.destination or any(char.isspace() for char in self.destination):
            raise ValueError("SSH destination must be a non-empty token")
        if not self.remote_project.is_absolute():
            raise ValueError("remote project path must be absolute")
        if self.control_persist_seconds < 0:
            raise ValueError("control persist seconds must be non-negative")
        self.path_overrides = {
            Path(os.path.abspath(source)): Path(target)
            for source, target in self.path_overrides.items()
        }

    @classmethod
    def from_mapping(
        cls, value: Mapping[str, Any], *, local_project: Path
    ) -> "SSHProjectExecutor":
        overrides = value.get("path_overrides", {})
        environment = value.get("environment", {})
        if not isinstance(overrides, Mapping) or not isinstance(
            environment, Mapping
        ):
            raise ValueError("SSH path_overrides and environment must be mappings")
        multiplex = value.get("multiplex", True)
        compression = value.get("compression", False)
        if not isinstance(multiplex, bool) or not isinstance(compression, bool):
            raise ValueError("SSH multiplex and compression must be booleans")
        return cls(
            destination=str(value["destination"]),
            local_project=local_project,
            remote_project=Path(str(value["remote_project"])),
            environment={str(key): str(item) for key, item in environment.items()},
            path_overrides={
                Path(str(source)): Path(str(target))
                for source, target in overrides.items()
            },
            multiplex=multiplex,
            compression=compression,
            control_persist_seconds=int(value.get("control_persist_seconds", 60)),
        )

    def _multiplex_options(self, *, master: str = "auto") -> list[str]:
        if not self.multiplex:
            return []
        if self._control_path is None:
            raise RuntimeError("SSH multiplexing has not been initialized")
        return [
            "-o",
            f"ControlMaster={master}",
            "-o",
            f"ControlPath={self._control_path}",
            "-o",
            f"ControlPersist={self.control_persist_seconds}",
        ]

    def open(self) -> None:
        if not self.multiplex or self._multiplex_started:
            return
        temporary_root = "/tmp" if Path("/tmp").is_dir() else None
        self._control_directory = Path(
            tempfile.mkdtemp(prefix="gui-cli-ssh-", dir=temporary_root)
        )
        self._control_path = self._control_directory / "control"
        try:
            self._run_checked(
                [
                    "ssh",
                    *self.ssh_options,
                    *self._multiplex_options(master="yes"),
                    "-N",
                    "-f",
                    self.destination,
                ],
                timeout_seconds=15,
            )
        except BaseException:
            shutil.rmtree(self._control_directory, ignore_errors=True)
            self._control_directory = None
            self._control_path = None
            raise
        self._multiplex_started = True

    def close(self) -> None:
        try:
            if self._multiplex_started and self._control_path is not None:
                subprocess.run(
                    [
                        "ssh",
                        *self.ssh_options,
                        "-o",
                        f"ControlPath={self._control_path}",
                        "-O",
                        "exit",
                        self.destination,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
        finally:
            if self._control_directory is not None:
                shutil.rmtree(self._control_directory, ignore_errors=True)
            self._control_directory = None
            self._control_path = None
            self._multiplex_started = False

    def __enter__(self) -> "SSHProjectExecutor":
        self.open()
        return self

    def __exit__(self, *_error: object) -> None:
        self.close()

    def _ssh_command(self, remote_command: str) -> list[str]:
        return [
            "ssh",
            *self.ssh_options,
            *self._multiplex_options(),
            self.destination,
            remote_command,
        ]

    def _rsync_command(self) -> str:
        return shlex.join(
            ["ssh", *self.ssh_options, *self._multiplex_options()]
        )

    def map_path(self, path: Path) -> Path:
        absolute = Path(os.path.abspath(path))
        candidates = [
            *self.path_overrides.items(),
            (self.local_project, self.remote_project),
        ]
        candidates.sort(key=lambda item: len(item[0].parts), reverse=True)
        for candidate_path in (absolute, path.resolve()):
            for local_root, remote_root in candidates:
                for candidate_root in (local_root, local_root.resolve()):
                    try:
                        relative = candidate_path.relative_to(candidate_root)
                    except ValueError:
                        continue
                    return remote_root / relative
        raise ValueError(f"path is outside configured mappings: {absolute}")

    def unmap_path(self, path: Path) -> Path:
        candidates = [
            *((target, source) for source, target in self.path_overrides.items()),
            (self.remote_project, self.local_project),
        ]
        candidates.sort(key=lambda item: len(item[0].parts), reverse=True)
        for remote_root, local_root in candidates:
            try:
                relative = path.relative_to(remote_root)
            except ValueError:
                continue
            return local_root / relative
        raise ValueError(f"remote path is outside configured mappings: {path}")

    def map_value(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {key: self.map_value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.map_value(item) for item in value]
        if isinstance(value, str) and value.startswith("/"):
            try:
                return str(self.map_path(Path(value)))
            except ValueError:
                return value
        return value

    def unmap_value(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {key: self.unmap_value(item) for key, item in value.items()}
        if isinstance(value, list):
            return [self.unmap_value(item) for item in value]
        if isinstance(value, str) and value.startswith("/"):
            try:
                return str(self.unmap_path(Path(value)))
            except ValueError:
                return value
        return value

    def write_mapped_json(self, source: Path, destination: Path) -> None:
        value = json.loads(source.read_text(encoding="utf-8"))
        destination.write_text(
            json.dumps(self.map_value(value), ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )

    def rewrite_local_json_paths(self, root: Path) -> None:
        for path in sorted(root.rglob("*.json")):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            mapped = self.unmap_value(value)
            path.write_text(
                json.dumps(mapped, ensure_ascii=False, indent=2, sort_keys=True)
                + "\n",
                encoding="utf-8",
            )

    def _text_path_replacements(self, *, reverse: bool) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        for source, target in self.path_overrides.items():
            pairs.append((str(source), str(target)))
            resolved = str(source.resolve())
            if resolved != str(source):
                pairs.append((resolved, str(target)))
        pairs.append((str(self.local_project), str(self.remote_project)))
        if reverse:
            pairs = [(target, source) for source, target in pairs]
        return sorted(pairs, key=lambda item: len(item[0]), reverse=True)

    def _rewrite_text_file(self, path: Path, *, reverse: bool) -> None:
        try:
            value = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return
        for source, target in self._text_path_replacements(reverse=reverse):
            value = value.replace(source, target)
        path.write_text(value, encoding="utf-8")

    def rewrite_local_text_paths(self, root: Path) -> None:
        for path in sorted(item for item in root.rglob("*") if item.is_file()):
            self._rewrite_text_file(path, reverse=True)

    def _run_checked(
        self, argv: Sequence[str], *, timeout_seconds: int = 60
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=True,
        )

    def preflight(self) -> dict[str, str]:
        self.open()
        completed = self._run_checked(
            self._ssh_command("systemctl --user show-environment"),
            timeout_seconds=15,
        )
        session: dict[str, str] = {}
        allowed = set(SESSION_ENVIRONMENT_KEYS)
        for line in completed.stdout.splitlines():
            key, separator, value = line.partition("=")
            if separator and key in allowed:
                session[key] = value
        self._session_environment = session
        return dict(session)

    def _ensure_remote_directory(self, path: Path) -> None:
        self._run_checked(
            self._ssh_command("mkdir -p " + shlex.quote(str(path))),
            timeout_seconds=15,
        )

    def sync_to_remote(
        self,
        local_path: Path,
        *,
        rewrite_text_paths: bool = False,
        delete: bool = False,
    ) -> Path:
        self.open()
        local_path = local_path.resolve()
        remote_path = self.map_path(local_path)
        self._ensure_remote_directory(remote_path.parent)
        with tempfile.TemporaryDirectory() as temporary:
            source_path = local_path
            if rewrite_text_paths:
                copied = Path(temporary) / local_path.name
                if local_path.is_dir():
                    shutil.copytree(local_path, copied)
                    for path in sorted(
                        item for item in copied.rglob("*") if item.is_file()
                    ):
                        self._rewrite_text_file(path, reverse=False)
                else:
                    shutil.copy2(local_path, copied)
                    self._rewrite_text_file(copied, reverse=False)
                source_path = copied
            source = str(source_path) + ("/" if source_path.is_dir() else "")
            destination = f"{self.destination}:{remote_path}"
            if source_path.is_dir():
                destination += "/"
            flags = "-az" if self.compression else "-a"
            argv = ["rsync", flags]
            if delete and source_path.is_dir():
                argv.append("--delete")
            argv.extend(["-e", self._rsync_command(), source, destination])
            self._run_checked(argv)
        return remote_path

    def sync_from_remote(self, remote_path: Path) -> Path:
        self.open()
        local_path = self.unmap_path(remote_path)
        local_path.mkdir(parents=True, exist_ok=True)
        self._run_checked(
            [
                "rsync",
                "-az" if self.compression else "-a",
                "-e",
                self._rsync_command(),
                f"{self.destination}:{remote_path}/",
                str(local_path) + "/",
            ]
        )
        return local_path

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: int,
        extra_environment: Mapping[str, str] | None = None,
    ) -> SSHExecutionResult:
        self.open()
        if self._session_environment is None:
            self.preflight()
        mapped_argv = [
            str(self.map_path(Path(item)))
            if item.startswith("/") and self._is_mappable(Path(item))
            else item
            for item in argv
        ]
        remote_cwd = self.map_path(cwd)
        environment = {
            **(self._session_environment or {}),
            **self.environment,
            **dict(extra_environment or {}),
        }
        command = "cd " + shlex.quote(str(remote_cwd)) + " && "
        if environment:
            command += "env " + " ".join(
                f"{key}={shlex.quote(value)}"
                for key, value in sorted(environment.items())
            ) + " "
        command += shlex.join(mapped_argv)
        try:
            completed = subprocess.run(
                self._ssh_command(command),
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            return SSHExecutionResult(
                returncode=124,
                stdout=str(error.stdout or ""),
                stderr=str(error.stderr or ""),
                timed_out=True,
            )
        return SSHExecutionResult(
            returncode=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
            timed_out=False,
        )

    def _is_mappable(self, path: Path) -> bool:
        try:
            self.map_path(path)
        except ValueError:
            return False
        return True
