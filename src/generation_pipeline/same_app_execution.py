from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import re
from typing import Any, Mapping

from generation_pipeline.app_connectors import AppConnector, ConnectorError, SAME_APP_BACKEND
from generation_pipeline.apps.libreoffice.app_registry import (
    CALC_APP,
    WRITER_APP,
    capability_catalog_for_app,
    identity_observer_catalog_for_app,
)
from generation_pipeline.apps.libreoffice.uno_connector import LibreOfficeUNOConnector
from generation_pipeline.task_spec import parse_typed_value


EXECUTED_COMMAND_MODE = "executed_command"
IDENTITY_ZERO_ACTION_MODE = "identity_zero_action"
STATE_TRANSITION_VERIFICATION = "state_transition"
OPERATION_RESULT_VERIFICATION = "operation_result"


def materialized_arguments(intent: Mapping[str, Any]) -> dict[str, Any]:
    arguments: dict[str, Any] = {}
    for record in intent.get("bound_arguments", []):
        name = record.get("name")
        if not isinstance(name, str) or not name:
            raise ConnectorError("Semantic Intent has an invalid bound argument")
        arguments[name] = (
            parse_typed_value(
                {
                    "value_type": record["value_type"],
                    "value": record.get("value"),
                }
            )
            if "value_type" in record
            else record.get("value")
        )
    return arguments


def _normalize_calc_search_replace_arguments(
    intent: Mapping[str, Any], arguments: dict[str, Any]
) -> dict[str, Any]:
    result = dict(arguments)
    for source_name, target_name in (
        ("search_term", "search_text"),
        ("replacement_term", "replacement_text"),
    ):
        if source_name not in result:
            continue
        value = result.pop(source_name)
        if target_name in result and result[target_name] != value:
            raise ConnectorError(
                f"Calc replacement has conflicting {target_name} arguments"
            )
        result[target_name] = value
    source_operations = {
        str(action.get("operation_type"))
        for action in intent.get("source_actions", [])
        if isinstance(action, Mapping)
    }
    if "enable_all_sheets" in source_operations:
        if "scope" in result and result["scope"] != "all_sheets":
            raise ConnectorError("Calc replacement has conflicting scope actions")
        result["scope"] = "all_sheets"
    if "enabled" in result:
        binding = next(
            (
                item
                for item in intent.get("bound_arguments", [])
                if isinstance(item, Mapping) and item.get("name") == "enabled"
            ),
            None,
        )
        action_id = binding.get("source_action_id") if binding else None
        action = next(
            (
                item
                for item in intent.get("source_actions", [])
                if isinstance(item, Mapping) and item.get("action_id") == action_id
            ),
            None,
        )
        target = {
            "set_regular_expression_enabled": "regular_expression_enabled",
            "set_match_case_enabled": "match_case_enabled",
        }.get(action.get("operation_type") if action else None)
        if target is None:
            raise ConnectorError(
                "Calc search option 'enabled' has no source-bound option identity"
            )
        value = result.pop("enabled")
        if target in result and result[target] != value:
            raise ConnectorError(
                f"Calc search option conflicts with source-bound {target}"
            )
        result[target] = value
    if result.get("scope") == "selection" and not isinstance(
        result.get("range"), str
    ):
        raise ConnectorError(
            "Calc selection-scoped replacement requires a source-bound range"
        )
    return result


def _normalize_calc_text_to_columns_arguments(
    arguments: dict[str, Any]
) -> dict[str, Any]:
    result = dict(arguments)
    for source_name, target_name in (
        ("source_range", "range"),
        ("source_column", "column"),
        ("enabled_delimiter", "delimiter"),
        ("separator", "delimiter"),
    ):
        if source_name not in result:
            continue
        value = result.pop(source_name)
        if target_name in result and result[target_name] != value:
            raise ConnectorError(
                f"Calc Text-to-Columns has conflicting {target_name} arguments"
            )
        result[target_name] = value
    if "delimiter" in result:
        result["delimiter"] = {
            "space": " ",
            "semicolon": ";",
            "comma": ",",
            "dot": ".",
            "pipe": "|",
        }.get(result["delimiter"], result["delimiter"])
    mode = result.get("mode", result.get("parsing_mode", result.get("separation_mode")))
    if mode is not None and mode != "separated_by":
        raise ConnectorError(
            f"Calc Text-to-Columns mode is not supported: {mode}"
        )
    for name in ("mode", "parsing_mode", "separation_mode"):
        result.pop(name, None)
    if result.get("separated_mode_enabled") is False:
        raise ConnectorError("Calc Text-to-Columns separated mode is disabled")
    return result


def _normalize_calc_print_setup_arguments(
    intent: Mapping[str, Any], arguments: dict[str, Any]
) -> dict[str, Any]:
    result = dict(arguments)
    capability = intent.get("capability")
    if capability == "spreadsheet.page_format.adjust_scale_width":
        result["axis"] = "width"
    elif capability == "spreadsheet.page_format.adjust_scale_height":
        result["axis"] = "height"
    return result


