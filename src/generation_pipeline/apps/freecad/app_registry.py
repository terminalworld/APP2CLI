from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from generation_pipeline.app_connectors import AppConnector, ConnectorError
from generation_pipeline.apps.freecad.python_connector import (
    FREECAD_APP,
    FREECAD_PYTHON_BACKEND,
    FreeCADPythonAPIConnector,
)


@dataclass(frozen=True)
class FreeCADAppRegistration:
    app_id: str = FREECAD_APP
    document_kind: str = "freecad"
    artifact_suffix: str = ".FCStd"
    capability_namespace: str = ""
    observer_namespace: str = "freecad."
    backend: str = FREECAD_PYTHON_BACKEND
    connector_factory: Callable[..., AppConnector] = FreeCADPythonAPIConnector
    connector_type: type[AppConnector] = FreeCADPythonAPIConnector

    @property
    def capability_catalog(self) -> Mapping[str, Mapping[str, Any]]:
        return self.connector_type.capability_catalog

    @property
    def identity_observer_catalog(self) -> Mapping[tuple[str, str], str]:
        return self.connector_type.identity_observer_catalog


REGISTRATION = FreeCADAppRegistration()


def app_registration(app_id: str) -> FreeCADAppRegistration:
    if app_id != FREECAD_APP:
        raise ConnectorError(f"Unsupported FreeCAD app identity: {app_id}")
    return REGISTRATION


def create_connector(**options: Any) -> FreeCADPythonAPIConnector:
    return FreeCADPythonAPIConnector(**options)


__all__ = [
    "FREECAD_APP",
    "FREECAD_PYTHON_BACKEND",
    "FreeCADAppRegistration",
    "FreeCADPythonAPIConnector",
    "REGISTRATION",
    "app_registration",
    "create_connector",
]
