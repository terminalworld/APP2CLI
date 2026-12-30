from __future__ import annotations

import re
from typing import Any, Iterable


_VERB_ALIASES = {
    "add": "create",
    "create": "create",
    "instantiate": "create",
    "make": "create",
    "new": "create",
    "attach": "attach",
    "detach": "detach",
    "extend": "extend",
    "delete": "delete",
    "erase": "delete",
    "remove": "delete",
    "change": "set",
    "edit": "set",
    "modify": "set",
    "set": "set",
    "update": "set",
    "enable": "toggle",
    "disable": "toggle",
    "hide": "toggle",
    "show": "toggle",
    "toggle": "toggle",
    "copy": "copy",
    "duplicate": "copy",
    "import": "import",
    "move": "move",
    "paste": "paste",
    "rename": "rename",
    "reparent": "reparent",
    "reset": "reset",
    "save": "save",
}

_SIGNAL_NOISE = {
    "activated",
    "changed",
    "clicked",
    "confirmed",
    "edited",
    "pressed",
    "selected",
    "toggled",
}


def _words(value: str | None) -> list[str]:
    if not value:
        return []
    expanded = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    return re.findall(r"[a-z]+", expanded.lower().replace("_", " "))


def _verbs(words: Iterable[str]) -> set[str]:
    return {_VERB_ALIASES[word] for word in words if word in _VERB_ALIASES}


def trigger_verbs(trigger: dict[str, Any]) -> set[str]:
    kind = trigger.get("kind")
    parts = [trigger.get("action_id"), trigger.get("menu_id")]
    public_label = trigger.get("public_label")
    if kind == "signal" and public_label:
        object_part = str(public_label).split(".", 1)[0]
        words = [word for word in _words(object_part) if word not in _SIGNAL_NOISE]
        for part in parts:
            words.extend(_words(str(part)) if part else [])
        return _verbs(words)
    parts.append(public_label)
    return _verbs(word for part in parts if part for word in _words(str(part)))


def commit_verbs(commits: Iterable[dict[str, Any]]) -> set[str]:
    words = []
    for commit in commits:
        words.extend(_words(commit.get("semantic_label")))
        words.extend(_words(str(commit.get("function") or "").rsplit("::", 1)[-1]))
        words.extend(_words(commit.get("kind")))
    return _verbs(words)


def evaluate_trigger_commit_compatibility(
    trigger: dict[str, Any], commits: Iterable[dict[str, Any]]
) -> dict[str, Any]:
    commit_list = list(commits)
    source_verbs = trigger_verbs(trigger)
    boundary_verbs = commit_verbs(commit_list)
    overlap = source_verbs & boundary_verbs
    if source_verbs and boundary_verbs:
        status = "compatible" if overlap else "mismatch"
        reason = "shared_normalized_mutation_verb" if overlap else "disjoint_normalized_mutation_verbs"
    else:
        status = "unknown"
        reason = "one_side_has_no_strong_semantic_verb"
    return {
        "status": status,
        "reason": reason,
        "trigger_verbs": sorted(source_verbs),
        "commit_verbs": sorted(boundary_verbs),
        "shared_verbs": sorted(overlap),
        "source_only": True,
    }
