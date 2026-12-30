from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
from typing import Any


CLI_MODULE = "cli_anything.libreoffice.libreoffice_cli"


class CLICatalogAgent:
    def __init__(
        self,
        *,
        python_executable: Path,
        harness_root: Path,
        working_directory: Path,
        timeout_seconds: int,
    ):
        self.python_executable = python_executable
        self.harness_root = harness_root
        self.working_directory = working_directory
        self.timeout_seconds = timeout_seconds

    def help_text(self, argv: list[str]) -> str:
        env = os.environ.copy()
        existing = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(self.harness_root)
        if existing:
            env["PYTHONPATH"] += os.pathsep + existing
        completed = subprocess.run(
            [str(self.python_executable), "-m", CLI_MODULE, *argv, "--help"],
            cwd=self.working_directory,
            env=env,
            text=True,
            capture_output=True,
            timeout=self.timeout_seconds,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"CLI help failed for {argv}: {completed.stderr.strip()}"
            )
        return completed.stdout

    @staticmethod
    def command_names(help_text: str) -> list[str]:
        in_commands = False
        names = []
        for line in help_text.splitlines():
            if line.strip() == "Commands:":
                in_commands = True
                continue
            if in_commands:
                match = re.match(r"^  ([a-z][a-z0-9-]+)\s{2,}", line)
                if match:
                    names.append(match.group(1))
                elif line.strip() and not line.startswith(" "):
                    break
        return names

    def run(self) -> dict[str, Any]:
        groups: dict[str, Any] = {}
        for group in ("document", "writer", "export"):
            group_help = self.help_text([group])
            commands = self.command_names(group_help)
            groups[group] = {
                "help": group_help,
                "commands": {
                    command: self.help_text([group, command])
                    for command in commands
                },
            }
        return {
            "schema_version": 1,
            "module": CLI_MODULE,
            "groups": groups,
        }
