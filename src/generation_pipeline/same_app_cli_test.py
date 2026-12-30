from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Mapping

from generation_pipeline.app_connectors import ConnectorError, SAME_APP_BACKEND
from generation_pipeline.adaptive_test_execution import checkpoint_vector
from generation_pipeline.gui_observer_contract import (
    normalize_gui_observer_channel,
    normalize_gui_observer_value,
)
from generation_pipeline.apps.libreoffice.app_registry import (
    WRITER_APP,
    app_registration,
    capability_catalog_for_app,
)
from generation_pipeline.intent_observation import observe_artifact_channel
from generation_pipeline.same_app_execution import (
    IDENTITY_ZERO_ACTION_MODE,
    OPERATION_RESULT_VERIFICATION,
    route_semantic_intent,
)
from generation_pipeline.task_spec import parse_typed_value
from generation_pipeline.runtime import default_observer_registry


def _task_app_id(task_spec: Mapping[str, Any]) -> str:
    app_id = task_spec.get("app", WRITER_APP)
    if not isinstance(app_id, str):
        raise ConnectorError("Task Spec app identity must be a string")
    app_registration(app_id)
    return app_id


def _add_cli_test_app_identity(
    value: dict[str, Any], *, task_spec: Mapping[str, Any]
) -> dict[str, Any]:
    app_id = _task_app_id(task_spec)
    if app_id != WRITER_APP:
        value["schema_version"] = 2
        value["app"] = app_id
    return value


def _validate_cli_test_app_identity(
    cli_test: Mapping[str, Any], *, task_spec: Mapping[str, Any]
) -> set[str]:
    app_id = _task_app_id(task_spec)
    base = {
        "schema_version",
        "task_id",
        "backend",
        "setup",
        "actions",
        "checkpoints",
    }
    if app_id == WRITER_APP:
        if cli_test.get("schema_version") != 1 or "app" in cli_test:
            raise ConnectorError("legacy Writer CLI Test identity changed")
        return base
    if cli_test.get("schema_version") != 2 or cli_test.get("app") != app_id:
        raise ConnectorError("same-app CLI Test app identity changed")
    return base | {"app"}


def request_cli_argv(request: Mapping[str, Any]) -> list[str]:
    command = request.get("command")
    arguments = request.get("arguments")
    if not isinstance(command, str) or not command:
        raise ConnectorError("connector request has no command")
    if not isinstance(arguments, Mapping):
        raise ConnectorError("connector request arguments must be an object")
    argv = [command]
    for name, value in arguments.items():
        rendered = (
            json.dumps(value, ensure_ascii=False, sort_keys=True)
            if isinstance(value, (Mapping, list))
            else str(value)
        )
        argv.extend(["--" + str(name).replace("_", "-"), rendered])
    return argv


def build_same_app_cli_test_spec(
    *,
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
    request: Mapping[str, Any],
    seed: Mapping[str, Any],
    generated_cli_test: Mapping[str, Any],
) -> dict[str, Any]:
    validate_generated_cli_test_input(
        generated_cli_test,
        task_spec=task_spec,
        intent=intent,
        request=request,
    )

    obligations_by_checkpoint = {
        item["checkpoint_id"]: item["obligation_id"]
        for item in intent["source_obligations"]
    }
    checkpoints = []
    by_id = {item["checkpoint_id"]: item for item in task_spec["checkpoints"]}
    for checkpoint_id in intent["checkpoint_ids"]:
        checkpoint = deepcopy(by_id[checkpoint_id])
        checkpoints.append(
            {
                "checkpoint_id": checkpoint_id,
                "semantic_obligation_id": obligations_by_checkpoint[checkpoint_id],
                "oracle": checkpoint["oracle"],
                "source_assertion": checkpoint["source_assertion"],
            }
        )
    result = _add_cli_test_app_identity({
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "backend": SAME_APP_BACKEND,
        "setup": {"seed": dict(seed)},
        "actions": (
            []
            if request.get("execution_mode") == IDENTITY_ZERO_ACTION_MODE
            else [
                {
                    "action_id": intent["intent_id"],
                    "runner": "same_app_connector",
                    "request": dict(request),
                }
            ]
        ),
        "checkpoints": checkpoints,
    }, task_spec=task_spec)
    validate_same_app_cli_test_spec(
        result,
        task_spec=task_spec,
        intent=intent,
        expected_request=request,
    )
    return result


def build_same_app_identity_cli_test_spec(
    *,
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
    seed: Mapping[str, Any],
) -> dict[str, Any]:
    obligations_by_checkpoint = {
        item["checkpoint_id"]: item["obligation_id"]
        for item in intent["source_obligations"]
    }
    checkpoints_by_id = {
        item["checkpoint_id"]: item for item in task_spec["checkpoints"]
    }
    result = _add_cli_test_app_identity({
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "backend": SAME_APP_BACKEND,
        "setup": {"seed": dict(seed)},
        "actions": [],
        "checkpoints": [
            {
                "checkpoint_id": checkpoint_id,
                "semantic_obligation_id": obligations_by_checkpoint[
                    checkpoint_id
                ],
                "oracle": deepcopy(checkpoints_by_id[checkpoint_id]["oracle"]),
                "source_assertion": checkpoints_by_id[checkpoint_id][
                    "source_assertion"
                ],
            }
            for checkpoint_id in intent["checkpoint_ids"]
        ],
    }, task_spec=task_spec)
    validate_same_app_identity_cli_test_spec(
        result, task_spec=task_spec, intent=intent
    )
    return result


