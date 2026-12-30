from __future__ import annotations

from typing import Any, Mapping

from generation_pipeline.app_connectors import AppConnector, ConnectorError, SAME_APP_BACKEND
from generation_pipeline.apps.freecad.app_registry import (
    FREECAD_APP,
    FREECAD_PYTHON_BACKEND,
    REGISTRATION as FREECAD_REGISTRATION,
)
from generation_pipeline.apps.libreoffice.app_registry import (
    CALC_APP,
    IMPRESS_APP,
    WRITER_APP,
    app_registration as libreoffice_registration,
    registered_apps as registered_libreoffice_apps,
)


def registered_apps() -> tuple[str, ...]:
    return (*registered_libreoffice_apps(), FREECAD_APP)


def app_registration(app_id: str) -> Any:
    if app_id == FREECAD_APP:
        return FREECAD_REGISTRATION
    return libreoffice_registration(app_id)


def app_backend(app_id: str) -> str:
    return FREECAD_PYTHON_BACKEND if app_id == FREECAD_APP else SAME_APP_BACKEND


def create_connector(app_id: str, **options: Any) -> AppConnector:
    registration = app_registration(app_id)
    connector = registration.connector_factory(**options)
    if getattr(connector, "app_id", app_id) != app_id:
        raise ConnectorError(f"Connector factory changed app identity: {app_id}")
    return connector


def capability_catalog_for_app(app_id: str) -> Mapping[str, Mapping[str, Any]]:
    return app_registration(app_id).capability_catalog


def identity_observer_catalog_for_app(
    app_id: str,
) -> Mapping[tuple[str, str], str]:
    return app_registration(app_id).identity_observer_catalog


def observer_channels_for_app(app_id: str) -> frozenset[str]:
    channels = {
        str(record["observer"])
        for record in capability_catalog_for_app(app_id).values()
        if isinstance(record.get("observer"), str)
    }
    return frozenset(channels)


__all__ = [
    "CALC_APP",
    "FREECAD_APP",
    "FREECAD_PYTHON_BACKEND",
    "IMPRESS_APP",
    "WRITER_APP",
    "app_backend",
    "app_registration",
    "capability_catalog_for_app",
    "create_connector",
    "identity_observer_catalog_for_app",
    "observer_channels_for_app",
    "registered_apps",
]
