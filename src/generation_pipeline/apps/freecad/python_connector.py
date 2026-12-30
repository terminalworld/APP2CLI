from __future__ import annotations

from pathlib import Path
import re
from types import MappingProxyType
from typing import Any, Mapping

from generation_pipeline.app_connectors import AppConnector, ConnectorError, ConnectorRecord
from generation_pipeline.apps.freecad.observers import (
    observe_document_event,
    observe_mirrors,
    observe_partdesign_move,
    observe_space,
)


FREECAD_APP = "freecad"
FREECAD_PYTHON_BACKEND = "freecad_python_api_v1"


class _DocumentObserver:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def slotRelabelDocument(self, document: Any) -> None:
        self.events.append(
            {
                "signal": "DocRelabled",
                "parameter": {
                    "name": str(document.Name),
                    "label": str(document.Label),
                    "type_id": "App::Document",
                },
            }
        )


class FreeCADPythonAPIConnector(AppConnector):
    app_id = FREECAD_APP
    backend = FREECAD_PYTHON_BACKEND
    capability_catalog: Mapping[str, Mapping[str, Any]] = MappingProxyType(
        {
            "cad.space.create_from_boundaries": {
                "command": "freecad-create-space-from-boundaries",
                "arguments": ["wall_name", "face_names"],
                "argument_sources": {
                    "wall_name": "space_wall",
                    "face_names": "space_faces",
                },
                "observer": "freecad.space.summary",
                "observer_argument_sources": {},
                "artifact_observer": "freecadcmd_reopen",
            },
            "part.mirror.create": {
                "command": "freecad-create-part-mirror",
                "arguments": ["document_name", "source_object_name"],
                "argument_sources": {
                    "document_name": "document",
                    "source_object_name": "source_object",
                },
                "observer": "freecad.mirror.summary",
                "observer_argument_sources": {},
                "artifact_observer": "freecadcmd_reopen",
            },
            "partdesign.feature.move_between_bodies": {
                "command": "freecad-move-feature-between-bodies",
                "arguments": ["feature_name", "source_body_name", "target_body_name"],
                "argument_sources": {
                    "feature_name": "feature",
                    "source_body_name": "source_body",
                    "target_body_name": "target_body",
                },
                "observer": "freecad.partdesign.move.summary",
                "observer_argument_sources": {
                    "feature_name": "feature_name",
                    "source_body_name": "source_body_name",
                    "target_body_name": "target_body_name",
                },
                "artifact_observer": "freecadcmd_reopen",
            },
            "document.label.set": {
                "command": "freecad-set-document-label",
                "arguments": ["document_name", "label"],
                "argument_sources": {
                    "document_name": "document",
                    "label": "label",
                },
                "observer": "freecad.document.relabel_event",
                "observer_argument_sources": {
                    "document_name": "document_name"
                },
                "artifact_observer": None,
            },
        }
    )
    identity_observer_catalog: Mapping[tuple[str, str], str] = MappingProxyType({})

    def __init__(self, *, freecad_module: Any | None = None, arch_module: Any | None = None):
        self._freecad = freecad_module
        self._arch = arch_module
        self.document: Any | None = None
        self._opened_documents: list[str] = []
        self._observer: _DocumentObserver | None = None
        self._seed_mode: str | None = None
        self._launched = False
        self._connected = False

    def _fc(self) -> Any:
        if self._freecad is None:
            import FreeCAD

            self._freecad = FreeCAD
        return self._freecad

    def _arch_module(self) -> Any:
        if self._arch is None:
            import Arch

            self._arch = Arch
        return self._arch

    def launch(self) -> ConnectorRecord:
        module = self._fc()
        self._launched = True
        return ConnectorRecord(
            "launch",
            True,
            {"app": self.app_id, "version": str(module.Version())},
        )

    def connect(self) -> ConnectorRecord:
        if not self._launched:
            raise ConnectorError("launch must be called before connect")
        self._connected = True
        return ConnectorRecord("connect", True, {"backend": self.backend})

    def reset(self, seed: Mapping[str, Any] | None = None) -> ConnectorRecord:
        if not self._connected:
            raise ConnectorError("connect must be called before reset")
        seed = dict(seed or {})
        mode = seed.get("mode")
        self._seed_mode = str(mode) if isinstance(mode, str) else None
        freecad = self._fc()
        if mode == "persisted_pre_artifact":
            artifact_path = seed.get("artifact_path")
            if not isinstance(artifact_path, str) or not Path(artifact_path).is_file():
                raise ConnectorError("persisted seed artifact is missing")
            self.document = freecad.openDocument(str(Path(artifact_path).resolve()))
        elif mode == "declarative_document":
            documents = seed.get("documents")
            if not isinstance(documents, list) or len(documents) != 1:
                raise ConnectorError("declarative seed requires one document")
            document_seed = documents[0]
            if not isinstance(document_seed, Mapping):
                raise ConnectorError("declarative document seed is invalid")
            name = document_seed.get("name")
            label = document_seed.get("label")
            if not isinstance(name, str) or not name or not isinstance(label, str):
                raise ConnectorError("declarative document identity is invalid")
            self.document = freecad.newDocument(name)
            self.document.Label = label
        else:
            raise ConnectorError(f"unsupported FreeCAD seed mode: {mode}")
        self._opened_documents.append(str(self.document.Name))
        self._observer = _DocumentObserver()
        freecad.addDocumentObserver(self._observer)
        self._observer.events.clear()
        return ConnectorRecord(
            "reset",
            True,
            {"document": str(self.document.Name), "seed_mode": mode},
        )

    def _require_document(self) -> Any:
        if self.document is None:
            raise ConnectorError("reset must be called before document operations")
        return self.document

    def _document_alias_exact(self, name: Any) -> bool:
        document = self._require_document()
        if not isinstance(name, str) or not name:
            return False
        return document.Name == name or self._seed_mode == "persisted_pre_artifact"

    @staticmethod
    def _object(document: Any, name: Any, expected_type: str | None = None) -> Any:
        if not isinstance(name, str) or not name:
            raise ConnectorError("FreeCAD object name must be a non-empty string")
        obj = document.getObject(name)
        if obj is None:
            raise ConnectorError(f"FreeCAD object does not exist: {name}")
        if expected_type is not None and not obj.isDerivedFrom(expected_type):
            raise ConnectorError(f"FreeCAD object {name} is not {expected_type}")
        return obj

    def _space(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        document = self._require_document()
        wall = self._object(document, arguments.get("wall_name"))
        face_names = arguments.get("face_names")
        if (
            not isinstance(face_names, list)
            or not face_names
            or not all(isinstance(item, str) and re.fullmatch(r"Face[1-9][0-9]*", item) for item in face_names)
        ):
            raise ConnectorError("space face_names must be a non-empty FaceN list")
        face_count = len(getattr(getattr(wall, "Shape", None), "Faces", []))
        if any(int(name[4:]) > face_count for name in face_names):
            raise ConnectorError("space face_names refer outside the wall shape")
        space = self._arch_module().makeSpace([(wall, list(face_names))])
        document.recompute()
        return {"created_type": str(space.TypeId)}

    def _mirror(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        document = self._require_document()
        if not self._document_alias_exact(arguments.get("document_name")):
            raise ConnectorError("mirror document identity differs from reset seed")
        source = self._object(document, arguments.get("source_object_name"))
        count = sum(obj.isDerivedFrom("Part::Mirroring") for obj in document.Objects)
        base_label = re.sub(r" \(Mirror #[0-9]+\)$", "", str(source.Label))
        mirror = document.addObject("Part::Mirroring", "Mirror")
        mirror.Source = source
        mirror.Label = f"{base_label} (Mirror #{count + 1})"
        mirror.Normal = (0.0, 0.0, 1.0)
        mirror.Base = (0.0, 0.0, 0.0)
        document.recompute()
        return {"created_type": "Part::Mirroring"}

    @staticmethod
    def _linked_objects(value: Any) -> list[Any]:
        if value is None:
            return []
        if hasattr(value, "Name"):
            return [value]
        if isinstance(value, (list, tuple)):
            linked: list[Any] = []
            for item in value:
                linked.extend(FreeCADPythonAPIConnector._linked_objects(item))
            return linked
        return []

    @staticmethod
    def _profile_dependencies(feature: Any) -> list[Any]:
        dependencies: list[Any] = []
        profile = getattr(feature, "Profile", None)
        dependencies.extend(FreeCADPythonAPIConnector._linked_objects(profile))
        for property_name in ("Sections", "ReferenceAxis", "Spine", "AuxiliarySpine"):
            value = getattr(feature, property_name, None)
            dependencies.extend(FreeCADPythonAPIConnector._linked_objects(value))
        unique: dict[str, Any] = {}
        for dependency in dependencies:
            unique[str(dependency.Name)] = dependency
        return list(unique.values())

    def _move_feature(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        document = self._require_document()
        feature = self._object(document, arguments.get("feature_name"))
        source = self._object(
            document, arguments.get("source_body_name"), "PartDesign::Body"
        )
        target = self._object(
            document, arguments.get("target_body_name"), "PartDesign::Body"
        )
        if source is target:
            raise ConnectorError("source and target body must differ")
        dependencies = self._profile_dependencies(feature)
        move = [*dependencies, feature]
        if not all(item in source.Group for item in move):
            raise ConnectorError("feature dependencies do not share the source body")
        source.removeObjects(move)
        target.addObjects(move)
        document.recompute()
        return {"moved_objects": [str(item.Name) for item in move]}

    def _set_document_label(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        document = self._require_document()
        if not self._document_alias_exact(arguments.get("document_name")):
            raise ConnectorError("label document identity differs from reset seed")
        label = arguments.get("label")
        if not isinstance(label, str):
            raise ConnectorError("document label must be a string")
        document.Label = label
        return {"changed_property": "Label"}

    def execute(self, capability: str, arguments: Mapping[str, Any]) -> ConnectorRecord:
        if capability not in self.capability_catalog:
            raise ConnectorError(f"unsupported FreeCAD capability: {capability}")
        methods = {
            "cad.space.create_from_boundaries": self._space,
            "part.mirror.create": self._mirror,
            "partdesign.feature.move_between_bodies": self._move_feature,
            "document.label.set": self._set_document_label,
        }
        details = methods[capability](arguments)
        return ConnectorRecord("execute", True, {"capability": capability, **details})

    def observe(
        self, channel: str, arguments: Mapping[str, Any] | None = None
    ) -> ConnectorRecord:
        document = self._require_document()
        arguments = dict(arguments or {})
        if channel == "freecad.space.summary":
            details = observe_space(document)
        elif channel == "freecad.mirror.summary":
            details = observe_mirrors(document)
        elif channel == "freecad.partdesign.move.summary":
            details = observe_partdesign_move(document, arguments)
        elif channel == "freecad.document.relabel_event":
            if self._observer is None:
                raise ConnectorError("document observer is not installed")
            details = observe_document_event(document, self._observer)
        else:
            raise ConnectorError(f"unsupported FreeCAD observer: {channel}")
        return ConnectorRecord("observe", True, {"channel": channel, **details})

    def export_artifact(self, path: Path) -> ConnectorRecord:
        document = self._require_document()
        path = path.resolve()
        if path.suffix.lower() != ".fcstd":
            raise ConnectorError("FreeCAD artifact must end with .FCStd")
        path.parent.mkdir(parents=True, exist_ok=True)
        document.saveCopy(str(path))
        return ConnectorRecord("export_artifact", True, {"path": str(path)})

    def teardown(self) -> ConnectorRecord:
        freecad = self._fc()
        if self._observer is not None:
            freecad.removeDocumentObserver(self._observer)
            self._observer = None
        for name in reversed(self._opened_documents):
            if name in freecad.listDocuments():
                freecad.closeDocument(name)
        self._opened_documents.clear()
        self.document = None
        self._connected = False
        self._launched = False
        self._seed_mode = None
        return ConnectorRecord("teardown", True, {"remaining_documents": 0})


__all__ = [
    "FREECAD_APP",
    "FREECAD_PYTHON_BACKEND",
    "FreeCADPythonAPIConnector",
]
