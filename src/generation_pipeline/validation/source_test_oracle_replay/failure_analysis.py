from __future__ import annotations

import ast
from collections import Counter
import json
from pathlib import Path
import re
from typing import Any, Mapping


_DERIVED_ASSERTION = re.compile(
    r'File "[^"]*/derived_test\.py", line (?P<line>\d+), in [^\n]+\n'
    r"\s+(?P<source>self\.assert[^\n]+)"
)
_EXCEPTION_LINE = re.compile(
    r"^(?P<type>[A-Za-z0-9_.]*(?:Error|Exception)):\s*(?P<message>.*)$",
    re.MULTILINE,
)


def _first_exception(log_text: str) -> dict[str, str] | None:
    match = _EXCEPTION_LINE.search(log_text)
    if match is None:
        return None
    return {"type": match.group("type"), "message": match.group("message")}


def _failing_assertion(log_text: str) -> dict[str, Any] | None:
    match = _DERIVED_ASSERTION.search(log_text)
    if match is None:
        return None
    return {"line": int(match.group("line")), "source": match.group("source").strip()}


def _has_undo_between_bridge_and_assertion(
    derived_source: str, assertion: Mapping[str, Any] | None
) -> bool:
    if not assertion or not derived_source:
        return False
    lines = derived_source.splitlines()
    assertion_line = int(assertion["line"])
    prefix = lines[: max(assertion_line - 1, 0)]
    bridge_indexes = [
        index for index, line in enumerate(prefix) if "stor_execute_fixed_action" in line
    ]
    if not bridge_indexes:
        return False
    after_bridge = prefix[bridge_indexes[-1] + 1 :]
    return any('.uno:Undo' in line for line in after_bridge)


