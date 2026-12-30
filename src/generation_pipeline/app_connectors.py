from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping


OFFLINE_BASELINE_BACKEND = "cli_anything_document_patch_v1"
SAME_APP_BACKEND = "libreoffice_uno_v1"


class ConnectorError(RuntimeError):
    pass


@dataclass(frozen=True)
class ConnectorRecord:
    operation: str
    passed: bool
    details: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AppConnector(ABC):
    backend: str

    @abstractmethod
    def launch(self) -> ConnectorRecord:
        pass

    @abstractmethod
    def connect(self) -> ConnectorRecord:
        pass

    @abstractmethod
    def reset(self, seed: Mapping[str, Any] | None = None) -> ConnectorRecord:
        pass

    @abstractmethod
    def execute(
        self, capability: str, arguments: Mapping[str, Any]
    ) -> ConnectorRecord:
        pass

    @abstractmethod
    def observe(
        self, channel: str, arguments: Mapping[str, Any] | None = None
    ) -> ConnectorRecord:
        pass

    @abstractmethod
    def export_artifact(self, path: Path) -> ConnectorRecord:
        pass

    @abstractmethod
    def teardown(self) -> ConnectorRecord:
        pass


ConnectorFactory = Callable[[], AppConnector]


__all__ = [
    "AppConnector",
    "ConnectorError",
    "ConnectorFactory",
    "ConnectorRecord",
    "OFFLINE_BASELINE_BACKEND",
    "SAME_APP_BACKEND",
]