def validate_same_app_identity_cli_test_spec(
    cli_test: Mapping[str, Any],
    *,
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
) -> None:
    required = _validate_cli_test_app_identity(
        cli_test, task_spec=task_spec
    )
    if set(cli_test) != required:
        raise ConnectorError("same-app identity CLI Test keys mismatch")
    if (
        cli_test.get("task_id") != task_spec["task_id"]
        or cli_test.get("backend") != SAME_APP_BACKEND
    ):
        raise ConnectorError("same-app identity CLI Test identity changed")
    if cli_test.get("actions") != []:
        raise ConnectorError("same-app identity CLI Test must contain zero actions")
    setup = cli_test.get("setup")
    if not isinstance(setup, Mapping) or set(setup) != {"seed"}:
        raise ConnectorError("same-app identity CLI Test setup must contain seed")
    expected_by_id = {
        item["checkpoint_id"]: item for item in task_spec["checkpoints"]
    }
    obligation_by_checkpoint = {
        item["checkpoint_id"]: item["obligation_id"]
        for item in intent["source_obligations"]
    }
    checkpoints = cli_test.get("checkpoints")
    if not isinstance(checkpoints, list):
        raise ConnectorError("same-app identity CLI Test checkpoints must be a list")
    if [item.get("checkpoint_id") for item in checkpoints] != list(
        intent["checkpoint_ids"]
    ):
        raise ConnectorError(
            "same-app identity CLI Test changed checkpoint coverage"
        )
    for checkpoint in checkpoints:
        if set(checkpoint) != {
            "checkpoint_id",
            "semantic_obligation_id",
            "oracle",
            "source_assertion",
        }:
            raise ConnectorError(
                "same-app identity CLI Test checkpoint keys mismatch"
            )
        checkpoint_id = checkpoint["checkpoint_id"]
        source = expected_by_id[checkpoint_id]
        if (
            checkpoint["semantic_obligation_id"]
            != obligation_by_checkpoint[checkpoint_id]
            or checkpoint["oracle"] != source["oracle"]
            or checkpoint["source_assertion"] != source["source_assertion"]
        ):
            raise ConnectorError(
                f"same-app identity CLI Test changed source oracle: {checkpoint_id}"
            )


def validate_generated_cli_test_input(
    generated_cli_test: Mapping[str, Any],
    *,
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
    request: Mapping[str, Any],
) -> None:
    if generated_cli_test.get("task_id") != task_spec["task_id"]:
        raise ConnectorError("generated CLI Test changed task_id")
    actions = generated_cli_test.get("actions")
    if not isinstance(actions, list) or len(actions) != 1:
        raise ConnectorError("generated CLI Test requires one action")
    action = actions[0]
    if action.get("action_id") != intent["intent_id"]:
        raise ConnectorError("generated CLI Test changed Semantic Intent")
    expected_argv = request_cli_argv(request)
    if action.get("argv") != expected_argv:
        raise ConnectorError("generated CLI Test changed approved command arguments")
    checkpoints = generated_cli_test.get("checkpoints")
    if not isinstance(checkpoints, list):
        raise ConnectorError("generated CLI Test checkpoints must be a list")
    if [item.get("checkpoint_id") for item in checkpoints] != list(
        intent["checkpoint_ids"]
    ):
        raise ConnectorError("generated CLI Test changed checkpoint coverage")
    if any(item.get("expected") is not True for item in checkpoints):
        raise ConnectorError("generated CLI Test weakened an expected checkpoint")