def _assertion_uses_prebridge_gui_handle(
    derived_source: str, assertion: Mapping[str, Any] | None
) -> bool:
    if not assertion or not derived_source:
        return False
    try:
        tree = ast.parse(derived_source)
    except SyntaxError:
        return False
    assertion_line = int(assertion["line"])
    bridge_lines = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "stor_execute_fixed_action"
        and node.lineno < assertion_line
    ]
    if not bridge_lines:
        return False
    bridge_line = max(bridge_lines)
    assertion_nodes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and node.lineno == assertion_line
        and isinstance(node.func, ast.Attribute)
        and node.func.attr.startswith("assert")
    ]
    if not assertion_nodes:
        return False
    used_names = {
        node.id
        for node in ast.walk(assertion_nodes[0])
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        if not (node.lineno < bridge_line):
            continue
        value = node.value
        if not (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr == "getChild"
        ):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if any(
            isinstance(target, ast.Name) and target.id in used_names
            for target in targets
        ):
            return True
    return False


def classify_failure_evidence(
    *,
    record: Mapping[str, Any],
    probe: Mapping[str, Any] | None,
    log_text: str,
    external_result: Mapping[str, Any] | None,
    derived_source: str = "",
) -> dict[str, Any]:
    family = str(record.get("failure_family") or "")
    probe = probe or {}
    assertion = _failing_assertion(log_text)
    assertion_failure = assertion if "AssertionError:" in log_text else None
    first_exception = _first_exception(log_text)
    source_events = (
        probe.get("source_progress", {})
        .get("evidence", {})
        .get("total_events")
    )
    external_passed = bool(external_result and external_result.get("status") == "passed")

    result: dict[str, Any] = {
        "audit_class": "unresolved_failure_signature",
        "audit_domain": "unresolved",
        "confidence": "low",
        "external_cli_completed_passed": external_passed,
        "first_exception": first_exception,
        "failing_assertion": assertion,
        "source_progress_events": source_events,
        "focused_reproduction_recommended": True,
        "interpretation": "Preserved evidence is insufficient for a narrower classification.",
    }

    if family == "source_baseline_failed":
        result["external_cli_completed_passed"] = False
        if "TDOCFixtureError: TDOC fixture not found" in log_text:
            result.update(
                audit_class="source_baseline_missing_fixture",
                audit_domain="source_baseline_input",
                confidence="high",
                focused_reproduction_recommended=False,
                interpretation=(
                    "The unchanged source baseline stopped because its TDOC fixture was "
                    "unavailable; no CLI execution was attempted."
                ),
            )
        elif "DisposedException: Binary URP bridge disposed" in log_text:
            result.update(
                audit_class="source_baseline_uno_connection_disposed_in_setup",
                audit_domain="runtime_transport",
                confidence="high",
                focused_reproduction_recommended=True,
                interpretation=(
                    "The unchanged source baseline failed while establishing its UNO "
                    "connection, before meaningful source-test execution."
                ),
            )
        elif assertion_failure is not None or "AssertionError:" in log_text:
            result.update(
                audit_class="source_baseline_assertion_mismatch",
                audit_domain="source_baseline_behavior",
                confidence="high",
                focused_reproduction_recommended=True,
                interpretation=(
                    "The unchanged source test ran but one of its own assertions failed; "
                    "the fixed CLI was not executed."
                ),
            )
        return result

    if family == "source_prefix_failed_before_cli":
        result["external_cli_completed_passed"] = False
        if (
            "DisposedException: Binary URP bridge disposed" in log_text
            and (source_events == 0 or source_events is None)
        ):
            result.update(
                audit_class="derived_runner_uno_connection_disposed_in_setup",
                audit_domain="runtime_transport",
                confidence="high",
                focused_reproduction_recommended=True,
                interpretation=(
                    "The derived runner failed in UITest setUp with a disposed UNO bridge; "
                    "the source method body and external CLI were never reached."
                ),
            )
        return result

    if family == "bridge_failed_before_external_completion":
        result["external_cli_completed_passed"] = False
        if "CloseVetoException: Controller disagree" in log_text:
            result.update(
                audit_class="artifact_reopen_close_veto_before_external_completion",
                audit_domain="stor_lifecycle_bridge",
                confidence="high",
                focused_reproduction_recommended=False,
                interpretation=(
                    "The artifact-reopen bridge could not close the current document "
                    "because its controller vetoed closure; external completion was not reached."
                ),
            )
        return result

    if family != "external_cli_passed_source_oracle_failed":
        return result

    if not external_passed:
        result["interpretation"] = (
            "The coarse family says external CLI passed, but the preserved result does not "
            "confirm status=passed."
        )
        return result

    if assertion_failure is not None:
        if _has_undo_between_bridge_and_assertion(derived_source, assertion_failure):
            result.update(
                audit_class="post_reopen_undo_oracle_not_portable",
                audit_domain="stor_eligibility_lifecycle",
                confidence="high",
                focused_reproduction_recommended=False,
                interpretation=(
                    "The external CLI and immediate persisted-state checks completed, but a "
                    "later source assertion depended on an undo stack that artifact reopen "
                    "does not preserve."
                ),
            )
        elif (
            "CurrentController.getCurrentPage()" in assertion_failure["source"]
            or _assertion_uses_prebridge_gui_handle(derived_source, assertion_failure)
        ):
            result.update(
                audit_class="post_cli_gui_session_oracle_not_portable",
                audit_domain="stor_eligibility_lifecycle",
                confidence="high",
                focused_reproduction_recommended=False,
                interpretation=(
                    "Persistent content checks passed, but the retained assertion depended "
                    "on GUI controller/page session state rather than the target content."
                ),
            )
        else:
            result.update(
                audit_class="post_cli_persisted_source_oracle_mismatch",
                audit_domain="candidate_semantic_mismatch",
                confidence="medium",
                focused_reproduction_recommended=True,
                interpretation=(
                    "The external CLI reported success, but the first direct assertion over "
                    "the rebound document disagreed. Artifact-preserving focused reproduction "
                    "is required to separate command semantics from bridge/save context."
                ),
            )
        return result

    if "DisposedException: Binary URP bridge" in log_text:
        result.update(
            audit_class="post_reopen_stale_gui_proxy",
            audit_domain="stor_eligibility_lifecycle",
            confidence="high",
            focused_reproduction_recommended=False,
            interpretation=(
                "After artifact reopen, retained source suffix code used a GUI proxy from the "
                "disposed pre-reopen session."
            ),
        )
    elif "Could not find child with id:" in log_text:
        result.update(
            audit_class="post_reopen_open_dialog_context_invalidated",
            audit_domain="stor_eligibility_lifecycle",
            confidence="high",
            focused_reproduction_recommended=False,
            interpretation=(
                "The artifact-reopen bridge ran inside a retained GUI dialog context; context "
                "cleanup then targeted controls that no longer existed."
            ),
        )
    elif "semantic GUI post-state not observed:" in log_text:
        result.update(
            audit_class="post_reopen_gui_suffix_session_state_lost",
            audit_domain="stor_eligibility_lifecycle",
            confidence="high",
            focused_reproduction_recommended=False,
            interpretation=(
                "A retained GUI suffix action required selection/session state that was not "
                "portable across artifact reopen."
            ),
        )
    return result


def classify_reproduction_outcome(
    *,
    original_audit_class: str,
    original_exception: Mapping[str, str] | None,
    attempts: list[Mapping[str, Any]],
) -> dict[str, Any]:
    if not attempts:
        return {
            "reproduction_class": "reproduction_missing",
            "original_signature_reproduced": False,
        }
    passed = [item.get("passed") is True for item in attempts]
    if all(passed):
        return {
            "reproduction_class": "original_failure_not_reproduced_phase_passed_twice",
            "original_signature_reproduced": False,
        }
    if any(passed):
        return {
            "reproduction_class": "mixed_reproduction",
            "original_signature_reproduced": False,
        }
    logs = [str(item.get("log_text") or "") for item in attempts]
    signature = ""
    if original_exception:
        signature = f"{original_exception.get('type', '')}: {original_exception.get('message', '')}"
    signature_reproduced = bool(signature.strip(": ")) and all(
        signature in log for log in logs
    )
    if signature_reproduced:
        return {
            "reproduction_class": "original_failure_reproduced_twice",
            "original_signature_reproduced": True,
        }
    external_passed = all(
        item.get("external_result", {}).get("status") == "passed" for item in attempts
    )
    named_handle_signature = all(
        "TypeError: 'NoneType' object is not subscriptable" in log
        and "return document.getSheets()[index]" in log
        for log in logs
    )
    if (
        original_audit_class == "derived_runner_uno_connection_disposed_in_setup"
        and external_passed
        and named_handle_signature
    ):
        return {
            "reproduction_class": (
                "original_uno_failure_not_reproduced_named_handle_rebind_failed_twice"
            ),
            "original_signature_reproduced": False,
        }
    return {
        "reproduction_class": "original_failure_not_reproduced_new_failure_twice",
        "original_signature_reproduced": False,
    }


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else None


def _execution_root(root: Path, record: Mapping[str, Any]) -> Path:
    if record.get("named_handle_rescue_applied"):
        return root / "rescue_round2_named_handle"
    if record.get("rescue_applied"):
        return root / "rescue_round1_document_resolution"
    return root / "scale_runs_v3_unique_ids" / str(record["wave_id"])


def audit_scale_failures(
    *, root: Path, taxonomy_path: Path, static_screen_path: Path
) -> dict[str, Any]:
    taxonomy = _read_json(taxonomy_path)
    screen = _read_json(static_screen_path)
    if taxonomy is None or screen is None:
        raise FileNotFoundError("STOR taxonomy or static screen is unavailable")
    source_metadata = {
        (item["source_id"], item["intent_id"]): item for item in screen["records"]
    }
    audited = []
    for record in taxonomy["records"]:
        if record.get("status") != "stor_failed":
            continue
        key = f"{record['source_id']}__{record['intent_id']}"
        execution_root = _execution_root(root, record)
        phase = "baseline" if record["failure_family"] == "source_baseline_failed" else "cli"
        evidence_dir = execution_root / "evidence" / key / phase
        probe = _read_json(evidence_dir / "probe_result.json")
        log_path = evidence_dir / "gui_test.log"
        log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
        external_path = evidence_dir / "stor" / "external_cli_result.json"
        external_result = _read_json(external_path)
        member_path = (
            execution_root / "members" / record["source_id"] / record["intent_id"] / "derived_test.py"
        )
        derived_source = (
            member_path.read_text(encoding="utf-8", errors="replace")
            if member_path.is_file()
            else ""
        )
        classification = classify_failure_evidence(
            record=record,
            probe=probe,
            log_text=log_text,
            external_result=external_result,
            derived_source=derived_source,
        )
        metadata = source_metadata.get((record["source_id"], record["intent_id"]), {})
        audited.append(
            {
                "module": record["module"],
                "source_id": record["source_id"],
                "intent_id": record["intent_id"],
                "capability": record.get("capability"),
                "lifecycle": record.get("lifecycle"),
                "original_failure_family": record["failure_family"],
                "source_path": metadata.get("source_path"),
                "source_symbol": metadata.get("source_symbol"),
                "baseline_passed": bool(record.get("baseline", {}).get("passed")),
                "evidence": {
                    "execution_root": str(execution_root.relative_to(root)),
                    "log": str(log_path.relative_to(root)) if log_path.is_file() else None,
                    "probe": (
                        str((evidence_dir / "probe_result.json").relative_to(root))
                        if probe is not None
                        else None
                    ),
                    "external_cli_result": (
                        str(external_path.relative_to(root))
                        if external_result is not None
                        else None
                    ),
                    "derived_source": (
                        str(member_path.relative_to(root)) if member_path.is_file() else None
                    ),
                },
                **classification,
            }
        )
    audited.sort(key=lambda item: (item["module"], item["source_id"], item["intent_id"]))
    class_counts = Counter(item["audit_class"] for item in audited)
    domain_counts = Counter(item["audit_domain"] for item in audited)
    family_counts = Counter(item["original_failure_family"] for item in audited)
    reproduction = [
        {
            "module": item["module"],
            "source_id": item["source_id"],
            "intent_id": item["intent_id"],
            "audit_class": item["audit_class"],
        }
        for item in audited
        if item["focused_reproduction_recommended"]
    ]
    return {
        "schema_version": 1,
        "audit_kind": "offline_preserved_evidence_only",
        "authority": {
            "scale_results_unchanged": True,
            "original_stor_pass": 79,
            "original_stor_failed": 45,
            "post_hoc_reclassification_only": True,
        },
        "counts": {
            "records": len(audited),
            "by_original_failure_family": dict(sorted(family_counts.items())),
            "by_audit_class": dict(sorted(class_counts.items())),
            "by_audit_domain": dict(sorted(domain_counts.items())),
            "external_cli_completed_passed": sum(
                item["external_cli_completed_passed"] for item in audited
            ),
            "failed_before_external_cli_completion": sum(
                not item["external_cli_completed_passed"] for item in audited
            ),
            "unresolved_failure_signatures": class_counts[
                "unresolved_failure_signature"
            ],
            "focused_reproduction_recommended": len(reproduction),
        },
        "evidence_integrity": {
            "missing_logs": sum(item["evidence"]["log"] is None for item in audited),
            "missing_probes": sum(
                item["evidence"]["probe"] is None for item in audited
            ),
            "externally_passed_records_missing_external_result": sum(
                item["original_failure_family"]
                == "external_cli_passed_source_oracle_failed"
                and item["evidence"]["external_cli_result"] is None
                for item in audited
            ),
        },
        "focused_reproduction_candidates": reproduction,
        "records": audited,
    }


__all__ = [
    "audit_scale_failures",
    "classify_failure_evidence",
    "classify_reproduction_outcome",
]
