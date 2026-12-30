from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any, Mapping

from generation_pipeline.gui_observer_contract import normalize_gui_observer_channel


def _fingerprint(state: Mapping[str, Any]) -> str:
    payload = json.dumps(
        state,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _canonical_state(
    state_vector: Mapping[str, Any], *, intent_id: str
) -> tuple[str, Mapping[str, Any], list[tuple[Any, ...]]]:
    channels = state_vector.get("channels")
    if not isinstance(channels, list) or not channels:
        raise ValueError(f"{intent_id} has no observable state channel")
    normalized = []
    identities = []
    for channel in channels:
        if not isinstance(channel, Mapping):
            raise ValueError(f"{intent_id} has an invalid state channel")
        observer = channel.get("observer")
        state = channel.get("state")
        if not isinstance(observer, str) or not observer:
            raise ValueError(f"{intent_id} has an invalid observer")
        if not isinstance(state, Mapping):
            raise ValueError(f"{intent_id} has an invalid observer state")
        canonical = normalize_gui_observer_channel(
            {
                "checkpoint_id": channel.get("checkpoint_id"),
                "observer": observer,
                "projection": channel.get("projection"),
                "arguments": deepcopy(channel.get("arguments", [])),
            }
        )
        canonical_state = deepcopy(dict(state))
        raw_argument_names = {
            item.get("name")
            for item in channel.get("arguments", [])
            if isinstance(item, Mapping)
        }
        if (
            observer == "document_text"
            and channel.get("projection") == "substring"
            and raw_argument_names.intersection({"start", "end"})
            and isinstance(canonical_state.get("substring"), str)
        ):
            argument_values = {
                item.get("name"): int(item.get("value"))
                for item in canonical["arguments"]
                if item.get("name") in {"start_offset", "end_offset"}
                and item.get("value_type") == "integer"
            }
            text = canonical_state["substring"]
            canonical_state["substring"] = text[
                argument_values.get("start_offset", 0) : argument_values.get(
                    "end_offset", len(text)
                )
            ]
        identity = (
            channel.get("checkpoint_id"),
            canonical["observer"],
            canonical["projection"],
            json.dumps(
                canonical["arguments"],
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ),
        )
        identities.append(identity)
        normalized.append(
            {
                "checkpoint_id": channel.get("checkpoint_id"),
                "observer": canonical["observer"],
                "projection": canonical["projection"],
                "arguments": canonical["arguments"],
                "status": channel.get("status", "observed"),
                "state": canonical_state,
                "error": channel.get("error", ""),
            }
        )
    if len(normalized) == 1 and not normalized[0]["arguments"]:
        return normalized[0]["observer"], normalized[0]["state"], identities
    return (
        "multi_channel",
        {
            "schema_version": state_vector.get("schema_version", 1),
            "channels": normalized,
        },
        identities,
    )


def intent_evidence_to_action_observations(
    *,
    task_id: str,
    intent: Mapping[str, Any],
    evidence: Mapping[str, Any],
) -> dict[str, Any]:
    intent_id = str(intent["intent_id"])
    if evidence.get("intent_id") != intent_id:
        raise ValueError("intent evidence identity mismatch")
    if evidence.get("status") != "evidence_complete":
        raise ValueError(f"{intent_id} has incomplete GUI boundary evidence")
    pre = evidence.get("pre_state")
    post = evidence.get("post_state")
    if not isinstance(pre, Mapping) or not isinstance(post, Mapping):
        raise ValueError(f"{intent_id} has no complete pre/post state")
    pre_observer, pre_state, pre_identities = _canonical_state(
        pre, intent_id=intent_id
    )
    post_observer, post_state, post_identities = _canonical_state(
        post, intent_id=intent_id
    )
    if pre_identities != post_identities:
        raise ValueError(f"{intent_id} changed observation channels across its boundary")
    if pre_observer != post_observer:
        raise ValueError(f"{intent_id} changed observer across its boundary")
    pre_artifact = evidence.get("pre_artifact")
    post_artifact = evidence.get("post_artifact")
    if not isinstance(pre_artifact, str) or not pre_artifact:
        raise ValueError(f"{intent_id} has no pre document artifact")
    if not isinstance(post_artifact, str) or not post_artifact:
        post_artifact = None
    actions = [
        {
            "action_id": action_id,
            "provenance": "live_gui",
            "success": True,
            "observer": pre_observer,
            "seed_artifact": pre_artifact,
            "artifact": post_artifact,
            "seed_fingerprint": _fingerprint(pre_state),
            "pre_state": pre_state,
            "post_state": post_state,
        }
        for action_id in intent["source_action_ids"]
    ]
    return {
        "schema_version": 1,
        "task_id": task_id,
        "actions": actions,
        "provenance": "derived_from_live_gui_intent_boundary",
        "gui_repeats": 0,
    }


def narrow_task_spec_to_intent(
    task_spec: Mapping[str, Any], intent: Mapping[str, Any]
) -> dict[str, Any]:
    action_ids = list(intent["source_action_ids"])
    checkpoint_ids = list(intent["checkpoint_ids"])
    action_by_id = {
        item["action_id"]: item for item in task_spec.get("actions", [])
    }
    checkpoint_by_id = {
        item["checkpoint_id"]: item for item in task_spec.get("checkpoints", [])
    }
    if not set(action_ids).issubset(action_by_id):
        raise ValueError("intent references an unknown source action")
    if not set(checkpoint_ids).issubset(checkpoint_by_id):
        raise ValueError("intent references an unknown source checkpoint")
    return {
        **deepcopy(dict(task_spec)),
        "actions": [deepcopy(action_by_id[item]) for item in action_ids],
        "checkpoints": [
            deepcopy(checkpoint_by_id[item]) for item in checkpoint_ids
        ],
    }