def validate_same_app_cli_test_spec(
    cli_test: Mapping[str, Any],
    *,
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
    expected_request: Mapping[str, Any] | None = None,
) -> None:
    required = _validate_cli_test_app_identity(
        cli_test, task_spec=task_spec
    )
    if set(cli_test) != required:
        raise ConnectorError("same-app CLI Test keys mismatch")
    if cli_test.get("task_id") != task_spec["task_id"]:
        raise ConnectorError("same-app CLI Test changed task_id")
    if cli_test.get("backend") != SAME_APP_BACKEND:
        raise ConnectorError("same-app CLI Test changed backend")
    setup = cli_test.get("setup")
    if not isinstance(setup, Mapping) or set(setup) != {"seed"}:
        raise ConnectorError("same-app CLI Test setup must contain only seed")
    if expected_request is None:
        expected_request = route_semantic_intent(
            intent, app_id=_task_app_id(task_spec)
        )
    actions = cli_test.get("actions")
    identity_zero_action = (
        expected_request.get("execution_mode") == IDENTITY_ZERO_ACTION_MODE
    )
    if identity_zero_action:
        if actions != []:
            raise ConnectorError("identity same-app CLI Test must contain no action")
    else:
        if not isinstance(actions, list) or len(actions) != 1:
            raise ConnectorError("same-app CLI Test requires exactly one action")
        action = actions[0]
        if not isinstance(action, Mapping) or set(action) != {
            "action_id",
            "runner",
            "request",
        }:
            raise ConnectorError("same-app CLI Test action keys mismatch")
        if (
            action.get("action_id") != intent["intent_id"]
            or action.get("runner") != "same_app_connector"
        ):
            raise ConnectorError("same-app CLI Test changed approved action")
        if action.get("request") != expected_request:
            raise ConnectorError(
                "same-app CLI Test changed approved connector request"
            )

    expected_by_id = {
        item["checkpoint_id"]: item for item in task_spec["checkpoints"]
    }
    obligation_by_checkpoint = {
        item["checkpoint_id"]: item["obligation_id"]
        for item in intent["source_obligations"]
    }
    checkpoints = cli_test.get("checkpoints")
    if not isinstance(checkpoints, list):
        raise ConnectorError("same-app CLI Test checkpoints must be a list")
    actual_ids = [item.get("checkpoint_id") for item in checkpoints]
    if actual_ids != list(intent["checkpoint_ids"]):
        raise ConnectorError("same-app CLI Test changed checkpoint coverage")
    for checkpoint in checkpoints:
        if set(checkpoint) != {
            "checkpoint_id",
            "semantic_obligation_id",
            "oracle",
            "source_assertion",
        }:
            raise ConnectorError("same-app CLI Test checkpoint keys mismatch")
        checkpoint_id = checkpoint["checkpoint_id"]
        source = expected_by_id[checkpoint_id]
        if (
            checkpoint["semantic_obligation_id"]
            != obligation_by_checkpoint[checkpoint_id]
            or checkpoint["oracle"] != source["oracle"]
            or checkpoint["source_assertion"] != source["source_assertion"]
        ):
            raise ConnectorError(
                f"same-app CLI Test changed source oracle: {checkpoint_id}"
            )


def normalize_connector_state(
    request: Mapping[str, Any], live_state: Mapping[str, Any]
) -> dict[str, Any]:
    capability = request.get("capability")
    catalog = capability_catalog_for_app(str(request.get("app", WRITER_APP)))
    if capability not in catalog:
        raise ConnectorError(f"Unknown connector capability: {capability}")
    if request.get("checkpoint_observer_bundle") is True:
        states = live_state.get("checkpoint_states")
        if not isinstance(states, Mapping):
            raise ConnectorError("connector omitted checkpoint-keyed state")
        return {"__checkpoint_states__": dict(states)}
    projection_map = request.get("semantic_projection_map")
    if projection_map is None:
        projection_map = catalog[capability].get("semantic_projection_map", {})
    if not isinstance(projection_map, Mapping):
        raise ConnectorError("connector semantic projection map is invalid")
    normalized = {}
    for source_projection, connector_projection in projection_map.items():
        if connector_projection not in live_state:
            raise ConnectorError(
                f"connector observation omitted projection: {connector_projection}"
            )
        normalized[source_projection] = live_state[connector_projection]
    return normalized


def normalize_transition_state(
    request: Mapping[str, Any],
    pre_state: Mapping[str, Any],
    post_state: Mapping[str, Any],
) -> dict[str, Any]:
    normalized = deepcopy(dict(post_state))
    routes = request.get("observer_arguments", {}).get("routes", [])
    pre_checkpoints = pre_state.get("__checkpoint_states__")
    post_checkpoints = normalized.get("__checkpoint_states__")
    if not (
        isinstance(routes, list)
        and isinstance(pre_checkpoints, Mapping)
        and isinstance(post_checkpoints, Mapping)
    ):
        return normalized
    for route in routes:
        if not isinstance(route, Mapping):
            continue
        projection = route.get("source_projection")
        checkpoint_id = route.get("checkpoint_id")
        if not (
            isinstance(projection, str)
            and projection.endswith("_delta")
            and isinstance(checkpoint_id, str)
        ):
            continue
        before = pre_checkpoints.get(checkpoint_id, {}).get(projection)
        after = post_checkpoints.get(checkpoint_id, {}).get(projection)
        if (
            isinstance(before, (int, float))
            and not isinstance(before, bool)
            and isinstance(after, (int, float))
            and not isinstance(after, bool)
        ):
            delta = after - before
            if request.get("capability") == "calc.sheet.delete":
                delta += _calc_sheet_delete_count(request)
            post_checkpoints[checkpoint_id][projection] = delta
    return normalized


def _calc_sheet_delete_count(request: Mapping[str, Any]) -> int:
    arguments = request.get("arguments", {})
    if not isinstance(arguments, Mapping):
        return 1
    next_count = arguments.get("next_sheet_count")
    if isinstance(next_count, int) and not isinstance(next_count, bool):
        return int(next_count) + (
            1 if arguments.get("include_current_sheet") is True else 0
        )
    return 1


