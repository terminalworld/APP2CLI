from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from threading import Lock
from typing import Any, Mapping


def canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def content_key(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class ContentAddressedJSONCache:
    def __init__(
        self,
        root: Path,
        namespace: str,
        *,
        audit_log: Path | None = None,
        identity_fields: tuple[str, ...] = (),
    ):
        if not namespace or "/" in namespace or ".." in namespace:
            raise ValueError("cache namespace must be one safe path component")
        self.root = root.resolve() / namespace
        self.namespace = namespace
        self.audit_log = audit_log.resolve() if audit_log is not None else None
        self.identity_fields = identity_fields
        self._audit_lock = Lock()

    def _audit(self, event: str, **details: Any) -> None:
        if self.audit_log is None:
            return
        record = {
            "schema_version": 1,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "namespace": self.namespace,
            "event": event,
            **details,
        }
        self.audit_log.parent.mkdir(parents=True, exist_ok=True)
        with self._audit_lock:
            with self.audit_log.open("a", encoding="utf-8") as stream:
                stream.write(canonical_json(record) + "\n")

    def _prior_variants(
        self, key_material: Mapping[str, Any]
    ) -> list[dict[str, Any]]:
        if not self.identity_fields or not self.root.is_dir():
            return []
        variants = []
        for path in sorted(self.root.glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                previous = record["key_material"]
            except (OSError, KeyError, json.JSONDecodeError, TypeError):
                continue
            if all(
                previous.get(field) == key_material.get(field)
                for field in self.identity_fields
            ) and previous != dict(key_material):
                variants.append(previous)
        return variants

    def path_for(self, key_material: Mapping[str, Any]) -> Path:
        return self.root / f"{content_key(key_material)}.json"

    def load(self, key_material: Mapping[str, Any]) -> dict[str, Any] | None:
        path = self.path_for(key_material)
        if not path.is_file():
            variants = self._prior_variants(key_material)
            if variants:
                changed = sorted(
                    {
                        field
                        for previous in variants
                        for field in set(previous) | set(key_material)
                        if previous.get(field) != key_material.get(field)
                    }
                )
                self._audit(
                    "invalidation",
                    cache_key=content_key(key_material),
                    identity={
                        field: key_material.get(field)
                        for field in self.identity_fields
                    },
                    changed_fields=changed,
                    prior_variants=len(variants),
                )
            else:
                self._audit(
                    "miss",
                    cache_key=content_key(key_material),
                    identity={
                        field: key_material.get(field)
                        for field in self.identity_fields
                    },
                )
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
        expected_key = content_key(key_material)
        if (
            not isinstance(record, dict)
            or record.get("cache_key") != expected_key
            or record.get("key_material") != dict(key_material)
        ):
            raise ValueError(f"invalid content-addressed cache entry: {path}")
        self._audit("hit", cache_key=expected_key)
        return record

    def store(
        self,
        key_material: Mapping[str, Any],
        value: Mapping[str, Any],
    ) -> Path:
        path = self.path_for(key_material)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "schema_version": 1,
            "cache_key": content_key(key_material),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "key_material": dict(key_material),
            "value": dict(value),
        }
        temporary = path.with_suffix(".tmp")
        temporary.write_text(canonical_json(record) + "\n", encoding="utf-8")
        temporary.replace(path)
        self._audit("store", cache_key=record["cache_key"])
        return path
