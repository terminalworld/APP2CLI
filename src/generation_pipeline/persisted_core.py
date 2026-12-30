from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
from typing import Any, Mapping

from generation_pipeline.app_connectors import ConnectorError
from generation_pipeline.gui_observer_contract import observer_channel_requires_transient_ui


def _source_argument(action: Mapping[str, Any], name: str) -> Any:
    values = [
        item.get("value")
        for item in action.get("arguments", [])
        if isinstance(item, Mapping) and item.get("name") == name
    ]
    if len(values) != 1:
        return None
    return values[0]


def _bound_value(record: Any) -> Any:
    if not isinstance(record, Mapping):
        return None
    value = record.get("value")
    if record.get("value_type") == "integer" and isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return value
    return value


def _source_bound_checkpoint_cells(
    checkpoint: Mapping[str, Any], task_spec: Mapping[str, Any] | None
) -> list[str]:
    if not isinstance(task_spec, Mapping):
        return []
    source_test = task_spec.get("source_test")
    if not isinstance(source_test, str) or not source_test:
        return []
    source_path = Path(source_test.split("#", 1)[0])
    if not source_path.is_file():
        return []
    source = source_path.read_text(encoding="utf-8")
    by_variable: dict[str, set[str]] = {}
    for variable, cell_name in re.findall(
        r"\b([A-Za-z_]\w*)\s*=\s*[^\n]*?getCellByName\([\"']"
        r"([A-Z]+[1-9][0-9]*)[\"']\)",
        source,
    ):
        by_variable.setdefault(variable, set()).add(cell_name)
    aliases = re.findall(
        r"\b([A-Za-z_]\w*)\s*=\s*([A-Za-z_]\w*)\.getString\(\)",
        source,
    )
    for _ in range(len(aliases) + 1):
        changed = False
        for target, origin in aliases:
            origin_names = by_variable.get(origin)
            if not origin_names:
                continue
            before = set(by_variable.get(target, set()))
            by_variable.setdefault(target, set()).update(origin_names)
            changed = changed or before != by_variable[target]
        if not changed:
            break
    assertion = str(checkpoint.get("source_assertion", ""))
    names = {
        next(iter(by_variable[variable]))
        for variable in re.findall(r"\b[A-Za-z_]\w*\b", assertion)
        if variable in by_variable and len(by_variable[variable]) == 1
    }
    return sorted(names)