def normalize_connector_result(
    request: Mapping[str, Any], command_details: Mapping[str, Any]
) -> dict[str, Any]:
    capability = request.get("capability")
    catalog = capability_catalog_for_app(str(request.get("app", WRITER_APP)))
    if capability not in catalog:
        raise ConnectorError(f"Unknown connector capability: {capability}")
    projection_map = catalog[capability].get("result_projection_map")
    if not isinstance(projection_map, Mapping) or not projection_map:
        raise ConnectorError(
            f"connector capability has no operation-result contract: {capability}"
        )
    normalized = {}
    for source_projection, result_projection in projection_map.items():
        if result_projection not in command_details:
            raise ConnectorError(
                f"connector command omitted result projection: {result_projection}"
            )
        normalized[source_projection] = command_details[result_projection]
    return normalized


_INTEGER_SEMANTIC_PROJECTIONS = frozenset({"count", "page_count"})


def _normalize_checkpoint_value(value: Any, *, projection: str) -> Any:
    if projection == "cells" and isinstance(value, list):
        normalized_cells = []
        for item in value:
            if not isinstance(item, Mapping):
                return value
            cell = dict(item)
            column = cell.get("column")
            if (
                not isinstance(column, bool)
                and isinstance(column, int)
                and column > 0
            ):
                letters = ""
                number = column
                while number:
                    number, remainder = divmod(number - 1, 26)
                    letters = chr(65 + remainder) + letters
                cell["column"] = letters
            row = cell.get("row")
            if isinstance(row, str) and re.fullmatch(r"[1-9][0-9]*", row):
                cell["row"] = int(row)
            normalized_cells.append(cell)
        return normalized_cells
    if projection == "each_matching_field.value" and isinstance(value, list):
        if len(value) == 1:
            return value[0]
    if projection in {"hex_value", "background_color_hex"} and isinstance(value, str):
        match = re.fullmatch(r"(?:0[xX])?([0-9A-Fa-f]{6})", value)
        if match:
            return int(match.group(1), 16)
    if projection not in _INTEGER_SEMANTIC_PROJECTIONS or isinstance(value, bool):
        return value
    if isinstance(value, str) and re.fullmatch(r"-?(?:0|[1-9][0-9]*)", value):
        return int(value)
    return value


def _checkpoint_passes(
    actual: Any, comparison: str, expected: Any, *, projection: str
) -> bool:
    if (
        projection == "cells"
        and isinstance(actual, list)
        and all(isinstance(row_values, list) for row_values in actual)
        and isinstance(expected, list)
        and expected
        and all(
            isinstance(item, Mapping)
            and set(item) >= {"column", "row", "value"}
            for item in expected
        )
    ):
        projected = []
        for item in expected:
            raw_column = item["column"]
            column = str(raw_column).upper()
            row = int(item["row"])
            if isinstance(raw_column, int) and not isinstance(raw_column, bool):
                column_index = raw_column - 1
                label_value = raw_column
            else:
                column_index = 0
                for character in column:
                    if character < "A" or character > "Z":
                        return False
                    column_index = (
                        column_index * 26
                        + ord(character)
                        - ord("A")
                        + 1
                    )
                column_index -= 1
                label_value = column
            row_index = row - 1
            if (
                row_index < 0
                or row_index >= len(actual)
                or not isinstance(actual[row_index], list)
                or column_index < 0
                or column_index >= len(actual[row_index])
                or not isinstance(actual[row_index][column_index], Mapping)
            ):
                return False
            projected.append(
                {
                    "column": label_value,
                    "row": row,
                    "value": actual[row_index][column_index].get("value"),
                }
            )
        actual = projected
    if comparison in {"equals", "not_equals", "greater_than", "less_than"}:
        actual = _normalize_checkpoint_value(actual, projection=projection)
        expected = _normalize_checkpoint_value(expected, projection=projection)
    if comparison == "equals":
        return actual == expected
    if comparison == "not_equals":
        return actual != expected
    if comparison in {"greater_than", "less_than"}:
        if (
            isinstance(actual, bool)
            or not isinstance(actual, (int, float))
            or isinstance(expected, bool)
            or not isinstance(expected, (int, float))
        ):
            raise ConnectorError(
                f"same-app {comparison} requires numeric values"
            )
        return actual > expected if comparison == "greater_than" else actual < expected
    if comparison == "exists":
        present = actual if isinstance(actual, bool) else actual is not None
        return present is bool(expected)
    if comparison == "not_exists":
        present = actual if isinstance(actual, bool) else actual is not None
        return present is not bool(expected)
    if comparison == "contains":
        return expected in actual
    if comparison == "not_contains":
        return expected not in actual
    if comparison == "matches":
        if not isinstance(actual, str) or not isinstance(expected, str):
            raise ConnectorError("same-app matches requires string values")
        return re.search(expected, actual) is not None
    raise ConnectorError(f"unsupported same-app comparison: {comparison}")


