from __future__ import annotations

from types import MappingProxyType
from typing import Any, Mapping

from generation_pipeline.app_connectors import ConnectorError, ConnectorRecord
from generation_pipeline.apps.freecad.python_connector import FreeCADPythonAPIConnector, _DocumentObserver
from generation_pipeline.apps.freecad.extended_observers import (
    observe_document_event,
    observe_move_rejection,
    observe_visibility,
)


FREECAD_INTERFACE_BACKEND = "freecad_python_api_v2_interface"


class _ExtendedDocumentObserver(_DocumentObserver):
    def slotActivateDocument(self, document: Any) -> None:
        self.events.append(
            {
                "signal": "DocActivated",
                "parameter": {"name": str(document.Name), "type_id": "App::Document"},
            }
        )

    def slotCreatedObject(self, obj: Any) -> None:
        self.events.append(
            {
                "signal": "ObjCreated",
                "parameter": {"name": str(obj.Name), "type_id": str(obj.TypeId)},
            }
        )

    def slotDeletedObject(self, obj: Any) -> None:
        try:
            parameter = {"name": str(obj.Name), "type_id": str(obj.TypeId)}
        except ReferenceError:
            parameter = {"deleted_object": True}
        self.events.append({"signal": "ObjDeleted", "parameter": parameter})


_EXTRA_CAPABILITIES: dict[str, Mapping[str, Any]] = {
    "cad.object.visibility.toggle": {
        "command": "freecad-toggle-object-visibility",
        "arguments": ["target_name"],
        "argument_sources": {"target_name": "$source_argument:target"},
        "observer": "freecad.object.visibility",
        "observer_argument_sources": {"target_name": "target_name"},
        "artifact_observer": "freecadcmd_reopen",
    },
    "part.mirror.create_from_labeled_object": {
        "command": "freecad-create-part-mirror",
        "arguments": ["document_name", "source_object_name"],
        "argument_sources": {
            "document_name": "document",
            "source_object_name": "source_object_name",
        },
        "observer": "freecad.mirror.summary",
        "observer_argument_sources": {},
        "artifact_observer": "freecadcmd_reopen",
    },
    "part_design.feature.move": {
        "command": "freecad-attempt-move-dependent-feature",
        "arguments": ["feature_name"],
        "argument_sources": {"feature_name": "selected_feature"},
        "observer": "freecad.partdesign.move_rejection.summary",
        "observer_argument_sources": {"feature_name": "feature_name"},
        "artifact_observer": "freecadcmd_reopen",
    },
    "document.activate": {
        "command": "freecad-activate-document",
        "arguments": ["document_name"],
        "argument_sources": {"document_name": "document_name"},
        "observer": "freecad.document.event",
        "observer_argument_sources": {"document_name": "document_name"},
        "artifact_observer": None,
    },
    "document.object.create": {
        "command": "freecad-create-document-object",
        "arguments": ["document_name", "type_id", "object_name"],
        "argument_sources": {
            "document_name": "document",
            "type_id": "type",
            "object_name": "name",
        },
        "observer": "freecad.document.event",
        "observer_argument_sources": {"document_name": "document_name"},
        "artifact_observer": None,
    },
    "document.object.delete": {
        "command": "freecad-delete-document-object",
        "arguments": ["document_name", "object_name"],
        "argument_sources": {"document_name": "document", "object_name": "object_name"},
        "observer": "freecad.document.event",
        "observer_argument_sources": {"document_name": "document_name"},
        "artifact_observer": None,
    },
}


