from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class PipelineConfig:
    provider: str
    model: str
    api_key_env: str
    base_url: str
    codex_path: str
    source_gui_test: Path | None
    gui_observations: Path | None
    harness_root: Path
    python_executable: Path
    output_root: Path
    replay_dir: Path
    max_repair_rounds: int = 1
    timeout_seconds: int = 180
    prior_retrieval_enabled: bool = False
    prior_index_path: Path | None = None
    temperature: float = 0.5
    top_p: float = 0.7
    seed: int = 42
    codex_profile: str | None = None

    @classmethod
    def load(
        cls,
        config_path: Path,
        *,
        provider: str | None = None,
        model: str | None = None,
    ) -> "PipelineConfig":
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        base = config_path.resolve().parent

        def resolve(value: str) -> Path:
            path = Path(value).expanduser()
            return Path(os.path.abspath(path if path.is_absolute() else base / path))

        selected_provider = (
            provider
            or os.environ.get("GUI_CLI_LLM_PROVIDER")
            or raw.get("provider", "codex_cli")
        )
        selected_model = (
            model
            if model is not None
            else os.environ.get("GUI_CLI_LLM_MODEL", raw.get("model", ""))
        )
        base_url = os.environ.get(
            "GUI_CLI_LLM_BASE_URL",
            raw.get("base_url", "https://api.openai.com/v1"),
        )
        result = cls(
            provider=selected_provider,
            model=selected_model,
            api_key_env=raw.get("api_key_env", "GUI_CLI_LLM_API_KEY"),
            base_url=base_url.rstrip("/"),
            codex_path=raw.get("codex_path", "codex"),
            source_gui_test=(
                resolve(raw["source_gui_test"]) if raw.get("source_gui_test") else None
            ),
            gui_observations=(
                resolve(raw["gui_observations"]) if raw.get("gui_observations") else None
            ),
            harness_root=resolve(
                os.environ.get("GUI_CLI_HARNESS_ROOT", raw["harness_root"])
            ),
            python_executable=resolve(
                os.environ.get(
                    "GUI_CLI_PYTHON_EXECUTABLE", raw["python_executable"]
                )
            ),
            output_root=resolve(raw.get("output_root", "pipeline_runs")),
            replay_dir=resolve(raw.get("replay_dir", "pipeline_replay")),
            max_repair_rounds=int(raw.get("max_repair_rounds", 1)),
            timeout_seconds=int(raw.get("timeout_seconds", 180)),
            prior_retrieval_enabled=bool(
                raw.get("prior_retrieval_enabled", False)
            ),
            prior_index_path=(
                resolve(raw["prior_index_path"])
                if raw.get("prior_index_path")
                else None
            ),
            temperature=float(
                os.environ.get(
                    "GUI_CLI_LLM_TEMPERATURE", raw.get("temperature", 0.5)
                )
            ),
            top_p=float(
                os.environ.get("GUI_CLI_LLM_TOP_P", raw.get("top_p", 0.7))
            ),
            seed=int(os.environ.get("GUI_CLI_LLM_SEED", raw.get("seed", 42))),
            codex_profile=(
                os.environ.get("GUI_CLI_CODEX_PROFILE")
                or raw.get("codex_profile")
                or None
            ),
        )
        result.validate()
        return result

    def validate(self) -> None:
        if self.provider not in {"codex_cli", "openai_compatible", "replay"}:
            raise ValueError(f"Unsupported LLM provider: {self.provider}")
        if self.provider == "openai_compatible" and not self.model:
            raise ValueError("openai_compatible provider requires a model name")
        if self.max_repair_rounds < 0:
            raise ValueError("max_repair_rounds cannot be negative")
        if self.timeout_seconds < 1:
            raise ValueError("timeout_seconds must be positive")
        if not 0 <= self.temperature <= 2:
            raise ValueError("temperature must be between 0 and 2")
        if not 0 < self.top_p <= 1:
            raise ValueError("top_p must be greater than 0 and at most 1")
        if not 0 <= self.seed <= 2_147_483_647:
            raise ValueError("seed must be between 0 and 2147483647")
        if self.prior_retrieval_enabled and self.prior_index_path is None:
            raise ValueError(
                "prior_retrieval_enabled requires prior_index_path"
            )
        for path, label in (
            (self.source_gui_test, "source_gui_test"),
            (self.gui_observations, "gui_observations"),
            (self.harness_root, "harness_root"),
            (self.python_executable, "python_executable"),
        ):
            if path is not None and not path.exists():
                raise FileNotFoundError(f"{label} does not exist: {path}")
        if (
            self.prior_retrieval_enabled
            and self.prior_index_path is not None
            and not self.prior_index_path.is_file()
        ):
            raise FileNotFoundError(
                f"prior_index_path does not exist: {self.prior_index_path}"
            )

    def public_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key, value in tuple(data.items()):
            if isinstance(value, Path):
                data[key] = str(value)
        data["api_key_present"] = bool(os.environ.get(self.api_key_env))
        return data