def evaluate_live_checkpoints(
    cli_test: Mapping[str, Any], semantic_state: Mapping[str, Any]
) -> list[dict[str, Any]]:
    records = []
    for checkpoint in cli_test["checkpoints"]:
        oracle = checkpoint["oracle"]
        projection = oracle["projection"]
        checkpoint_states = semantic_state.get("__checkpoint_states__")
        actual = (
            checkpoint_states.get(checkpoint["checkpoint_id"], {}).get(projection)
            if isinstance(checkpoint_states, Mapping)
            else semantic_state.get(projection)
        )
        expected = parse_typed_value(oracle["expected"])
        records.append(
            {
                "checkpoint_id": checkpoint["checkpoint_id"],
                "semantic_obligation_id": checkpoint["semantic_obligation_id"],
                "projection": projection,
                "expected": expected,
                "actual": actual,
                "comparison": oracle["comparison"],
                "passed": _checkpoint_passes(
                    actual,
                    oracle["comparison"],
                    expected,
                    projection=projection,
                ),
            }
        )
    return records


def observe_persisted_checkpoint_state(
    cli_test: Mapping[str, Any], artifact: Path
) -> dict[str, Any]:
    state: dict[str, Any] = {}
    for checkpoint in cli_test["checkpoints"]:
        oracle = checkpoint["oracle"]
        source_projection = oracle["projection"]
        channel = normalize_gui_observer_channel(
            {
                "checkpoint_id": checkpoint["checkpoint_id"],
                "observer": oracle["observer"],
                "projection": source_projection,
                "arguments": oracle.get("arguments", []),
            }
        )
        projection = channel["projection"]
        observed = observe_artifact_channel(
            artifact,
            channel,
        )
        if projection not in observed:
            raise ConnectorError(
                "persisted observation omitted projection: " + projection
            )
        state[source_projection] = observed[projection]
    return state


def _connector_payload(probe_result: Mapping[str, Any]) -> dict[str, Any]:
    try:
        payload = probe_result["same_app_connector"]["record"]["result"]
    except (KeyError, TypeError) as error:
        raise ConnectorError("launcher did not return connector evidence") from error
    if not isinstance(payload, dict):
        raise ConnectorError("connector evidence has invalid shape")
    return payload


def connector_reported_no_effect(execution: Mapping[str, Any]) -> bool:
    connector = execution.get("connector_result")
    command_result = (
        connector.get("command_result")
        if isinstance(connector, Mapping)
        else None
    )
    details = (
        command_result.get("details")
        if isinstance(command_result, Mapping)
        else None
    )
    return isinstance(details, Mapping) and details.get("applied") is False


def _prepare_application_run_directory(
    launcher: Path, application_run_id: str
) -> Path:
    app_run_dir = launcher.parent / "runs" / application_run_id
    if app_run_dir.exists():
        shutil.rmtree(app_run_dir)
    return app_run_dir


def _resolve_same_app_request(
    *,
    cli_test: Mapping[str, Any],
    intent: Mapping[str, Any],
    approved_request: Mapping[str, Any] | None,
    app_id: str = WRITER_APP,
) -> Mapping[str, Any]:
    actions = cli_test["actions"]
    if actions:
        return actions[0]["request"]
    if approved_request is not None:
        return approved_request
    return route_semantic_intent(intent, app_id=app_id)