def _route_registered_module_intent(
    intent: Mapping[str, Any],
    *,
    app_id: str,
    backend: str,
    catalog: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    capability = _resolve_catalog_capability(intent, app_id=app_id)
    record = catalog[capability]
    arguments = materialized_arguments(intent)
    if app_id == CALC_APP and capability == "calc.search_replace.replace_all":
        arguments = _normalize_calc_search_replace_arguments(intent, arguments)
    if app_id == CALC_APP and capability == "spreadsheet.text_to_columns.apply":
        arguments = _normalize_calc_text_to_columns_arguments(arguments)
    if app_id == CALC_APP and capability == "calc.print_setup.configure":
        arguments = _normalize_calc_print_setup_arguments(intent, arguments)
    mappings = record.get("intent_argument_map", {})
    if not isinstance(mappings, Mapping):
        raise ConnectorError(f"Capability {capability} has an invalid argument map")
    for source_name, target_name in mappings.items():
        if source_name not in arguments:
            continue
        if not isinstance(target_name, str) or not target_name:
            raise ConnectorError(
                f"Capability {capability} has an invalid argument target"
            )
        value = arguments.pop(source_name)
        if target_name in arguments and arguments[target_name] != value:
            raise ConnectorError(
                f"Capability {capability} has conflicting intent arguments"
            )
        arguments[target_name] = value
    operation_argument = record.get("intent_operation_argument")
    if operation_argument is not None:
        if not isinstance(operation_argument, str) or not operation_argument:
            raise ConnectorError(
                f"Capability {capability} has an invalid operation argument"
            )
        operation = intent.get("operation")
        if not isinstance(operation, str) or not operation:
            raise ConnectorError(
                f"Capability {capability} requires an intent operation"
            )
        if (
            operation_argument in arguments
            and arguments[operation_argument] != operation
        ):
            raise ConnectorError(
                f"Capability {capability} has conflicting operation arguments"
            )
        arguments[operation_argument] = operation
    required = record.get("arguments", [])
    optional = set(record.get("optional_arguments", []))
    defaults = record.get("argument_defaults", {})
    if (
        not isinstance(required, list)
        or not isinstance(defaults, Mapping)
        or not all(isinstance(item, str) and item for item in required)
    ):
        raise ConnectorError(f"Capability {capability} has invalid arguments")
    allowed = set(required) | optional | set(defaults)
    if not set(required).issubset(arguments) or not set(arguments).issubset(allowed):
        raise ConnectorError(
            f"Capability {capability} requires arguments {required} and permits "
            f"optional arguments {sorted(optional | set(defaults))}"
        )
    arguments = {**defaults, **arguments}
    alternatives = record.get("argument_alternatives", [])
    if not isinstance(alternatives, list) or not all(
        isinstance(group, list)
        and group
        and all(isinstance(name, str) and name for name in group)
        for group in alternatives
    ):
        raise ConnectorError(
            f"Capability {capability} has invalid argument alternatives"
        )
    if alternatives and not any(set(group).issubset(arguments) for group in alternatives):
        raise ConnectorError(
            f"Capability {capability} requires one argument group from {alternatives}"
        )
    allowed_values = record.get("allowed_argument_values", {})
    if not isinstance(allowed_values, Mapping):
        raise ConnectorError(
            f"Capability {capability} has invalid allowed argument values"
        )
    for name, values in allowed_values.items():
        if (
            not isinstance(values, list)
            or not values
            or arguments.get(name) not in values
        ):
            raise ConnectorError(
                f"Capability {capability} does not support {name}="
                f"{arguments.get(name)!r}"
            )
    allowed_suffixes = record.get("allowed_argument_suffixes", {})
    if not isinstance(allowed_suffixes, Mapping):
        raise ConnectorError(
            f"Capability {capability} has invalid argument suffix policy"
        )
    for name, suffixes in allowed_suffixes.items():
        if name not in arguments:
            continue
        value = arguments[name]
        if (
            not isinstance(suffixes, list)
            or not suffixes
            or not isinstance(value, str)
            or not value.lower().endswith(tuple(str(item).lower() for item in suffixes))
        ):
            raise ConnectorError(
                f"Capability {capability} does not support {name}={value!r}"
            )
    observer = record.get("observer")
    observer_arguments: dict[str, Any] = {}
    semantic_projection_map = record.get("semantic_projection_map", {})
    if record.get("checkpoint_observer_bundle") is True:
        routes = record.get("checkpoint_observer_routes")
        if not isinstance(routes, Mapping):
            raise ConnectorError(
                f"Capability {capability} has no checkpoint observer routes"
            )
        bound_routes = []
        for checkpoint in intent.get("source_checkpoints", []):
            if not isinstance(checkpoint, Mapping):
                raise ConnectorError(f"Capability {capability} checkpoint is invalid")
            oracle = checkpoint.get("oracle")
            checkpoint_id = checkpoint.get("checkpoint_id")
            if not isinstance(oracle, Mapping) or not isinstance(checkpoint_id, str):
                raise ConnectorError(f"Capability {capability} checkpoint is invalid")
            key = f"{oracle.get('observer')}:{oracle.get('projection')}"
            route = routes.get(key)
            if not isinstance(route, Mapping):
                raise ConnectorError(
                    f"Capability {capability} has no observer route for {key}"
                )
            static_arguments = route.get("observer_arguments", {})
            if not isinstance(static_arguments, Mapping):
                raise ConnectorError(
                    f"Capability {capability} has invalid static observer arguments for {key}"
                )
            route_arguments = {
                str(name): value for name, value in static_arguments.items()
            }
            for item in oracle.get("arguments", []):
                if not isinstance(item, Mapping) or not isinstance(
                    item.get("name"), str
                ):
                    continue
                name = str(item["name"])
                if name in route_arguments:
                    raise ConnectorError(
                        f"Capability {capability} observer argument conflicts for {key}"
                    )
                route_arguments[name] = parse_typed_value(
                    {
                        "value_type": item.get("value_type"),
                        "value": item.get("value"),
                    }
                )
            route_argument_map = route.get("observer_argument_map", {})
            if not isinstance(route_argument_map, Mapping):
                raise ConnectorError(
                    f"Capability {capability} has invalid observer argument map for {key}"
                )
            for observer_name, command_name in route_argument_map.items():
                if (
                    not isinstance(observer_name, str)
                    or not isinstance(command_name, str)
                    or observer_name in route_arguments
                    or command_name not in arguments
                ):
                    raise ConnectorError(
                        f"Capability {capability} cannot bind observer argument for {key}"
                    )
                route_arguments[observer_name] = arguments[command_name]
            projection_map = route.get("semantic_projection_map")
            prestate_required = route.get("prestate_required", True)
            if not isinstance(prestate_required, bool):
                raise ConnectorError(
                    f"Capability {capability} has invalid prestate policy for {key}"
                )
            source_projection = oracle.get("projection")
            if (
                not isinstance(projection_map, Mapping)
                or source_projection not in projection_map
            ):
                raise ConnectorError(
                    f"Capability {capability} has invalid projection route for {key}"
                )
            bound_routes.append(
                {
                    "checkpoint_id": checkpoint_id,
                    "observer": str(route["observer"]),
                    "arguments": route_arguments,
                    "source_projection": source_projection,
                    "connector_projection": projection_map[source_projection],
                    "prestate_required": prestate_required,
                }
            )
        observer = f"{app_id}.checkpoint_bundle"
        observer_arguments = {"routes": bound_routes}
        semantic_projection_map = {}
    elif record.get("observer_argument_map") is not None:
        argument_map = record["observer_argument_map"]
        if not isinstance(argument_map, Mapping):
            raise ConnectorError(
                f"Capability {capability} has invalid observer arguments"
            )
        for observer_name, command_name in argument_map.items():
            if command_name not in arguments:
                raise ConnectorError(
                    f"Capability {capability} observer binding is missing {command_name}"
                )
            observer_arguments[str(observer_name)] = arguments[command_name]
    else:
        observer_arguments = dict(arguments)
    if not isinstance(observer, str) or not observer:
        raise ConnectorError(f"Capability {capability} has no observer")
    request = {
        "schema_version": 2,
        "app": app_id,
        "backend": backend,
        "intent_id": intent.get("intent_id"),
        "capability": capability,
        "command": record["command"],
        "arguments": arguments,
        "observer": observer,
        "observer_arguments": observer_arguments,
        "semantic_projection_map": dict(semantic_projection_map),
    }
    if record.get("checkpoint_observer_bundle") is True:
        request["checkpoint_observer_bundle"] = True
    return request


def _resolve_catalog_capability(
    intent: Mapping[str, Any], *, app_id: str = WRITER_APP
) -> str:
    proposed = intent.get("capability")
    catalog = capability_catalog_for_app(app_id)
    if proposed in catalog:
        return str(proposed)
    operation = intent.get("operation")
    candidates = []
    for capability, record in catalog.items():
        if proposed not in record.get("capability_aliases", []):
            continue
        guarded = record.get("capability_alias_operations", {})
        allowed = guarded.get(proposed) if isinstance(guarded, Mapping) else None
        if allowed is not None and operation not in allowed:
            continue
        candidates.append(capability)
    if len(candidates) != 1:
        raise ConnectorError(
            f"Capability is not implemented by the same-app connector: {proposed}; "
            f"trusted aliases matched {len(candidates)} capabilities"
        )
    return candidates[0]


def intent_routes_to_capability(
    intent: Mapping[str, Any], capability: str, *, app_id: str = WRITER_APP
) -> bool:
    try:
        return _resolve_catalog_capability(intent, app_id=app_id) == capability
    except ConnectorError:
        return False


def _map_intent_arguments(
    capability: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    record = LibreOfficeUNOConnector.capability_catalog[capability]
    mappings = record.get("intent_argument_map", {})
    if not isinstance(mappings, Mapping):
        raise ConnectorError(
            f"Capability {capability} has an invalid intent argument map"
        )
    result = dict(arguments)
    for source_name, binding in mappings.items():
        if source_name not in result:
            continue
        value = result.pop(source_name)
        if isinstance(binding, str):
            target_name = binding
        elif isinstance(binding, Mapping) and set(binding) == {
            "target",
            "transform",
        }:
            target_name = binding["target"]
            transform = binding["transform"]
            if transform != "unicode_code_point" or not isinstance(value, str):
                raise ConnectorError(
                    f"Capability {capability} has an invalid argument transform"
                )
            try:
                value = chr(int(value, 16))
            except (ValueError, OverflowError) as error:
                raise ConnectorError("invalid Unicode code point") from error
        else:
            raise ConnectorError(
                f"Capability {capability} has an invalid intent argument binding"
            )
        if not isinstance(target_name, str) or not target_name:
            raise ConnectorError(
                f"Capability {capability} has an invalid intent argument target"
            )
        if target_name in result and result[target_name] != value:
            raise ConnectorError(
                f"Capability {capability} has conflicting intent arguments"
            )
        result[target_name] = value
    return result


def _normalize_replace_all_scope(
    intent: Mapping[str, Any], arguments: dict[str, Any]
) -> dict[str, Any]:
    result = dict(arguments)
    source_actions = {
        str(action.get("action_id")): action
        for action in intent.get("source_actions", [])
        if isinstance(action, Mapping) and isinstance(action.get("action_id"), str)
    }
    bindings = {
        str(binding.get("name")): str(binding.get("source_action_id"))
        for binding in intent.get("bound_arguments", [])
        if isinstance(binding, Mapping)
        and isinstance(binding.get("name"), str)
        and isinstance(binding.get("source_action_id"), str)
    }
    if "source_text" in result:
        action = source_actions.get(bindings.get("source_text", ""), {})
        if action.get("capability") != "writer.paragraph.insert_text":
            raise ConnectorError(
                "replace-all source_text is not bound to a document precondition"
            )
        result.pop("source_text")
    if "selection_only" in result:
        selection_only = result.pop("selection_only")
        if not isinstance(selection_only, bool):
            raise ConnectorError("selection_only must be boolean")
        if selection_only and not any(
            action.get("capability") == "writer.selection.select_all"
            for action in source_actions.values()
        ):
            raise ConnectorError(
                "selection-only replace requires a source-grounded select-all scope"
            )
    source_operations = {
        str(action.get("operation_type"))
        for action in intent.get("source_actions", [])
        if isinstance(action, Mapping)
    }
    if "similarity_option" in result:
        if (
            result.pop("similarity_option") != "similarity"
            or "ensure_option_disabled" not in source_operations
        ):
            raise ConnectorError("replace-all similarity option is ambiguous")
        result["similarity_enabled"] = False
    if "regular_expression_option" in result:
        if (
            result.pop("regular_expression_option") != "regular_expression"
            or "enable_option" not in source_operations
        ):
            raise ConnectorError("replace-all regular-expression option is ambiguous")
        result["regular_expression_enabled"] = True
    return result


def _normalize_table_structure_arguments(
    intent: Mapping[str, Any], arguments: dict[str, Any]
) -> dict[str, Any]:
    table_index = next(
        (
            arguments[name]
            for name in ("table_index", "table", "target_table")
            if name in arguments
        ),
        None,
    )
    base_cell = next(
        (
            arguments[name]
            for name in ("cell", "target_cell")
            if name in arguments
        ),
        None,
    )
    if (
        isinstance(table_index, bool)
        or not isinstance(table_index, int)
        or table_index < 0
        or not isinstance(base_cell, str)
    ):
        raise ConnectorError(
            "table structure intent requires a source-bound table and cell"
        )
    match = re.fullmatch(r"([A-Z]+)([1-9][0-9]*)", base_cell)
    if match is None:
        raise ConnectorError("table structure intent has an invalid cell")
    column = 0
    for character in match.group(1):
        column = column * 26 + ord(character) - 64
    row = int(match.group(2))

    proposed = str(intent.get("capability", ""))
    operation_seen = False
    for action in intent.get("source_actions", []):
        if not isinstance(action, Mapping):
            continue
        if action.get("capability") == proposed:
            operation_seen = True
            break
        operation_type = str(action.get("operation_type", ""))
        if operation_type not in {
            "move_right",
            "move_left",
            "move_cursor_down",
            "move_cursor_up",
        }:
            continue
        action_arguments = {
            str(item["name"]): parse_typed_value(
                {
                    "value_type": item["value_type"],
                    "value": item.get("value"),
                }
            )
            for item in action.get("arguments", [])
            if isinstance(item, Mapping) and isinstance(item.get("name"), str)
        }
        count = action_arguments.get("count", 1)
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ConnectorError("table cursor movement requires a non-negative count")
        if operation_type == "move_right":
            column += count
        elif operation_type == "move_left":
            column -= count
        elif operation_type == "move_cursor_down":
            row += count
        else:
            row -= count
    if not operation_seen or column < 1 or row < 1:
        raise ConnectorError("table structure target cannot be resolved from source actions")

    target_column = ""
    number = column
    while number:
        number, remainder = divmod(number - 1, 26)
        target_column = chr(65 + remainder) + target_column
    operation = str(intent.get("operation", ""))
    normalized = {
        "table_index": table_index,
        "target_cell": f"{target_column}{row}",
        "verification_cell": base_cell,
        "baseline_rows": next(
            (arguments[name] for name in ("rows", "table_rows") if name in arguments),
            None,
        ),
        "baseline_columns": next(
            (
                arguments[name]
                for name in ("columns", "table_columns")
                if name in arguments
            ),
            None,
        ),
    }
    if any(
        isinstance(normalized[name], bool)
        or not isinstance(normalized[name], int)
        or normalized[name] < 1
        for name in ("baseline_rows", "baseline_columns")
    ):
        raise ConnectorError("table structure intent requires source table dimensions")
    normalized["axis"] = "row" if proposed == "writer.table.row.insert" else "column"
    normalized["dimension_delta"] = (
        -1 if proposed == "writer.table.column.delete" else 1
    )
    if proposed in {"writer.table.column.insert", "writer.table.row.insert"}:
        if "after_current" in operation:
            normalized["position"] = "after"
        elif "before_current" in operation:
            normalized["position"] = "before"
        else:
            raise ConnectorError("table insertion requires before/after source semantics")
    return normalized


def _normalize_writer_text_to_table_arguments(
    arguments: dict[str, Any],
) -> dict[str, Any]:
    result = dict(arguments)
    source_text = result.get("source_text")
    start = result.get("start_offset")
    end = result.get("end_offset")
    if start is not None or end is not None:
        if (
            not isinstance(source_text, str)
            or isinstance(start, bool)
            or not isinstance(start, int)
            or isinstance(end, bool)
            or not isinstance(end, int)
            or start != 0
            or end != len(source_text)
        ):
            raise ConnectorError(
                "text-to-table selection must cover the complete source text"
            )
    delimiter = result.get("delimiter")
    if isinstance(delimiter, str):
        result["delimiter"] = {
            "comma": ",",
            "colon": ":",
            "semicolon": ";",
            "space": " ",
            "tab": "\t",
        }.get(delimiter, delimiter)
    result.setdefault("first_row_as_heading", False)
    return result


def _normalize_paragraph_metric_alias_arguments(
    arguments: dict[str, Any]
) -> dict[str, Any]:
    property_name = arguments.get("property")
    metric = {
        "before_text_indent": "left_margin",
        "after_text_indent": "right_margin",
        "first_line_indent": "first_line_indent",
        "spacing_above_paragraph": "top_margin",
        "spacing_below_paragraph": "bottom_margin",
    }.get(property_name)
    direction = arguments.get("direction")
    steps = arguments.get("steps")
    if (
        metric is None
        or direction not in {"increase", "decrease"}
        or isinstance(steps, bool)
        or not isinstance(steps, int)
        or steps < 1
    ):
        raise ConnectorError("paragraph metric alias arguments are invalid")
    return {
        "metrics": [metric],
        "direction": direction,
        "steps_per_metric": steps,
    }


def _bind_explicit_history_sequence(
    intent: Mapping[str, Any], capability: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    if capability != "writer.history.redo":
        return arguments
    actions = intent.get("source_actions", [])
    if not isinstance(actions, list):
        raise ConnectorError("history source actions must be a list")
    sequence = [
        action.get("capability")
        for action in actions
        if isinstance(action, Mapping)
        and action.get("capability")
        in {"writer.history.undo", "writer.history.redo"}
    ]
    if not sequence:
        return arguments
    if len(sequence) != len(actions) or sequence[-1] != "writer.history.redo":
        raise ConnectorError("history redo intent has an unsupported action sequence")
    first_redo = sequence.index("writer.history.redo")
    if any(item != "writer.history.undo" for item in sequence[:first_redo]) or any(
        item != "writer.history.redo" for item in sequence[first_redo:]
    ):
        raise ConnectorError("history redo intent must declare Undo actions before Redo")
    result = dict(arguments)
    result["prepare_undo_count"] = first_redo
    result["count"] = len(sequence) - first_redo
    return result


def _bind_source_action_count(
    intent: Mapping[str, Any], capability: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    target = LibreOfficeUNOConnector.capability_catalog[capability].get(
        "source_action_count_argument"
    )
    if target is None:
        return arguments
    if not isinstance(target, str) or not target:
        raise ConnectorError(
            f"Capability {capability} has an invalid source action count binding"
        )
    proposed = intent.get("capability")
    actions = intent.get("source_actions", [])
    if not isinstance(actions, list):
        raise ConnectorError("Semantic Intent source_actions must be a list")
    if not actions:
        return arguments
    count = sum(
        1
        for action in actions
        if isinstance(action, Mapping)
        and action.get("capability") in {capability, proposed}
    )
    if count < 1:
        raise ConnectorError(
            f"Capability {capability} has no matching source action"
        )
    result = dict(arguments)
    if target in result and result[target] != count:
        raise ConnectorError(
            f"Capability {capability} has conflicting source action count"
        )
    result[target] = count
    return result


def _bind_checkpoint_target_arguments(
    intent: Mapping[str, Any],
    *,
    capability: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    mapping = LibreOfficeUNOConnector.capability_catalog[capability].get(
        "checkpoint_argument_map", {}
    )
    if not isinstance(mapping, Mapping):
        raise ConnectorError(
            f"Capability {capability} has an invalid checkpoint argument map"
        )
    checkpoints = intent.get("source_checkpoints", [])
    for command_argument, source_names in mapping.items():
        if command_argument in arguments:
            continue
        if (
            not isinstance(command_argument, str)
            or not isinstance(source_names, list)
            or not source_names
            or not all(isinstance(name, str) and name for name in source_names)
        ):
            raise ConnectorError(
                f"Capability {capability} has an invalid checkpoint argument map"
            )
        values: list[Any] = []
        for checkpoint in checkpoints:
            oracle = checkpoint.get("oracle") if isinstance(checkpoint, Mapping) else None
            if not isinstance(oracle, Mapping):
                continue
            for record in oracle.get("arguments", []):
                if (
                    isinstance(record, Mapping)
                    and record.get("name") in source_names
                ):
                    values.append(
                        parse_typed_value(
                            {
                                "value_type": record.get("value_type"),
                                "value": record.get("value"),
                            }
                        )
                    )
        unique = []
        for value in values:
            if value not in unique:
                unique.append(value)
        if len(unique) > 1:
            raise ConnectorError(
                f"Capability {capability} has conflicting checkpoint targets for "
                f"{command_argument}"
            )
        if len(unique) == 1:
            arguments[command_argument] = unique[0]
    return arguments


def _checkpoint_observer_arguments(
    intent: Mapping[str, Any], *, observer: str
) -> dict[str, Any]:
    matches: list[Mapping[str, Any]] = []
    for checkpoint in intent.get("source_checkpoints", []):
        if not isinstance(checkpoint, Mapping):
            continue
        oracle = checkpoint.get("oracle")
        if isinstance(oracle, Mapping) and oracle.get("observer") == observer:
            matches.append(oracle)
    if len(matches) != 1:
        raise ConnectorError(
            f"observer {observer} requires exactly one matching checkpoint; "
            f"found {len(matches)}"
        )
    result: dict[str, Any] = {}
    for record in matches[0].get("arguments", []):
        if not isinstance(record, Mapping):
            raise ConnectorError(f"observer {observer} has an invalid argument")
        name = record.get("name")
        if not isinstance(name, str) or not name or name in result:
            raise ConnectorError(f"observer {observer} has invalid argument names")
        result[name] = parse_typed_value(
            {"value_type": record.get("value_type"), "value": record.get("value")},
            f"observer {observer}.{name}",
        )
    return result


def _checkpoint_observer_route(
    intent: Mapping[str, Any], *, capability: str
) -> tuple[str, dict[str, Any], dict[str, str]] | None:
    routes = LibreOfficeUNOConnector.capability_catalog[capability].get(
        "checkpoint_observer_routes"
    )
    if routes is None:
        return None
    checkpoints = intent.get("source_checkpoints", [])
    if checkpoints == []:
        return None
    if not isinstance(checkpoints, list) or len(checkpoints) != 1:
        raise ConnectorError(
            f"Capability {capability} requires exactly one checkpoint observer"
        )
    oracle = checkpoints[0].get("oracle")
    if not isinstance(oracle, Mapping):
        raise ConnectorError(f"Capability {capability} checkpoint has no oracle")
    key = f"{oracle.get('observer')}:{oracle.get('projection')}"
    route = routes.get(key)
    if not isinstance(route, Mapping):
        raise ConnectorError(
            f"Capability {capability} has no observer route for {key}"
        )
    static_arguments = route.get("observer_arguments", {})
    if not isinstance(static_arguments, Mapping):
        raise ConnectorError(
            f"Capability {capability} observer arguments are invalid"
        )
    observer_arguments: dict[str, Any] = {
        str(name): value for name, value in static_arguments.items()
    }
    for record in oracle.get("arguments", []):
        if not isinstance(record, Mapping):
            raise ConnectorError(f"Capability {capability} observer argument invalid")
        name = record.get("name")
        if not isinstance(name, str) or not name or name in observer_arguments:
            raise ConnectorError(f"Capability {capability} observer argument invalid")
        observer_arguments[name] = parse_typed_value(
            {
                "value_type": record.get("value_type"),
                "value": record.get("value"),
            }
        )
    projection_map = route.get("semantic_projection_map")
    if not isinstance(projection_map, Mapping):
        raise ConnectorError(f"Capability {capability} observer projection invalid")
    return (
        str(route["observer"]),
        observer_arguments,
        {str(key): str(value) for key, value in projection_map.items()},
    )


def _checkpoint_observer_bundle(
    intent: Mapping[str, Any], *, capability: str
) -> list[dict[str, Any]] | None:
    record = LibreOfficeUNOConnector.capability_catalog[capability]
    if record.get("checkpoint_observer_bundle") is not True:
        return None
    checkpoints = intent.get("source_checkpoints", [])
    if not checkpoints:
        return None
    if (
        capability in {"writer.history.undo", "writer.history.redo"}
        and isinstance(checkpoints, list)
        and len(checkpoints) == 1
    ):
        return None
    routes = record.get("checkpoint_observer_routes")
    if not isinstance(routes, Mapping):
        raise ConnectorError(
            f"Capability {capability} has no checkpoint observer routes"
        )
    result: list[dict[str, Any]] = []
    if not isinstance(checkpoints, list) or not checkpoints:
        raise ConnectorError(
            f"Capability {capability} requires source checkpoints"
        )
    for checkpoint in checkpoints:
        if not isinstance(checkpoint, Mapping):
            raise ConnectorError(
                f"Capability {capability} has an invalid checkpoint"
            )
        checkpoint_id = checkpoint.get("checkpoint_id")
        oracle = checkpoint.get("oracle")
        if not isinstance(checkpoint_id, str) or not isinstance(oracle, Mapping):
            raise ConnectorError(
                f"Capability {capability} has an invalid checkpoint oracle"
            )
        source_projection = oracle.get("projection")
        key = f"{oracle.get('observer')}:{source_projection}"
        route = routes.get(key)
        if not isinstance(route, Mapping):
            raise ConnectorError(
                f"Capability {capability} has no observer route for {key}"
            )
        projection_map = route.get("semantic_projection_map")
        if (
            not isinstance(source_projection, str)
            or not isinstance(projection_map, Mapping)
            or source_projection not in projection_map
        ):
            raise ConnectorError(
                f"Capability {capability} has an invalid projection route for {key}"
            )
        static_arguments = route.get("observer_arguments", {})
        if not isinstance(static_arguments, Mapping):
            raise ConnectorError(
                f"Capability {capability} observer arguments are invalid"
            )
        observer_arguments: dict[str, Any] = {
            str(name): value for name, value in static_arguments.items()
        }
        for argument in oracle.get("arguments", []):
            if not isinstance(argument, Mapping):
                raise ConnectorError(
                    f"Capability {capability} observer argument is invalid"
                )
            name = argument.get("name")
            if not isinstance(name, str) or not name or name in observer_arguments:
                raise ConnectorError(
                    f"Capability {capability} observer argument is invalid"
                )
            observer_arguments[name] = parse_typed_value(
                {
                    "value_type": argument.get("value_type"),
                    "value": argument.get("value"),
                }
            )
        result.append(
            {
                "checkpoint_id": checkpoint_id,
                "observer": str(route["observer"]),
                "arguments": observer_arguments,
                "source_projection": source_projection,
                "connector_projection": str(projection_map[source_projection]),
            }
        )
    return result


def _history_step_count(intent: Mapping[str, Any]) -> int:
    arguments = materialized_arguments(intent)
    count = arguments.get("count")
    if count is None:
        try:
            capability = _resolve_catalog_capability(intent)
        except ConnectorError:
            count = 1
        else:
            count = LibreOfficeUNOConnector.capability_catalog[capability].get(
                "history_step_count", 1
            )
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ConnectorError("history action count must be a positive integer")
    return count


def _history_preparation_step_count(intent: Mapping[str, Any]) -> int:
    capability = _resolve_catalog_capability(intent)
    policy = LibreOfficeUNOConnector.capability_catalog[capability].get(
        "history_preparation"
    )
    if policy is None:
        return 0
    if not isinstance(policy, Mapping):
        raise ConnectorError("history preparation policy is invalid")
    argument = policy.get("argument")
    step_count = policy.get("step_count")
    if (
        not isinstance(argument, str)
        or not argument
        or isinstance(step_count, bool)
        or not isinstance(step_count, int)
        or step_count < 1
    ):
        raise ConnectorError("history preparation policy is invalid")
    return step_count if argument in materialized_arguments(intent) else 0


def resolve_contiguous_prior_intents(
    current_case: Mapping[str, Any], cohort_cases: list[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    source_id = current_case.get("source_id")
    order = current_case.get("intent_selection_order")
    if not isinstance(source_id, str) or not source_id:
        raise ConnectorError("history replay requires a source id")
    if not isinstance(order, int) or order < 1:
        raise ConnectorError("history replay requires a positive intent order")
    preceding = sorted(
        (
            case
            for case in cohort_cases
            if case.get("source_id") == source_id
            and isinstance(case.get("intent_selection_order"), int)
            and case["intent_selection_order"] < order
        ),
        key=lambda case: case["intent_selection_order"],
    )
    if [case["intent_selection_order"] for case in preceding] != list(
        range(1, order)
    ):
        raise ConnectorError(
            "history replay has a non-contiguous semantic history prefix"
        )
    intents = []
    for case in preceding:
        prior = case.get("intent")
        if not isinstance(prior, Mapping):
            raise ConnectorError("history replay contains an invalid prior intent")
        intents.append(prior)
    return intents


def resolve_history_replay_intents(
    current_case: Mapping[str, Any],
    cohort_cases: list[Mapping[str, Any]],
    *,
    app_id: str = WRITER_APP,
) -> list[Mapping[str, Any]]:
    intent = current_case.get("intent")
    if not isinstance(intent, Mapping):
        raise ConnectorError("history replay requires a semantic intent")
    capability = _resolve_catalog_capability(intent, app_id=app_id)
    catalog = capability_catalog_for_app(app_id)
    if not (
        app_id == WRITER_APP and capability == "writer.history.undo"
    ) and catalog[capability].get("history_policy") != "contiguous_prior_intents":
        raise ConnectorError("history replay requires a declared history policy")
    order = current_case.get("intent_selection_order")
    if not isinstance(order, int) or order < 2:
        raise ConnectorError("history intent has no preceding semantic action")
    preceding = resolve_contiguous_prior_intents(current_case, cohort_cases)

    if app_id != WRITER_APP:
        return preceding

    stack: list[str] = []
    redo_stack: list[str] = []
    replay: list[Mapping[str, Any]] = []
    for prior in preceding:
        replay.append(prior)
        count = _history_step_count(prior)
        if intent_routes_to_capability(prior, "writer.history.undo"):
            preparation_count = _history_preparation_step_count(prior)
            stack.extend(
                [f"{prior.get('intent_id')}:preparation"] * preparation_count
            )
            if count > len(stack):
                raise ConnectorError("prior Undo exceeds reconstructed history")
            moved = stack[-count:]
            del stack[-count:]
            redo_stack.extend(moved)
        elif intent_routes_to_capability(prior, "writer.history.redo"):
            if count > len(redo_stack):
                raise ConnectorError("prior Redo exceeds reconstructed history")
            moved = redo_stack[-count:]
            del redo_stack[-count:]
            stack.extend(moved)
        else:
            stack.extend([str(prior.get("intent_id"))] * count)
            redo_stack.clear()

    if capability == "writer.history.undo":
        undo_count = _history_step_count(intent)
        preparation_count = _history_preparation_step_count(intent)
        prior_undo_count = undo_count - preparation_count
        if prior_undo_count < 0 or prior_undo_count > len(stack):
            raise ConnectorError("Undo has no matching preceding action")
        targets = stack[-prior_undo_count:] if prior_undo_count else []
        if len(set(targets)) != 1:
            raise ConnectorError("Undo does not have one unique preceding action")
    elif capability == "writer.history.redo":
        redo_count = _history_step_count(intent)
        if redo_count > len(redo_stack):
            raise ConnectorError("Redo has no matching preceding Undo")
    return replay


def inherit_stateful_intent_arguments(
    intent: Mapping[str, Any], prior_intents: list[Mapping[str, Any]]
) -> dict[str, Any]:
    result = deepcopy(dict(intent))
    try:
        capability = _resolve_catalog_capability(intent)
    except ConnectorError:
        return result
    policy = LibreOfficeUNOConnector.capability_catalog[capability].get(
        "inherited_intent_arguments", {}
    )
    if not isinstance(policy, Mapping):
        raise ConnectorError(
            f"Capability {capability} has invalid inherited intent arguments"
        )
    bound_arguments = result.setdefault("bound_arguments", [])
    if not isinstance(bound_arguments, list):
        raise ConnectorError("Semantic Intent bound arguments must be a list")
    existing = {
        item.get("name")
        for item in bound_arguments
        if isinstance(item, Mapping)
    }
    inherited_action_ids: list[str] = []
    inherited_actions: list[dict[str, Any]] = []
    for target_name, source_names in policy.items():
        if target_name in existing:
            continue
        if (
            not isinstance(target_name, str)
            or not target_name
            or not isinstance(source_names, list)
            or not source_names
            or not all(isinstance(name, str) and name for name in source_names)
        ):
            raise ConnectorError(
                f"Capability {capability} has invalid inherited argument policy"
            )
        match = None
        source_intent = None
        for prior in reversed(prior_intents):
            candidates = [
                item
                for item in prior.get("bound_arguments", [])
                if isinstance(item, Mapping) and item.get("name") in source_names
            ]
            if candidates:
                match = candidates[-1]
                source_intent = prior
                break
        if match is None or source_intent is None:
            continue
        inherited = deepcopy(dict(match))
        inherited["name"] = target_name
        bound_arguments.append(inherited)
        existing.add(target_name)
        action_id = inherited.get("source_action_id")
        if isinstance(action_id, str) and action_id:
            inherited_action_ids.append(action_id)
            for action in source_intent.get("source_actions", []):
                if (
                    isinstance(action, Mapping)
                    and action.get("action_id") == action_id
                ):
                    inherited_actions.append(deepcopy(dict(action)))
                    break
    if inherited_action_ids:
        result["inherited_source_action_ids"] = inherited_action_ids
        result["inherited_source_actions"] = inherited_actions
    return result


def route_cohort_semantic_intent(
    current_case: Mapping[str, Any],
    cohort_cases: list[Mapping[str, Any]],
    *,
    app_id: str,
    backend: str = SAME_APP_BACKEND,
) -> dict[str, Any]:
    intent = current_case.get("intent")
    if not isinstance(intent, Mapping):
        raise ConnectorError("cohort case contains no semantic intent")
    capability = _resolve_catalog_capability(intent, app_id=app_id)
    history_policy = capability_catalog_for_app(app_id)[capability].get(
        "history_policy"
    )
    is_writer_undo = app_id == WRITER_APP and capability == "writer.history.undo"
    history = None
    if history_policy == "contiguous_prior_intents" or is_writer_undo:
        order = current_case.get("intent_selection_order")
        if (
            history_policy == "contiguous_prior_intents"
            and not is_writer_undo
            and order == 1
        ):
            history = []
        else:
            history = resolve_history_replay_intents(
                current_case, cohort_cases, app_id=app_id
            )
    return route_semantic_intent(
        intent,
        backend=backend,
        app_id=app_id,
        history_replay_intents=history,
    )


def index_semantic_cohort(
    rows: list[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    counts: dict[str, int] = {}
    cases = []
    by_identity = {}
    for row in rows:
        source_id = str(row.get("source_id", ""))
        intent_id = str(row.get("intent_id", ""))
        intent = row.get("intent")
        if not source_id or not intent_id or not isinstance(intent, Mapping):
            raise ConnectorError("semantic cohort row is incomplete")
        counts[source_id] = counts.get(source_id, 0) + 1
        case = {
            "source_id": source_id,
            "intent_id": intent_id,
            "intent_selection_order": counts[source_id],
            "intent": intent,
        }
        cases.append(case)
        by_identity[(source_id, intent_id)] = case
    return cases, by_identity


def route_semantic_intent(
    intent: Mapping[str, Any],
    *,
    backend: str = SAME_APP_BACKEND,
    app_id: str = WRITER_APP,
    history_replay_intents: list[Mapping[str, Any]] | None = None,
    _history_member: bool = False,
) -> dict[str, Any]:
    proposed_capability = intent.get("capability")
    if backend != SAME_APP_BACKEND:
        raise ConnectorError(f"Unsupported same-app backend: {backend}")
    catalog = capability_catalog_for_app(app_id)
    if app_id != WRITER_APP:
        request = _route_registered_module_intent(
            intent,
            app_id=app_id,
            backend=backend,
            catalog=catalog,
        )
        capability = str(request["capability"])
        history_policy = catalog[capability].get("history_policy")
        if history_policy is not None and history_policy != "contiguous_prior_intents":
            raise ConnectorError(
                f"Capability {capability} has an invalid history policy"
            )
        if not _history_member and history_policy is not None:
            if history_replay_intents is None:
                raise ConnectorError(
                    f"Capability {capability} requires semantic history replay"
                )
            replay_requests = [
                route_semantic_intent(
                    prior,
                    backend=backend,
                    app_id=app_id,
                    history_replay_intents=[],
                    _history_member=True,
                )
                for prior in history_replay_intents
            ]
            if replay_requests:
                request["history_replay"] = replay_requests
                request["history_replay_start_intent_id"] = history_replay_intents[
                    0
                ].get("intent_id")
        return request
    capability = _resolve_catalog_capability(intent, app_id=app_id)
    arguments = _map_intent_arguments(
        capability, materialized_arguments(intent)
    )
    if capability == "writer.table.convert_selected_text":
        arguments = _normalize_writer_text_to_table_arguments(arguments)
    arguments = _bind_explicit_history_sequence(intent, capability, arguments)
    arguments = _bind_source_action_count(intent, capability, arguments)
    if capability == "writer.find_replace.replace_all":
        arguments = _normalize_replace_all_scope(intent, arguments)
    if (
        capability == "writer.paragraph.adjust_format"
        and proposed_capability
        in {"writer.paragraph.indent.adjust", "writer.paragraph.spacing.adjust"}
    ):
        arguments = _normalize_paragraph_metric_alias_arguments(arguments)
    if capability in {
        "writer.table.column.delete",
        "writer.table.column.insert",
        "writer.table.row.insert",
    }:
        arguments = _normalize_table_structure_arguments(intent, arguments)
    alias_defaults = catalog[capability].get(
        "capability_alias_argument_defaults", {}
    )
    if proposed_capability != capability and isinstance(alias_defaults, Mapping):
        for name, value in alias_defaults.get(proposed_capability, {}).items():
            if name in arguments and arguments[name] != value:
                raise ConnectorError(
                    f"Capability alias {proposed_capability} conflicts on {name}"
                )
            arguments[name] = value
    operation_argument = catalog[capability].get("intent_operation_argument")
    if operation_argument is not None:
        if not isinstance(operation_argument, str) or not operation_argument:
            raise ConnectorError(
                f"Capability {capability} has an invalid intent operation binding"
            )
        operation = intent.get("operation")
        if not isinstance(operation, str) or not operation:
            raise ConnectorError(
                f"Capability {capability} requires a semantic operation"
            )
        arguments[operation_argument] = operation
    arguments = _bind_checkpoint_target_arguments(
        intent,
        capability=capability,
        arguments=arguments,
    )
    required = catalog[capability]["arguments"]
    defaults = dict(catalog[capability].get("argument_defaults", {}))
    optional = set(catalog[capability].get("optional_arguments", []))
    allowed = set(required) | set(defaults) | optional
    if not set(required).issubset(arguments) or not set(arguments).issubset(allowed):
        raise ConnectorError(
            f"Capability {capability} requires arguments {required} "
            f"and permits optional arguments {sorted(set(defaults) | optional)}"
        )
    arguments = {**defaults, **arguments}
    observer_arguments = dict(
        catalog[capability].get("observer_arguments", arguments)
    )
    checkpoint_bundle = _checkpoint_observer_bundle(
        intent, capability=capability
    )
    checkpoint_route = (
        None
        if checkpoint_bundle is not None
        else _checkpoint_observer_route(intent, capability=capability)
    )
    if (
        checkpoint_bundle is None
        and checkpoint_route is None
        and catalog[capability].get("observer_arguments_from_checkpoint") is True
    ):
        observer_arguments = _checkpoint_observer_arguments(
            intent, observer=str(catalog[capability]["semantic_observer"])
        )
    semantic_projection_map = None
    if checkpoint_route is not None:
        observer, observer_arguments, semantic_projection_map = checkpoint_route
    elif checkpoint_bundle is not None:
        observer = "writer.checkpoint.bundle"
        observer_arguments = {"routes": checkpoint_bundle}
        semantic_projection_map = {}
    else:
        observer = catalog[capability]["observer"]
    checkpoint_argument_bindings = catalog[capability].get(
        "checkpoint_observer_argument_map", {}
    )
    if not isinstance(checkpoint_argument_bindings, Mapping):
        raise ConnectorError(
            f"Capability {capability} has invalid checkpoint observer bindings"
        )
    if checkpoint_bundle is not None:
        for route in checkpoint_bundle:
            bindings = checkpoint_argument_bindings.get(route["observer"], {})
            if not isinstance(bindings, Mapping):
                raise ConnectorError(
                    f"Capability {capability} has invalid checkpoint observer bindings"
                )
            for observer_name, argument_name in bindings.items():
                if observer_name not in route["arguments"] and argument_name in arguments:
                    route["arguments"][str(observer_name)] = arguments[argument_name]
    elif checkpoint_route is not None:
        bindings = checkpoint_argument_bindings.get(observer, {})
        if not isinstance(bindings, Mapping):
            raise ConnectorError(
                f"Capability {capability} has invalid checkpoint observer bindings"
            )
        for observer_name, argument_name in bindings.items():
            if observer_name not in observer_arguments and argument_name in arguments:
                observer_arguments[str(observer_name)] = arguments[argument_name]
    observer_argument_map = catalog[capability].get(
        "observer_argument_map"
    )
    if observer_argument_map is not None and checkpoint_bundle is None:
        if not isinstance(observer_argument_map, Mapping):
            raise ConnectorError(
                f"Capability {capability} has an invalid observer argument map"
            )
        observer_arguments = {}
        for observer_name, binding in observer_argument_map.items():
            if isinstance(binding, str):
                if binding not in arguments:
                    raise ConnectorError(
                        f"observer argument binding is missing: {binding}"
                    )
                observer_arguments[observer_name] = arguments[binding]
            elif (
                isinstance(binding, Mapping)
                and set(binding) == {"keys_of"}
                and binding["keys_of"] in arguments
                and isinstance(arguments[binding["keys_of"]], Mapping)
            ):
                observer_arguments[observer_name] = list(
                    arguments[binding["keys_of"]]
                )
            else:
                raise ConnectorError(
                    f"unsupported observer argument binding: {binding!r}"
                )
    request = {
        "schema_version": 1,
        "backend": backend,
        "intent_id": intent.get("intent_id"),
        "capability": capability,
        "command": catalog[capability]["command"],
        "arguments": arguments,
        "observer": observer,
        "observer_arguments": (
            {}
            if catalog[capability].get("verification_mode")
            == OPERATION_RESULT_VERIFICATION
            else observer_arguments
        ),
    }
    if app_id != WRITER_APP:
        request["schema_version"] = 2
        request["app"] = app_id
    identity_operations = catalog[capability].get("identity_operations", [])
    if identity_operations:
        if not isinstance(identity_operations, list) or not all(
            isinstance(item, str) and item for item in identity_operations
        ):
            raise ConnectorError(
                f"Capability {capability} has invalid identity operations"
            )
        operation_argument = catalog[capability].get(
            "intent_operation_argument"
        )
        if not isinstance(operation_argument, str):
            raise ConnectorError(
                f"Capability {capability} identity operations require an "
                "intent operation argument"
            )
        if arguments.get(operation_argument) in identity_operations:
            request["execution_mode"] = IDENTITY_ZERO_ACTION_MODE
            request["command"] = None
    identity_argument_values = catalog[capability].get(
        "identity_argument_values", {}
    )
    if not isinstance(identity_argument_values, Mapping):
        raise ConnectorError(
            f"Capability {capability} has invalid identity argument values"
        )
    for argument, values in identity_argument_values.items():
        if (
            not isinstance(argument, str)
            or not isinstance(values, list)
            or not values
        ):
            raise ConnectorError(
                f"Capability {capability} has invalid identity argument values"
            )
        if arguments.get(argument) in values:
            request["execution_mode"] = IDENTITY_ZERO_ACTION_MODE
            request["command"] = None
    if (
        catalog[capability].get("verification_mode")
        == OPERATION_RESULT_VERIFICATION
    ):
        request["verification_mode"] = OPERATION_RESULT_VERIFICATION
    if semantic_projection_map is not None:
        request["semantic_projection_map"] = semantic_projection_map
    seed_policy = catalog[capability].get("seed_policy")
    if seed_policy is not None:
        if seed_policy != "original_fixture":
            raise ConnectorError(
                f"Capability {capability} has an invalid seed policy"
            )
        request["seed_policy"] = seed_policy
    if checkpoint_bundle is not None:
        request["checkpoint_observer_bundle"] = True
    history_policy = catalog[capability].get("history_policy")
    if history_policy is not None and history_policy != "contiguous_prior_intents":
        raise ConnectorError(
            f"Capability {capability} has an invalid history policy"
        )
    if not _history_member and (
        capability == "writer.history.undo" or history_policy is not None
    ):
        if history_replay_intents is None:
            if capability == "writer.history.undo":
                raise ConnectorError(
                    f"Capability {capability} requires semantic history resolution"
                )
            history_replay_intents = []
        if capability == "writer.history.undo" and not history_replay_intents:
            raise ConnectorError("writer.history.undo requires semantic history replay")
        replay_requests = [
            route_semantic_intent(
                prior,
                backend=backend,
                app_id=app_id,
                history_replay_intents=[],
                _history_member=True,
            )
            for prior in history_replay_intents
        ]
        if replay_requests:
            request["history_replay"] = replay_requests
            request["history_replay_start_intent_id"] = history_replay_intents[
                0
            ].get("intent_id")
            note_types = {
                replay.get("arguments", {}).get("note_type")
                for replay in replay_requests
                if replay.get("arguments", {}).get("note_type")
                in {"footnote", "endnote"}
            }
            if len(note_types) == 1:
                note_type = next(iter(note_types))
                if (
                    request.get("observer") == "writer.document.note_state"
                    and "note_type" not in request["observer_arguments"]
                    and "collection" not in request["observer_arguments"]
                ):
                    request["observer_arguments"]["note_type"] = note_type
                if request.get("observer") == "writer.checkpoint.bundle":
                    for route in request["observer_arguments"]["routes"]:
                        if (
                            route.get("observer")
                            == "writer.document.note_state"
                            and "note_type" not in route["arguments"]
                            and "collection" not in route["arguments"]
                        ):
                            route["arguments"]["note_type"] = note_type
    return request


def route_identity_intent(
    intent: Mapping[str, Any], *, app_id: str = WRITER_APP
) -> dict[str, Any]:
    checkpoints = intent.get("source_checkpoints")
    if not isinstance(checkpoints, list) or len(checkpoints) != 1:
        raise ConnectorError(
            "identity routing currently requires exactly one source checkpoint"
        )
    oracle = checkpoints[0].get("oracle")
    if not isinstance(oracle, Mapping):
        raise ConnectorError("identity checkpoint has no observation contract")
    key = (oracle.get("observer"), oracle.get("projection"))
    capability = identity_observer_catalog_for_app(app_id).get(key)
    if capability is None:
        raise ConnectorError(
            f"identity observation is not registered for {key!r}"
        )
    catalog = capability_catalog_for_app(app_id)[capability]
    request = {
        "schema_version": 1,
        "backend": SAME_APP_BACKEND,
        "intent_id": intent.get("intent_id"),
        "execution_mode": IDENTITY_ZERO_ACTION_MODE,
        "capability": capability,
        "command": None,
        "arguments": {},
        "observer": catalog["observer"],
        "observer_arguments": {},
    }
    if app_id != WRITER_APP:
        request["schema_version"] = 2
        request["app"] = app_id
    return request


def _evaluate_effect_constraints(
    request: Mapping[str, Any],
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    capability = request.get("capability")
    app_id = str(request.get("app", WRITER_APP))
    record = capability_catalog_for_app(app_id).get(capability, {})
    constraints = record.get("effect_constraints")
    if constraints is None:
        return None
    if not isinstance(constraints, list) or not constraints:
        raise ConnectorError(f"Capability {capability} effect constraints are invalid")
    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        raise ConnectorError(
            f"Capability {capability} effect constraints require state observations"
        )
    before_details = before.get("details")
    after_details = after.get("details")
    if not isinstance(before_details, Mapping) or not isinstance(
        after_details, Mapping
    ):
        raise ConnectorError(
            f"Capability {capability} effect observations are invalid"
        )
    checks = []

    def effect_value(details: Mapping[str, Any], field: str) -> Any:
        if field in details:
            return details[field]
        checkpoint_states = details.get("checkpoint_states")
        if not isinstance(checkpoint_states, Mapping):
            return None
        matches = [
            state[field]
            for state in checkpoint_states.values()
            if isinstance(state, Mapping) and field in state
        ]
        if len(matches) > 1:
            raise ConnectorError(
                f"Capability {capability} effect field {field} is ambiguous "
                "across checkpoint states"
            )
        return matches[0] if matches else None

    for constraint in constraints:
        if not isinstance(constraint, Mapping):
            raise ConnectorError(
                f"Capability {capability} effect constraint is invalid"
            )
        field = constraint.get("field")
        operator = constraint.get("operator")
        if not isinstance(field, str) or not field:
            raise ConnectorError(
                f"Capability {capability} effect constraint is unsupported"
            )
        before_value = effect_value(before_details, field)
        after_value = effect_value(after_details, field)
        if operator == "decrease_by":
            value = constraint.get("value")
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 1
            ):
                raise ConnectorError(
                    f"Capability {capability} effect constraint is unsupported"
                )
            passed = (
                not isinstance(before_value, bool)
                and isinstance(before_value, int)
                and not isinstance(after_value, bool)
                and isinstance(after_value, int)
                and before_value - after_value == value
            )
            evidence = {"value": value}
        elif operator == "increase_by":
            value = constraint.get("value")
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 1
            ):
                raise ConnectorError(
                    f"Capability {capability} effect constraint is unsupported"
                )
            passed = (
                not isinstance(before_value, bool)
                and isinstance(before_value, int)
                and not isinstance(after_value, bool)
                and isinstance(after_value, int)
                and after_value - before_value == value
            )
            evidence = {"value": value}
        elif operator == "equals_argument":
            argument = constraint.get("argument")
            if (
                not isinstance(argument, str)
                or not argument
                or argument not in request.get("arguments", {})
            ):
                raise ConnectorError(
                    f"Capability {capability} effect constraint is unsupported"
                )
            expected = request["arguments"][argument]
            passed = after_value == expected
            evidence = {"argument": argument, "expected": expected}
        else:
            raise ConnectorError(
                f"Capability {capability} effect constraint is unsupported"
            )
        checks.append(
            {
                "field": field,
                "operator": operator,
                **evidence,
                "before": before_value,
                "after": after_value,
                "passed": passed,
            }
        )
    return {"passed": all(check["passed"] for check in checks), "checks": checks}


def execute_request(
    connector: AppConnector,
    request: Mapping[str, Any],
    *,
    seed: Mapping[str, Any] | None = None,
    export_path: Path | None = None,
) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    try:
        connector_app = getattr(connector, "app_id", None)
        request_app = request.get("app")
        if request_app is None:
            if connector_app not in (None, WRITER_APP):
                raise ConnectorError(
                    "legacy request without app identity is Writer-only"
                )
        elif request_app != connector_app:
            raise ConnectorError(
                f"request app {request_app} does not match connector app "
                f"{connector_app}"
            )
        steps.append(connector.launch().to_dict())
        steps.append(connector.connect().to_dict())
        steps.append(connector.reset(seed).to_dict())
        history_replay = request.get("history_replay", [])
        if not isinstance(history_replay, list):
            raise ConnectorError("history_replay must be a list")
        verification_mode = request.get(
            "verification_mode", STATE_TRANSITION_VERIFICATION
        )
        history_seed_observation = None
        if history_replay and verification_mode == STATE_TRANSITION_VERIFICATION:
            history_seed_observation = connector.observe(
                str(request["observer"]), request.get("observer_arguments", {})
            ).to_dict()
        replay_results = []
        undo_manager = None
        if history_replay and getattr(connector, "app_id", WRITER_APP) != WRITER_APP:
            document = getattr(connector, "document", None)
            get_undo_manager = getattr(document, "getUndoManager", None)
            if callable(get_undo_manager):
                undo_manager = get_undo_manager()
        for replay_request in history_replay:
            if not isinstance(replay_request, Mapping):
                raise ConnectorError("history_replay request must be an object")
            if replay_request.get("history_replay"):
                raise ConnectorError("nested history replay is not supported")
            if replay_request.get("backend") != request.get("backend"):
                raise ConnectorError("history replay backend changed")
            replay_mode = replay_request.get(
                "execution_mode", EXECUTED_COMMAND_MODE
            )
            if replay_mode == IDENTITY_ZERO_ACTION_MODE:
                replay_results.append(
                    {
                        "operation": "execute",
                        "passed": True,
                        "details": {
                            "execution_mode": IDENTITY_ZERO_ACTION_MODE,
                            "actions_executed": 0,
                        },
                    }
                )
            elif replay_mode == EXECUTED_COMMAND_MODE:
                replay_capability = str(replay_request["capability"])
                replay_catalog = capability_catalog_for_app(
                    str(replay_request.get("app", WRITER_APP))
                )
                group_as_one_action = (
                    undo_manager is not None
                    and replay_catalog[replay_capability].get("history_policy")
                    is None
                )
                if group_as_one_action:
                    undo_manager.enterUndoContext(
                        "GUI-CLI semantic replay: "
                        + str(replay_request.get("intent_id", replay_capability))
                    )
                try:
                    replay_results.append(
                        connector.execute(
                            replay_capability,
                            replay_request.get("arguments", {}),
                        ).to_dict()
                    )
                finally:
                    if group_as_one_action:
                        undo_manager.leaveUndoContext()
            else:
                raise ConnectorError(
                    f"unsupported history replay execution_mode: {replay_mode}"
                )
        if verification_mode == OPERATION_RESULT_VERIFICATION:
            if (
                request.get("observer") is not None
                or request.get("observer_arguments") not in ({}, None)
            ):
                raise ConnectorError(
                    "operation_result verification must not configure a state observer"
                )
            before = None
        elif verification_mode == STATE_TRANSITION_VERIFICATION:
            before = connector.observe(
                str(request["observer"]), request.get("observer_arguments", {})
            ).to_dict()
        else:
            raise ConnectorError(
                f"unsupported verification_mode: {verification_mode}"
            )
        execution_mode = request.get("execution_mode", EXECUTED_COMMAND_MODE)
        if execution_mode == IDENTITY_ZERO_ACTION_MODE:
            command = {
                "operation": "execute",
                "passed": True,
                "details": {
                    "execution_mode": IDENTITY_ZERO_ACTION_MODE,
                    "actions_executed": 0,
                },
            }
        elif execution_mode == EXECUTED_COMMAND_MODE:
            command = connector.execute(
                str(request["capability"]), request.get("arguments", {})
            ).to_dict()
        else:
            raise ConnectorError(
                f"unsupported connector execution_mode: {execution_mode}"
            )
        if verification_mode == OPERATION_RESULT_VERIFICATION:
            after = None
        else:
            after = connector.observe(
                str(request["observer"]), request.get("observer_arguments", {})
            ).to_dict()
        effect_validation = _evaluate_effect_constraints(request, before, after)
        if export_path is not None:
            steps.append(connector.export_artifact(export_path).to_dict())
        persisted = None
        if request.get("verify_persistence") is True:
            if export_path is None:
                raise ConnectorError(
                    "persistence verification requires an exported artifact"
                )
            steps.append(connector.teardown().to_dict())
            steps.append(
                connector.reset({"artifact_path": str(export_path)}).to_dict()
            )
            persisted = connector.observe(
                str(request["observer"]), request.get("observer_arguments", {})
            ).to_dict()
        passed = command["passed"] and (
            verification_mode == OPERATION_RESULT_VERIFICATION
            or (
                before is not None
                and before["passed"]
                and after is not None
                and after["passed"]
                and (persisted is None or persisted["passed"])
            )
        ) and (effect_validation is None or effect_validation["passed"])
        return {
            "schema_version": 1,
            "backend": request.get("backend", connector.backend),
            "passed": bool(passed),
            "request": dict(request),
            "history_replay_results": replay_results,
            "history_seed_observation": history_seed_observation,
            "pre_observation": before,
            "command_result": command,
            "post_observation": after,
            "effect_validation": effect_validation,
            "persisted_observation": persisted,
            "steps": steps,
        }
    except Exception as error:
        return {
            "schema_version": 1,
            "backend": request.get("backend", connector.backend),
            "passed": False,
            "request": dict(request),
            "error": f"{type(error).__name__}: {error}",
            "steps": steps,
        }
    finally:
        try:
            connector.teardown()
        except Exception:
            pass


__all__ = [
    "EXECUTED_COMMAND_MODE",
    "IDENTITY_ZERO_ACTION_MODE",
    "OPERATION_RESULT_VERIFICATION",
    "STATE_TRANSITION_VERIFICATION",
    "execute_request",
    "materialized_arguments",
    "resolve_contiguous_prior_intents",
    "inherit_stateful_intent_arguments",
    "intent_routes_to_capability",
    "route_identity_intent",
    "route_semantic_intent",
    "resolve_history_replay_intents",
    "route_cohort_semantic_intent",
    "index_semantic_cohort",
]