def _normalize_source_semantic_capability(intent: dict[str, Any]) -> None:
    actions = [
        item for item in intent.get("source_actions", []) if isinstance(item, Mapping)
    ]
    background_activations = [
        item
        for item in actions
        if item.get("capability") == "writer.page_style.background_color.activate"
        and _source_argument(item, "control") == "btncolor"
    ]
    applies = [
        item
        for item in actions
        if item.get("capability") == "writer.page_style.settings.apply"
    ]
    if (
        intent.get("capability") == "writer.page_style.settings.apply"
        and len(background_activations) == 1
        and len(applies) == 1
    ):
        intent["capability"] = "writer.page_style.background.default_solid.set"
        intent["operation"] = "set_default_solid_background"

    if intent.get("capability") == "writer.qr_code.insert":
        values = {
            item.get("name"): item
            for item in intent.get("bound_arguments", [])
            if isinstance(item, Mapping)
        }
        payload = values.get("payload")
        level = _bound_value(values.get("error_correction_level"))
        up = _bound_value(values.get("border_increase_steps"))
        down = _bound_value(values.get("border_decrease_steps"))
        if (
            not isinstance(payload, Mapping)
            or level != "low"
            or isinstance(up, bool)
            or not isinstance(up, int)
            or isinstance(down, bool)
            or not isinstance(down, int)
        ):
            raise ConnectorError("QR intent has incomplete source-bound configuration")
        border = 1 + up - down
        if border < 0:
            raise ConnectorError("QR border adjustments produce a negative value")
        intent["capability"] = "writer.barcode.insert"
        intent["operation"] = "insert_qr_code"
        intent["argument_bindings"] = [
            item
            for item in intent.get("argument_bindings", [])
            if item.get("parameter_name") == "payload"
        ]
        intent["bound_arguments"] = [
            deepcopy(dict(payload)),
            {
                "name": "type",
                "value": "QR Code",
                "value_type": "string",
                "binding_origin": "official_qrcode_ui_default",
            },
            {
                "name": "error_correction",
                "value": "1",
                "value_type": "integer",
                "binding_origin": "official_barcode_error_correction_low",
            },
            {
                "name": "border",
                "value": str(border),
                "value_type": "integer",
                "binding_origin": "official_qrcode_margin_default_plus_source_steps",
            },
        ]

    if intent.get("capability") == "writer.field_dialog.confirm":
        values = {
            item.get("name"): item
            for item in intent.get("bound_arguments", [])
            if isinstance(item, Mapping)
        }
        if _bound_value(values.get("field_type")) == "Set variable":
            name = values.get("name")
            value = values.get("value")
            if not isinstance(name, Mapping) or not isinstance(value, Mapping):
                raise ConnectorError("Set variable field lacks source-bound name/value")
            intent["capability"] = "writer.field.set_variable.insert"
            intent["operation"] = "insert_set_variable_field"
            intent["argument_bindings"] = [
                item
                for item in intent.get("argument_bindings", [])
                if item.get("parameter_name") in {"name", "value"}
            ]
            intent["bound_arguments"] = [deepcopy(dict(name)), deepcopy(dict(value))]
        elif (
            _bound_value(values.get("field_type")) == "Statistics"
            and _bound_value(values.get("item_index")) == 7
        ):
            intent["capability"] = "writer.field.statistics.page_count.insert"
            intent["operation"] = "insert_page_count_statistics_field"
            intent["argument_bindings"] = []
            intent["bound_arguments"] = []

    if intent.get("capability") == "writer.bookmark.edit_text":
        values = {
            item.get("name"): item
            for item in intent.get("bound_arguments", [])
            if isinstance(item, Mapping)
        }
        replacement = values.get("replacement_text")
        position = _bound_value(values.get("bookmark_position"))
        commit = values.get("commit")
        if (
            not isinstance(replacement, Mapping)
            or position != 1
            or not isinstance(commit, Mapping)
        ):
            raise ConnectorError("bookmark edit lacks source-bound target/text")
        position_record = deepcopy(dict(values["bookmark_position"]))
        position_record["name"] = "bookmark_index"
        position_record["value"] = "0"
        intent["bound_arguments"] = [
            position_record,
            deepcopy(dict(replacement)),
            deepcopy(dict(commit)),
        ]
        intent["argument_bindings"] = []

    if intent.get("capability") == "writer.classification.paragraph.apply":
        values = {
            item.get("name"): item
            for item in intent.get("bound_arguments", [])
            if isinstance(item, Mapping)
        }
        classification = values.get("classification")
        if not isinstance(classification, Mapping):
            raise ConnectorError("paragraph classification lacks a bound level")
        intellectual_property = values.get("text")
        intent["capability"] = "writer.paragraph_classification.apply_level"
        intent["operation"] = "apply_paragraph_classification"
        intent["bound_arguments"] = [deepcopy(dict(classification))]
        if isinstance(intellectual_property, Mapping):
            ip_record = deepcopy(dict(intellectual_property))
            ip_record["name"] = "intellectual_property_part"
            intent["bound_arguments"].append(ip_record)
        intent["argument_bindings"] = [
            item
            for item in intent.get("argument_bindings", [])
            if item.get("parameter_name") in {"classification", "text"}
        ]
        for item in intent["argument_bindings"]:
            if item.get("parameter_name") == "text":
                item["parameter_name"] = "intellectual_property_part"

    if intent.get("capability") == "writer.table.convert_text":
        values = {
            item.get("name"): item
            for item in intent.get("bound_arguments", [])
            if isinstance(item, Mapping)
        }
        text = values.get("text")
        delimiter = _bound_value(values.get("delimiter"))
        start = _bound_value(values.get("start_offset"))
        end = _bound_value(values.get("end_offset"))
        delimiter_value = {"semicolon": ";", "colon": ":"}.get(delimiter)
        if (
            not isinstance(text, Mapping)
            or delimiter_value is None
            or start != 0
            or end != len(str(_bound_value(text)))
        ):
            raise ConnectorError("text-to-table source range is incomplete")
        intent["capability"] = "writer.table.convert_selected_text"
        intent["operation"] = "convert_text_to_table"
        intent["argument_bindings"] = []
        intent["bound_arguments"] = [
            {
                "name": "delimiter",
                "value": delimiter_value,
                "value_type": "string",
                "binding_origin": "source_delimiter_name",
            },
            {
                "name": "first_row_as_heading",
                "value": "false",
                "value_type": "boolean",
                "binding_origin": "source_default_without_heading_action",
            },
            {
                "name": "source_text",
                "value": str(_bound_value(text)),
                "value_type": "string",
                "binding_origin": "source_inserted_text_precondition",
            },
        ]

    tracked_navigation_capabilities = {
        (
            "writer.change_tracking.reject_current",
            "construct_tracked_text_and_reject_previous_tracked_change",
        ): "writer.tracked_changes.construct_and_reject_previous",
        (
            "writer.change_tracking.accept_current",
            "accept_current_tracked_change",
        ): "writer.tracked_changes.accept_previous_twice",
        (
            "writer.change_tracking.reject_current",
            "reject_current_tracked_change",
        ): "writer.tracked_changes.reject_next",
    }
    mapped = tracked_navigation_capabilities.get(
        (intent.get("capability"), intent.get("operation"))
    )
    if mapped is not None:
        intent["capability"] = mapped
    if (
        intent.get("capability") == "writer.classification.paragraph.select_level"
        and intent.get("operation") == "apply_document_and_paragraph_classification"
    ):
        intent["capability"] = "writer.classification.document_and_paragraph.apply"