def execute_same_app_cli_test(
    *,
    cli_test: Mapping[str, Any],
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
    approved_request: Mapping[str, Any] | None = None,
    launcher: Path,
    python_executable: Path,
    lo_app: Path,
    profile_template: Path,
    application_run_id: str,
    output_directory: Path,
    timeout_seconds: int,
    validate_contract: bool = True,
) -> dict[str, Any]:
    app_id = _task_app_id(task_spec)
    request = _resolve_same_app_request(
        cli_test=cli_test,
        intent=intent,
        approved_request=approved_request,
        app_id=app_id,
    )
    capability = request["capability"]
    catalog_entry = capability_catalog_for_app(app_id)[capability]
    if validate_contract:
        validate_same_app_cli_test_spec(
            cli_test,
            task_spec=task_spec,
            intent=intent,
            expected_request=(
                request
                if approved_request is not None
                or catalog_entry.get("externally_validated_request") is True
                else None
            ),
        )
    output_directory.mkdir(parents=True, exist_ok=False)
    artifact_observer = catalog_entry.get("artifact_observer")
    artifact = output_directory / (
        "application_after" + app_registration(app_id).artifact_suffix
    )
    request_payload = {
        "request": request,
        "seed": cli_test["setup"]["seed"],
    }
    if artifact_observer is not None:
        request_payload["export_path"] = str(artifact.resolve())
    request_path = output_directory / "connector_request.json"
    request_path.write_text(
        json.dumps(request_payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    command = [
        str(python_executable),
        str(launcher),
        "--run-id",
        application_run_id,
        "--mode",
        "uno",
        "--parent-mode",
        "direct",
        "--lo-app",
        str(lo_app),
        "--profile-template",
        str(profile_template),
        "--connector-request",
        str(request_path),
        "--startup-wait-seconds",
        "8",
        "--probe-timeout-seconds",
        str(timeout_seconds),
    ]
    app_run_dir = _prepare_application_run_directory(
        launcher, application_run_id
    )
    completed = subprocess.run(
        command,
        cwd=launcher.parents[2],
        text=True,
        capture_output=True,
        timeout=timeout_seconds + 30,
        check=False,
    )
    probe_path = app_run_dir / "probe_result.json"
    probe = json.loads(probe_path.read_text()) if probe_path.is_file() else None
    invocation = {
        "argv": command,
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "probe_result": probe,
        "application_run_dir": str(app_run_dir),
    }
    if not isinstance(probe, dict):
        return {
            "schema_version": 1,
            "task_id": cli_test["task_id"],
            "passed": False,
            "failure_reason": "live application produced no probe result",
            "invocation": invocation,
            "checkpoints": [],
        }
    try:
        connector = _connector_payload(probe)
    except ConnectorError:
        return {
            "schema_version": 1,
            "task_id": cli_test["task_id"],
            "passed": False,
            "failure_reason": "live application did not return connector evidence",
            "invocation": invocation,
            "checkpoints": [],
        }
    if connector.get("passed") is not True:
        return {
            "schema_version": 1,
            "task_id": cli_test["task_id"],
            "passed": False,
            "failure_reason": "connector command or observation failed",
            "invocation": invocation,
            "connector_result": connector,
            "checkpoints": [],
        }
    if (
        request.get("verification_mode")
        == OPERATION_RESULT_VERIFICATION
    ):
        if (
            connector.get("pre_observation") is not None
            or connector.get("post_observation") is not None
        ):
            raise ConnectorError(
                "operation-result execution unexpectedly used a state observer"
            )
        live_state = connector["command_result"]["details"]
        semantic_state = normalize_connector_result(request, live_state)
    else:
        live_state = connector["post_observation"]["details"]
        pre_state = normalize_connector_state(
            request, connector["pre_observation"]["details"]
        )
        transition_baseline = pre_state
        history_seed_observation = connector.get("history_seed_observation")
        if request.get("history_replay"):
            if not isinstance(history_seed_observation, Mapping) or (
                history_seed_observation.get("passed") is not True
            ):
                raise ConnectorError(
                    "history replay omitted its source-artifact baseline observation"
                )
            transition_baseline = normalize_connector_state(
                request, history_seed_observation["details"]
            )
        semantic_state = normalize_transition_state(
            request,
            transition_baseline,
            normalize_connector_state(request, live_state),
        )
    checkpoints = evaluate_live_checkpoints(cli_test, semantic_state)
    if artifact_observer == "odt_paragraph_alignment":
        persisted_state = (
            default_observer_registry()
            .require(artifact_observer)
            .observe(artifact, Path("unused"), python_executable)
        )
        live_paragraph = {
            "index": int(live_state["paragraph_index"]),
            "text": live_state["text"],
            "alignment": live_state["alignment"],
        }
        persisted_matches_live: bool | None = persisted_state == {
            "count": 1,
            "paragraphs": [live_paragraph],
        }
        persisted_checkpoints = None
    elif artifact_observer == "source_checkpoint_channels":
        persisted_state = observe_persisted_checkpoint_state(
            cli_test, artifact
        )
        persisted_checkpoints = evaluate_live_checkpoints(
            cli_test, persisted_state
        )
        persisted_matches_live = persisted_state == semantic_state
    elif artifact_observer == "connector_reopen":
        persisted_observation = connector.get("persisted_observation")
        if not isinstance(persisted_observation, Mapping) or (
            persisted_observation.get("passed") is not True
        ):
            raise ConnectorError(
                "connector did not return a successful reopened observation"
            )
        persisted_state = normalize_transition_state(
            request,
            transition_baseline,
            normalize_connector_state(request, persisted_observation["details"]),
        )
        persisted_checkpoints = evaluate_live_checkpoints(
            cli_test, persisted_state
        )
        persisted_matches_live = persisted_state == semantic_state
    elif artifact_observer is None:
        persisted_state = None
        persisted_matches_live = None
        persisted_checkpoints = None
    else:
        raise ConnectorError(
            f"unsupported same-app artifact observer: {artifact_observer}"
        )
    return {
        "schema_version": 1,
        "task_id": cli_test["task_id"],
        "provenance": "live_same_app_cli_test",
        "backend": SAME_APP_BACKEND,
        "passed": (
            connector.get("passed") is True
            and all(item["passed"] for item in checkpoints)
            and (
                persisted_checkpoints is None
                or all(item["passed"] for item in persisted_checkpoints)
            )
            and persisted_matches_live is not False
        ),
        "failure_reason": "",
        "invocation": invocation,
        "connector_result": connector,
        "live_state": live_state,
        "semantic_state": semantic_state,
        "artifact": str(artifact) if artifact_observer is not None else None,
        "persisted_state": persisted_state,
        "persisted_matches_live": persisted_matches_live,
        "persisted_checkpoints": persisted_checkpoints,
        "checkpoints": checkpoints,
        "metrics": {
            "checkpoints": len(checkpoints),
            "passed": sum(item["passed"] for item in checkpoints),
            "failed": sum(not item["passed"] for item in checkpoints),
        },
    }


def compare_gui_intent_and_cli_test(
    *,
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
    cli_test: Mapping[str, Any],
    gui_intent_observations: Mapping[str, Any],
    cli_execution: Mapping[str, Any],
) -> dict[str, Any]:
    gui_intent = next(
        (
            item
            for item in gui_intent_observations.get("intents", [])
            if item.get("intent_id") == intent["intent_id"]
        ),
        None,
    )
    if not isinstance(gui_intent, Mapping):
        raise ConnectorError("GUI intent evidence is missing")
    gui_channels = {
        item["checkpoint_id"]: item
        for item in (gui_intent.get("post_state") or {}).get("channels", [])
    }
    gui_pre_channels = {
        item["checkpoint_id"]: item
        for item in (gui_intent.get("pre_state") or {}).get("channels", [])
    }
    checkpoints_by_id = {
        item["checkpoint_id"]: item for item in task_spec["checkpoints"]
    }
    cli_state = cli_execution.get("semantic_state", {})
    gui_vector = []
    cli_vector = []
    for checkpoint_id in intent["checkpoint_ids"]:
        checkpoint = checkpoints_by_id[checkpoint_id]
        oracle = checkpoint["oracle"]
        expected = parse_typed_value(oracle["expected"])
        projection = oracle["projection"]
        gui_channel = gui_channels.get(checkpoint_id, {})
        gui_state = gui_channel.get("state", {})
        gui_projection_found = (
            isinstance(gui_state, Mapping) and projection in gui_state
        )
        gui_actual = gui_state.get(projection) if gui_projection_found else None
        if not gui_projection_found and isinstance(gui_state, Mapping):
            canonical_channel = normalize_gui_observer_channel(
                {
                    "observer": gui_channel.get("observer"),
                    "projection": projection,
                    "arguments": deepcopy(gui_channel.get("arguments", [])),
                }
            )
            canonical_projection = canonical_channel["projection"]
            if canonical_projection in gui_state:
                gui_actual = gui_state.get(canonical_projection)
                gui_projection_found = True
        if (
            not gui_projection_found
            and gui_channel.get("observer") == "writer_document_text"
            and projection == "text_slice"
        ):
            gui_actual = gui_state.get("text")
            gui_projection_found = "text" in gui_state
        if (
            not gui_projection_found
            and isinstance(gui_state, Mapping)
            and gui_channel.get("projection") == projection
            and len(gui_state) > 1
        ):
            gui_actual = dict(gui_state)
        gui_actual = normalize_gui_observer_value(
            {
                "observer": gui_channel.get("observer"),
                "projection": projection,
                "arguments": deepcopy(gui_channel.get("arguments", [])),
            },
            gui_actual,
        )
        if projection.endswith("_delta"):
            gui_pre_channel = gui_pre_channels.get(checkpoint_id, {})
            gui_pre_state = gui_pre_channel.get("state", {})
            gui_before = (
                gui_pre_state.get(projection)
                if isinstance(gui_pre_state, Mapping)
                else None
            )
            gui_before = normalize_gui_observer_value(
                {
                    "observer": gui_pre_channel.get("observer"),
                    "projection": projection,
                    "arguments": deepcopy(gui_pre_channel.get("arguments", [])),
                },
                gui_before,
            )
            if (
                isinstance(gui_before, (int, float))
                and not isinstance(gui_before, bool)
                and isinstance(gui_actual, (int, float))
                and not isinstance(gui_actual, bool)
            ):
                gui_actual -= gui_before
                action_request = (
                    cli_test.get("actions", [{}])[0].get("request")
                    if cli_test.get("actions")
                    else {}
                )
                if (
                    isinstance(action_request, Mapping)
                    and action_request.get("capability") == "calc.sheet.delete"
                ):
                    gui_actual += _calc_sheet_delete_count(action_request)
        checkpoint_states = cli_state.get("__checkpoint_states__")
        cli_actual = (
            checkpoint_states.get(checkpoint_id, {}).get(projection)
            if isinstance(checkpoint_states, Mapping)
            else cli_state.get(projection)
        )
        cli_actual = normalize_gui_observer_value(
            {
                "observer": gui_channel.get("observer"),
                "projection": projection,
                "arguments": deepcopy(gui_channel.get("arguments", [])),
            },
            cli_actual,
        )
        gui_vector.append(
            {
                "checkpoint_id": checkpoint_id,
                "actual": gui_actual,
                "expected": expected,
                "passed": _checkpoint_passes(
                    gui_actual,
                    oracle["comparison"],
                    expected,
                    projection=projection,
                ),
            }
        )
        cli_vector.append(
            {
                "checkpoint_id": checkpoint_id,
                "actual": cli_actual,
                "expected": expected,
                "passed": _checkpoint_passes(
                    cli_actual,
                    oracle["comparison"],
                    expected,
                    projection=projection,
                ),
            }
        )
    obligation_ids = [
        item["semantic_obligation_id"] for item in cli_test["checkpoints"]
    ]
    checks = {
        "gui_source_test_unchanged": (
            gui_intent_observations.get("source_test_unchanged") is True
        ),
        "gui_intent_evidence_complete": gui_intent.get("status")
        == "evidence_complete",
        "checkpoint_ids_exact": [
            item["checkpoint_id"] for item in cli_test["checkpoints"]
        ]
        == list(intent["checkpoint_ids"]),
        "semantic_obligation_ids_exact": obligation_ids
        == list(intent["obligation_ids"]),
        "gui_all_checkpoints_pass": all(item["passed"] for item in gui_vector),
        "cli_all_checkpoints_pass": all(item["passed"] for item in cli_vector),
        "same_checkpoint_values": [item["actual"] for item in gui_vector]
        == [item["actual"] for item in cli_vector],
    }
    return {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "intent_id": intent["intent_id"],
        "scope": "semantic_checkpoint_equivalence",
        "passed": all(checks.values()),
        "checks": checks,
        "semantic_obligation_ids": obligation_ids,
        "gui_checkpoint_vector": gui_vector,
        "cli_checkpoint_vector": cli_vector,
    }


def compare_gui_and_cli_test(
    *,
    task_spec: Mapping[str, Any],
    intent: Mapping[str, Any],
    cli_test: Mapping[str, Any],
    gui_observations: Mapping[str, Any],
    cli_execution: Mapping[str, Any],
) -> dict[str, Any]:
    gui_action = gui_observations["actions"][0]
    gui_state = gui_action["post_state"]
    cli_state = cli_execution["persisted_state"]
    gui_vector = checkpoint_vector(dict(task_spec), gui_state)
    cli_vector = checkpoint_vector(dict(task_spec), cli_state)
    gui_bools = [item["actual"] for item in gui_vector]
    cli_bools = [item["actual"] for item in cli_vector]
    obligation_ids = [
        item["semantic_obligation_id"] for item in cli_test["checkpoints"]
    ]
    checks = {
        "gui_provenance_is_live": gui_action.get("provenance") == "live_gui",
        "checkpoint_ids_exact": [
            item["checkpoint_id"] for item in cli_test["checkpoints"]
        ]
        == list(intent["checkpoint_ids"]),
        "semantic_obligation_ids_exact": obligation_ids
        == list(intent["obligation_ids"]),
        "gui_all_checkpoints_pass": all(gui_bools),
        "cli_all_checkpoints_pass": all(cli_bools),
        "same_checkpoint_vector": gui_bools == cli_bools,
        "same_final_state": gui_state == cli_state,
    }
    return {
        "schema_version": 1,
        "task_id": task_spec["task_id"],
        "passed": all(checks.values()),
        "checks": checks,
        "semantic_obligation_ids": obligation_ids,
        "gui_checkpoint_vector": gui_vector,
        "cli_checkpoint_vector": cli_vector,
        "gui_state": gui_state,
        "cli_state": cli_state,
    }


class SameAppCLITestRenderer:

    @staticmethod
    def _test_name(value: str) -> str:
        safe = re.sub(r"[^a-zA-Z0-9_]", "_", value)
        return (safe if safe and not safe[0].isdigit() else "checkpoint_" + safe).lower()

    def render(self, *, inputs: Mapping[str, Any]) -> str:
        encoded = json.dumps(dict(inputs), sort_keys=True)
        tests = []
        for checkpoint in inputs["cli_test"]["checkpoints"]:
            checkpoint_id = checkpoint["checkpoint_id"]
            tests.append(
                f'''\n\ndef test_{self._test_name(checkpoint_id)}(execution_result):
    checkpoint = CHECKPOINTS[{checkpoint_id!r}]
    assert checkpoint["passed"] is True
'''
            )
        return f'''"""Generated standalone same-application CLI Test."""

import json
from pathlib import Path

import pytest

from generation_pipeline.same_app_cli_test import execute_same_app_cli_test


INPUTS = json.loads({encoded!r})
CHECKPOINTS = {{}}


@pytest.fixture(scope="module")
def execution_result():
    result = execute_same_app_cli_test(
        cli_test=INPUTS["cli_test"],
        task_spec=INPUTS["task_spec"],
        intent=INPUTS["intent"],
        approved_request=INPUTS.get("approved_request"),
        launcher=Path(INPUTS["launcher"]),
        python_executable=Path(INPUTS["python_executable"]),
        lo_app=Path(INPUTS["lo_app"]),
        profile_template=Path(INPUTS["profile_template"]),
        application_run_id=INPUTS["application_run_id"],
        output_directory=Path(INPUTS["output_directory"]),
        timeout_seconds=INPUTS["timeout_seconds"],
    )
    Path(INPUTS["result_path"]).write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\\n",
        encoding="utf-8",
    )
    CHECKPOINTS.update(
        {{item["checkpoint_id"]: item for item in result["checkpoints"]}}
    )
    return result
{''.join(tests)}'''

    def write(self, path: Path, *, inputs: Mapping[str, Any]) -> Path:
        path.write_text(self.render(inputs=inputs), encoding="utf-8")
        return path


__all__ = [
    "SameAppCLITestRenderer",
    "build_same_app_cli_test_spec",
    "compare_gui_and_cli_test",
    "compare_gui_intent_and_cli_test",
    "evaluate_live_checkpoints",
    "execute_same_app_cli_test",
    "normalize_connector_state",
    "request_cli_argv",
    "validate_generated_cli_test_input",
    "validate_same_app_cli_test_spec",
]
