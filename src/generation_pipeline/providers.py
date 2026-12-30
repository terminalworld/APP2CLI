from __future__ import annotations

from abc import ABC, abstractmethod
import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest

from generation_pipeline.config import PipelineConfig


class ProviderError(RuntimeError):
    pass


class LLMProvider(ABC):
    @abstractmethod
    def complete_json(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        user_prompt: str,
        output_schema: dict[str, Any],
    ) -> dict[str, Any]:
        raise NotImplementedError


def parse_json_response(text: str, label: str) -> dict[str, Any]:
    candidate = text.strip()
    if candidate.startswith("```"):
        lines = candidate.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        candidate = "\n".join(lines).strip()
    try:
        result = json.loads(candidate)
    except json.JSONDecodeError as exc:
        raise ProviderError(f"{label} returned invalid JSON: {exc}") from exc
    if not isinstance(result, dict):
        raise ProviderError(f"{label} must return a JSON object")
    return result


class ReplayProvider(LLMProvider):
    def __init__(self, replay_dir: Path):
        self.replay_dir = replay_dir

    def complete_json(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        user_prompt: str,
        output_schema: dict[str, Any],
    ) -> dict[str, Any]:
        del system_prompt, user_prompt, output_schema
        path = self.replay_dir / f"{agent_name}.json"
        if not path.is_file():
            raise ProviderError(f"Replay response missing: {path}")
        return parse_json_response(path.read_text(encoding="utf-8"), str(path))


class CodexCLIProvider(LLMProvider):
    def __init__(self, config: PipelineConfig, working_directory: Path):
        self.config = config
        self.working_directory = working_directory

    def complete_json(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        user_prompt: str,
        output_schema: dict[str, Any],
    ) -> dict[str, Any]:
        prompt = (
            f"You are the {agent_name} in a GUI-to-CLI test migration pipeline.\n"
            f"{system_prompt}\n\nINPUT\n{user_prompt}\n\n"
            "Return only the JSON object required by the output schema. "
            "Do not edit files, execute tools, or wrap JSON in Markdown."
        )
        with tempfile.TemporaryDirectory(prefix="codex-provider-") as temp_dir:
            schema_path = Path(temp_dir) / "schema.json"
            output_path = Path(temp_dir) / "response.json"
            schema_path.write_text(
                json.dumps(output_schema, indent=2), encoding="utf-8"
            )
            command = [self.config.codex_path]
            if self.config.codex_profile:
                command.extend(["--profile", self.config.codex_profile])
            command.extend([
                "exec",
                "--sandbox",
                "read-only",
                "--ephemeral",
                "--skip-git-repo-check",
                "--color",
                "never",
                "--cd",
                str(self.working_directory),
                "--output-schema",
                str(schema_path),
                "--output-last-message",
                str(output_path),
            ])
            if self.config.model:
                command.extend(["--model", self.config.model])
            command.append("-")
            completed = subprocess.run(
                command,
                input=prompt,
                text=True,
                capture_output=True,
                timeout=self.config.timeout_seconds,
                check=False,
            )
            if completed.returncode != 0:
                raise ProviderError(
                    f"Codex CLI agent {agent_name} failed with exit "
                    f"{completed.returncode}: {completed.stderr[-2000:]}"
                )
            if not output_path.is_file():
                raise ProviderError(
                    f"Codex CLI agent {agent_name} produced no final response"
                )
            return parse_json_response(
                output_path.read_text(encoding="utf-8"),
                f"Codex CLI agent {agent_name}",
            )


class OpenAICompatibleProvider(LLMProvider):
    def __init__(self, config: PipelineConfig):
        self.config = config

    def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        api_key = os.environ.get(self.config.api_key_env)
        if not api_key:
            raise ProviderError(
                f"Set API key in environment variable {self.config.api_key_env}"
            )
        endpoint = self.config.base_url + "/chat/completions"
        request = urlrequest.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlrequest.urlopen(
                request, timeout=self.config.timeout_seconds
            ) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urlerror.URLError, json.JSONDecodeError) as exc:
            raise ProviderError(f"OpenAI-compatible request failed: {exc}") from exc

    def complete_json(
        self,
        *,
        agent_name: str,
        system_prompt: str,
        user_prompt: str,
        output_schema: dict[str, Any],
    ) -> dict[str, Any]:
        schema_instruction = json.dumps(output_schema, separators=(",", ":"))
        messages = [
            {
                "role": "system",
                "content": (
                    f"You are the {agent_name}. {system_prompt} "
                    "Return exactly one JSON object, without Markdown."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"OUTPUT JSON SCHEMA:\n{schema_instruction}\n\n"
                    f"INPUT:\n{user_prompt}"
                ),
            },
        ]
        payload = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "top_p": self.config.top_p,
            "seed": self.config.seed,
            "response_format": {"type": "json_object"},
        }
        try:
            response = self._request(payload)
        except ProviderError as first_error:
            payload.pop("response_format", None)
            try:
                response = self._request(payload)
            except ProviderError:
                raise first_error
        try:
            content = response["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(
                "OpenAI-compatible response lacks choices[0].message.content"
            ) from exc
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        if not isinstance(content, str):
            raise ProviderError("OpenAI-compatible message content is not text")
        return parse_json_response(content, f"API agent {agent_name}")


def build_provider(config: PipelineConfig, working_directory: Path) -> LLMProvider:
    if config.provider == "replay":
        return ReplayProvider(config.replay_dir)
    if config.provider == "codex_cli":
        return CodexCLIProvider(config, working_directory)
    if config.provider == "openai_compatible":
        return OpenAICompatibleProvider(config)
    raise ValueError(f"Unsupported provider: {config.provider}")