def _drop_repetition_ordinals(intent: dict[str, Any]) -> None:
    actions = [
        item for item in intent.get("source_actions", []) if isinstance(item, Mapping)
    ]
    capability = intent.get("capability")
    matching_ids = {
        str(item.get("action_id"))
        for item in actions
        if item.get("capability") == capability
        and isinstance(item.get("action_id"), str)
    }
    if len(matching_ids) < 2:
        return
    bindings = intent.get("argument_bindings", [])
    ordinal_parameters = {
        str(item.get("parameter_name"))
        for item in bindings
        if isinstance(item, Mapping)
        and item.get("source_action_id") in matching_ids
        and item.get("source_argument_name") == "pass"
        and isinstance(item.get("parameter_name"), str)
    }
    if not ordinal_parameters:
        return
    intent["argument_bindings"] = [
        item
        for item in bindings
        if not (
            isinstance(item, Mapping)
            and item.get("parameter_name") in ordinal_parameters
        )
    ]
    intent["bound_arguments"] = [
        item
        for item in intent.get("bound_arguments", [])
        if not (
            isinstance(item, Mapping) and item.get("name") in ordinal_parameters
        )
    ]


def project_persisted_core_intent(
    intent: Mapping[str, Any], *, task_spec: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    result = deepcopy(dict(intent))
    for checkpoint in result.get("source_checkpoints", []):
        oracle = checkpoint.get("oracle", {}) if isinstance(checkpoint, Mapping) else {}
        if (
            oracle.get("observer") == "parse_tables"
            and oracle.get("projection") == "cells"
            and not any(
                isinstance(item, Mapping) and item.get("name") == "cell_names"
                for item in oracle.get("arguments", [])
            )
        ):
            names = re.findall(
                r"getCellByName\([\"']([A-Z]+[1-9][0-9]*)[\"']\)",
                str(checkpoint.get("source_assertion", "")),
            )
            if not names:
                names = _source_bound_checkpoint_cells(checkpoint, task_spec)
            if len(names) == 1:
                oracle.setdefault("arguments", []).append(
                    {
                        "name": "cell_names",
                        "value": json.dumps(names, separators=(",", ":")),
                        "value_type": "json",
                    }
                )
    checkpoints = []
    residuals = []
    for checkpoint in result.get("source_checkpoints", []):
        if not isinstance(checkpoint, Mapping):
            raise ConnectorError("Semantic Intent checkpoint must be an object")
        oracle = checkpoint.get("oracle")
        if not isinstance(oracle, Mapping):
            raise ConnectorError("Semantic Intent checkpoint has no oracle")
        if observer_channel_requires_transient_ui(
            str(oracle.get("observer", "")), str(oracle.get("projection", ""))
        ):
            residuals.append(deepcopy(dict(checkpoint)))
        else:
            checkpoints.append(deepcopy(dict(checkpoint)))
    if not checkpoints:
        raise ConnectorError("intent has no persisted semantic checkpoint")
    kept_ids = {str(item["checkpoint_id"]) for item in checkpoints}
    result["source_checkpoints"] = checkpoints
    result["checkpoint_ids"] = [
        item for item in result.get("checkpoint_ids", []) if item in kept_ids
    ]
    kept_obligations = [
        item
        for item in result.get("source_obligations", [])
        if isinstance(item, Mapping) and item.get("checkpoint_id") in kept_ids
    ]
    result["source_obligations"] = deepcopy(kept_obligations)
    kept_obligation_ids = {
        str(item["obligation_id"])
        for item in kept_obligations
        if isinstance(item.get("obligation_id"), str)
    }
    result["obligation_ids"] = [
        item for item in result.get("obligation_ids", []) if item in kept_obligation_ids
    ]
    result["persisted_core"] = {
        "policy": "observer_projection_session_residual_v1",
        "residual_checkpoint_ids": [
            str(item["checkpoint_id"]) for item in residuals
        ],
        "gui_post_state_reads": 0,
        "checkpoint_expected_reads_for_command": 0,
        "status_output_reads": 0,
        "case_specific_repairs": 0,
    }
    _normalize_source_semantic_capability(result)
    _drop_repetition_ordinals(result)
    if result.get("capability") == "writer.selection.set_background_color":
        actions = (
            task_spec.get("actions", []) if isinstance(task_spec, Mapping) else []
        )
        if not any(
            isinstance(item, Mapping)
            and item.get("capability")
            in {"writer.selection.select_all", "writer.document.select_all"}
            for item in actions
        ):
            raise ConnectorError("background-color selection scope is not source-bound")
        checkpoints = result.get("source_checkpoints", [])
        if len(checkpoints) != 1:
            raise ConnectorError("background-color target is ambiguous")
        oracle_arguments = {
            item.get("name"): item
            for item in checkpoints[0].get("oracle", {}).get("arguments", [])
            if isinstance(item, Mapping)
        }
        table = oracle_arguments.get("table")
        if _bound_value(table) != 0:
            raise ConnectorError("background-color target table is not source-bound")
        color = next(
            (
                item
                for item in result.get("bound_arguments", [])
                if isinstance(item, Mapping) and item.get("name") == "hex_rgb"
            ),
            None,
        )
        if color is None:
            raise ConnectorError("background-color value is not source-bound")
        result["capability"] = "writer.table.background.set_all_cells"
        result["operation"] = "set_all_table_cell_backgrounds"
        result["argument_bindings"] = []
        result["bound_arguments"] = [
            deepcopy(dict(color)),
            {
                "name": "table_index",
                "value": "0",
                "value_type": "integer",
                "binding_origin": "source_select_all_and_checkpoint_target",
            },
        ]
    if (
        result.get("capability") == "clipboard.content.paste"
        and result.get("operation") == "paste_into_current_table"
    ):
        cell_record = next(
            (
                item
                for item in result.get("bound_arguments", [])
                if isinstance(item, Mapping) and item.get("name") == "cells"
            ),
            None,
        )
        if not isinstance(cell_record, Mapping):
            raise ConnectorError("table paste has no source-bound cells")
        raw_cells = _bound_value(cell_record)
        if isinstance(raw_cells, str):
            raw_cells = json.loads(raw_cells)
        if not isinstance(raw_cells, list) or not raw_cells:
            raise ConnectorError("table paste cells must be a non-empty list")
        cells = {}
        for item in raw_cells:
            if (
                not isinstance(item, Mapping)
                or not isinstance(item.get("cell"), str)
                or not isinstance(item.get("text"), str)
            ):
                raise ConnectorError("table paste cell binding is invalid")
            cells[item["cell"]] = item["text"]
        tracking_enabled = any(
            item.get("capability") == "writer.track_changes.set_state"
            and _source_argument(item, "enabled") in {True, "true", "True", 1, "1"}
            for item in result.get("source_actions", [])
            if isinstance(item, Mapping)
        )
        result["capability"] = (
            "writer.table.set_cells_with_tracking"
            if tracking_enabled
            else "writer.table.set_cells"
        )
        result["operation"] = "set_existing_table_cells"
        result["argument_bindings"] = []
        result["bound_arguments"] = [
            {"name": "table_index", "value": "0", "value_type": "integer"},
            {
                "name": "cells",
                "value": json.dumps(cells, ensure_ascii=False, separators=(",", ":")),
                "value_type": "json",
            },
        ]
    if result.get("capability") == "writer.tracked_changes.change.accept":
        names = {
            item.get("name")
            for item in result.get("bound_arguments", [])
            if isinstance(item, Mapping)
        }
        if "change_index" in names:
            result["capability"] = "writer.tracked_changes.column_deletion.accept"
    if result.get("capability") == "writer.tracked_changes.change.reject":
        result["capability"] = "writer.tracked_changes.column_insertion.reject"
    if result.get("capability") == "writer.table.sort":
        actions = [
            item
            for item in result.get("source_actions", [])
            if isinstance(item, Mapping)
        ]
        if not any(
            item.get("capability") == "writer.table.select"
            and item.get("operation_type") == "select_entire_table"
            for item in actions
        ):
            raise ConnectorError("table-sort scope is not source-bound")
        direction = next(
            (
                item
                for item in result.get("bound_arguments", [])
                if isinstance(item, Mapping) and item.get("name") == "direction"
            ),
            None,
        )
        settings = next(
            (
                item
                for item in result.get("bound_arguments", [])
                if isinstance(item, Mapping) and item.get("name") == "settings"
            ),
            None,
        )
        if direction is not None:
            if _bound_value(direction) not in {"ascending", "descending"}:
                raise ConnectorError("table-sort direction is not source-bound")
            result["bound_arguments"] = [deepcopy(dict(direction))]
        elif _bound_value(settings) == "default":
            result["argument_bindings"] = []
            result["bound_arguments"] = []
        else:
            raise ConnectorError("table-sort settings are not source-bound")
        result["capability"] = "writer.table.sort_unique"
    if result.get("capability") == "writer.text.sort":
        actions = [
            item
            for item in result.get("source_actions", [])
            if isinstance(item, Mapping)
        ]
        if not any(
            item.get("capability") == "writer.selection.select_all"
            and item.get("operation_type") == "select_all_text"
            for item in actions
        ):
            raise ConnectorError("text-sort scope is not source-bound")
        source_parts: list[str] = []
        for action in actions:
            if action.get("capability") == "writer.paragraph.insert_text":
                value = _source_argument(action, "text")
                if not isinstance(value, str):
                    raise ConnectorError("text-sort record is not source-bound")
                source_parts.append(value)
            elif action.get("capability") == "writer.paragraph.insert_break":
                source_parts.append("\n")
        source_text = "".join(source_parts)
        values = {
            item.get("name"): item
            for item in result.get("bound_arguments", [])
            if isinstance(item, Mapping)
        }
        direction = _bound_value(values.get("direction"))
        comparison_type = _bound_value(values.get("comparison_type"))
        separator_mode = _bound_value(values.get("separator_mode"))
        separator = _bound_value(values.get("separator"))
        if (
            not source_text
            or direction not in {"ascending", "descending"}
            or comparison_type not in {"alphanumeric", "numerical"}
            or separator_mode != "character"
            or not isinstance(separator, str)
            or len(separator) != 1
        ):
            raise ConnectorError("text-sort configuration is incomplete")
        result["capability"] = "writer.text.sort_source_records"
        result["argument_bindings"] = []
        result["bound_arguments"] = [
            {"name": "source_text", "value": source_text, "value_type": "string"},
            {"name": "direction", "value": direction, "value_type": "string"},
            {
                "name": "comparison_type",
                "value": comparison_type,
                "value_type": "string",
            },
            {"name": "separator", "value": separator, "value_type": "string"},
        ]
    if result.get("capability") in {
        "writer.table.paste_spreadsheet_selection",
        "clipboard.content.paste",
    } and result.get("operation") in {"paste_clipboard_as_table", "paste_at_cursor"}:
        assets = (
            task_spec.get("seed_assets", [])
            if isinstance(task_spec, Mapping)
            else []
        )
        spreadsheets = [
            item
            for item in assets
            if isinstance(item, str) and Path(item).suffix.lower() == ".ods"
        ]
        actions = [
            item
            for item in result.get("source_actions", [])
            if isinstance(item, Mapping)
        ]
        if (
            len(spreadsheets) != 1
            or not any(
                item.get("capability")
                in {"spreadsheet.selection.select_all", "document.selection.select_all"}
                for item in actions
            )
            or not any(
                item.get("capability")
                in {"document.clipboard.copy_selection", "clipboard.content.copy"}
                for item in actions
            )
        ):
            raise ConnectorError(
                "spreadsheet paste lacks one source-bound spreadsheet asset"
            )
        result["capability"] = "writer.table.import_visible_calc_used_range"
        result["argument_bindings"] = []
        result["bound_arguments"] = [
            {
                "name": "source_asset",
                "value": spreadsheets[0],
                "value_type": "string",
            }
        ]
        core_capabilities = {
            "spreadsheet.selection.select_all",
            "document.selection.select_all",
            "document.clipboard.copy_selection",
            "clipboard.content.copy",
            "writer.table.paste_spreadsheet_selection",
            "clipboard.content.paste",
        }
        result["persisted_core"]["residual_action_ids"] = [
            str(item.get("action_id"))
            for item in actions
            if item.get("capability") not in core_capabilities
            and isinstance(item.get("action_id"), str)
        ]
    if result.get("capability") in {
        "writer.clipboard.paste_linked_table",
        "writer.clipboard.paste_special",
    }:
        actions = [
            item
            for item in result.get("source_actions", [])
            if isinstance(item, Mapping)
        ]
        cells: dict[str, str] = {}
        for action in actions:
            if action.get("capability") not in {
                "spreadsheet.cell.set_text",
                "spreadsheet.cell.enter_text",
            }:
                continue
            cell = _source_argument(action, "cell")
            value = _source_argument(action, "text")
            if not isinstance(cell, str) or not isinstance(value, str):
                raise ConnectorError("DDE source cell is not fully bound")
            cells[cell] = value
        range_action = next(
            (
                item
                for item in actions
                if item.get("capability")
                in {"spreadsheet.selection.select_range", "spreadsheet.cell.select"}
            ),
            None,
        )
        paste_action = next(
            (
                item
                for item in actions
                if item.get("capability")
                in {
                    "writer.clipboard.paste_linked_table",
                    "writer.clipboard.paste_special",
                }
            ),
            None,
        )
        source_range = (
            _source_argument(range_action, "range")
            if isinstance(range_action, Mapping)
            else None
        )
        if source_range is None and isinstance(range_action, Mapping):
            source_range = _source_argument(range_action, "cell")
        selected_format = (
            _source_argument(paste_action, "selected_format")
            if isinstance(paste_action, Mapping)
            else None
        )
        if (
            not cells
            or not isinstance(source_range, str)
            or not source_range
            or selected_format != "59"
        ):
            raise ConnectorError("DDE paste configuration is incomplete")
        result["capability"] = "writer.dde.paste_source_cells"
        result["argument_bindings"] = []
        result["bound_arguments"] = [
            {
                "name": "cells",
                "value": json.dumps(cells, ensure_ascii=False, separators=(",", ":")),
                "value_type": "json",
            },
            {"name": "source_range", "value": source_range, "value_type": "string"},
            {"name": "selected_format", "value": "59", "value_type": "integer"},
        ]
        if any(
            item.get("capability") == "writer.footnote.insert"
            for item in actions
        ):
            result["bound_arguments"].append(
                {
                    "name": "destination_scope",
                    "value": "footnote",
                    "value_type": "string",
                }
            )
    if result.get("capability") == "writer.links.update_selected":
        cells: dict[str, str] = {}
        for action in result.get("source_actions", []):
            if (
                not isinstance(action, Mapping)
                or action.get("capability") != "spreadsheet.cell.set_text"
            ):
                continue
            cell = _source_argument(action, "cell")
            value = _source_argument(action, "text")
            if not isinstance(cell, str) or not isinstance(value, str):
                raise ConnectorError("DDE update source cell is not fully bound")
            cells[cell] = value
        if not cells:
            raise ConnectorError("DDE update has no source-bound cell changes")
        result["capability"] = "writer.dde.update_source_cells"
        result["argument_bindings"] = []
        result["bound_arguments"] = [
            {
                "name": "cells",
                "value": json.dumps(cells, ensure_ascii=False, separators=(",", ":")),
                "value_type": "json",
            }
        ]
    if result.get("capability") == "document.links.break_save_reopen":
        confirmation = next(
            (
                item
                for item in result.get("bound_arguments", [])
                if isinstance(item, Mapping) and item.get("name") == "confirmation"
            ),
            None,
        )
        if _bound_value(confirmation) not in {True, "true", "True", 1, "1"}:
            raise ConnectorError("break-link confirmation is not source-bound")
        result["capability"] = "writer.dde.materialize_unique_table"
        result["argument_bindings"] = []
        result["bound_arguments"] = []
    return result