class FreeCADExtendedConnector(FreeCADPythonAPIConnector):
    backend = FREECAD_INTERFACE_BACKEND
    capability_catalog = MappingProxyType(
        {**dict(FreeCADPythonAPIConnector.capability_catalog), **_EXTRA_CAPABILITIES}
    )

    def reset(self, seed: Mapping[str, Any] | None = None) -> ConnectorRecord:
        result = super().reset(seed)
        freecad = self._fc()
        seed = dict(seed or {})
        if seed.get("mode") == "declarative_document":
            document_seed = seed.get("documents", [{}])[0]
            for object_seed in document_seed.get("objects", []):
                if not isinstance(object_seed, Mapping):
                    raise ConnectorError("Interface declarative object seed is invalid")
                name = object_seed.get("name")
                label = object_seed.get("label")
                type_id = object_seed.get("type_id")
                if not all(isinstance(item, str) and item for item in (name, label, type_id)):
                    raise ConnectorError("Interface declarative object identity is invalid")
                if self.document.getObject(name) is not None:
                    raise ConnectorError("Interface declarative object already exists")
                obj = self.document.addObject(type_id, name)
                obj.Label = label
        if self._observer is not None:
            freecad.removeDocumentObserver(self._observer)
        self._observer = _ExtendedDocumentObserver()
        freecad.addDocumentObserver(self._observer)
        self._observer.events.clear()
        return result

    def _toggle_visibility(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        document = self._require_document()
        obj = self._object(document, arguments.get("target_name"))
        obj.Visibility = not bool(obj.Visibility)
        document.recompute()
        return {"changed_property": "Visibility"}

    def _attempt_dependent_move(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        document = self._require_document()
        feature = self._object(document, arguments.get("feature_name"))
        bodies = [obj for obj in document.Objects if obj.isDerivedFrom("PartDesign::Body")]
        source = [body for body in bodies if feature in body.Group]
        if len(source) != 1:
            raise ConnectorError("selected feature has no unique source body")
        origin_features = list(source[0].Origin.OriginFeatures)
        blocked = False
        for dependency in self._profile_dependencies(feature):
            support = self._linked_objects(getattr(dependency, "AttachmentSupport", None))
            if any(item not in origin_features for item in support):
                blocked = True
        if not blocked:
            raise ConnectorError("selected feature has no non-movable dependency")
        return {"rejected": True, "reason": "non_movable_dependency"}

    def _activate_document(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        document = self._require_document()
        if not self._document_alias_exact(arguments.get("document_name")):
            raise ConnectorError("activation document identity differs from reset seed")
        self._fc().setActiveDocument(document.Name)
        return {"activated": document.Name}

    def _create_document_object(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        document = self._require_document()
        if not self._document_alias_exact(arguments.get("document_name")):
            raise ConnectorError("object-create document identity differs from reset seed")
        type_id = arguments.get("type_id")
        object_name = arguments.get("object_name")
        if not isinstance(type_id, str) or not type_id or not isinstance(object_name, str) or not object_name:
            raise ConnectorError("object-create identity is invalid")
        if document.getObject(object_name) is not None:
            raise ConnectorError("object-create target already exists")
        obj = document.addObject(type_id, object_name)
        return {"created_object": str(obj.Name)}

    def _delete_document_object(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        document = self._require_document()
        if not self._document_alias_exact(arguments.get("document_name")):
            raise ConnectorError("object-delete document identity differs from reset seed")
        obj = self._object(document, arguments.get("object_name"))
        name = str(obj.Name)
        document.removeObject(name)
        return {"deleted_object": name}

    def execute(self, capability: str, arguments: Mapping[str, Any]) -> ConnectorRecord:
        methods = {
            "cad.object.visibility.toggle": self._toggle_visibility,
            "part.mirror.create_from_labeled_object": self._mirror,
            "part_design.feature.move": self._attempt_dependent_move,
            "document.activate": self._activate_document,
            "document.object.create": self._create_document_object,
            "document.object.delete": self._delete_document_object,
        }
        if capability not in methods:
            return super().execute(capability, arguments)
        details = methods[capability](arguments)
        return ConnectorRecord("execute", True, {"capability": capability, **details})

    def observe(self, channel: str, arguments: Mapping[str, Any] | None = None) -> ConnectorRecord:
        document = self._require_document()
        arguments = dict(arguments or {})
        if channel == "freecad.object.visibility":
            details = observe_visibility(document, arguments)
        elif channel == "freecad.partdesign.move_rejection.summary":
            details = observe_move_rejection(document, arguments)
        elif channel == "freecad.document.event":
            if self._observer is None:
                raise ConnectorError("document observer is not installed")
            details = observe_document_event(document, self._observer)
        else:
            return super().observe(channel, arguments)
        return ConnectorRecord("observe", True, {"channel": channel, **details})


__all__ = ["FREECAD_INTERFACE_BACKEND", "FreeCADExtendedConnector"]
