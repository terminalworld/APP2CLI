from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
import tempfile
from types import MappingProxyType
from typing import Any, Callable, Mapping

from generation_pipeline.app_connectors import (
    AppConnector,
    ConnectorError,
    ConnectorRecord,
    SAME_APP_BACKEND,
)
from generation_pipeline.apps.libreoffice.uno_connector import LibreOfficeUNOConnector


WRITER_APP = "libreoffice_writer"
CALC_APP = "libreoffice_calc"
IMPRESS_APP = "libreoffice_impress"


def _calc_statistics_checkpoint_routes() -> dict[str, dict[str, Any]]:
    routes: dict[str, dict[str, Any]] = {}
    string_projections = {
        "parse_spreadsheet": {"string", "text", "display_text"},
        "spreadsheet_cell": {"string"},
        "calc_cell": {"text"},
        "inspect_spreadsheet_cell": {"display_text"},
    }
    numeric_projections = {
        "parse_spreadsheet": {
            "numeric_value",
            "number",
            "rounded_number",
            "numeric_value_rounded_integer",
            *{
                f"numeric_value_rounded_{places}_decimals"
                for places in range(0, 16)
            },
            *{
                f"numeric_value_rounded_{places}_decimal"
                for places in range(0, 16)
            },
        },
        "inspect_spreadsheet_cell": {
            "numeric_value",
            "rounded_numeric_value",
        },
        "calc_cell": {"numeric_value", "rounded_numeric_value"},
        "parse_tables": {"rounded_numeric_value"},
    }
    for projection_groups in (string_projections, numeric_projections):
        for observer, projections in projection_groups.items():
            for projection in projections:
                routes[f"{observer}:{projection}"] = {
                    "observer": "calc.statistics.cell",
                    "observer_arguments": {"projection": projection},
                    "semantic_projection_map": {projection: projection},
                }
    routes["parse_tables:cells"] = {
        "observer": "calc.sheet.cells",
        "semantic_projection_map": {"cells": "cells"},
    }
    routes["parse_spreadsheet:numeric_values"] = {
        "observer": "calc.statistics.range",
        "observer_arguments": {"projection": "numeric_values"},
        "semantic_projection_map": {"numeric_values": "numeric_values"},
    }
    return routes


def _calc_format_checkpoint_routes() -> dict[str, dict[str, Any]]:
    routes: dict[str, dict[str, Any]] = {}
    projections = {
        "inspect_cell_format": {
            "outer_line_width",
            "selected_value",
            "display_text",
            "selected",
            "format_code",
            "rotation_degrees",
        },
        "spreadsheet_cell_format": {
            "horizontal_alignment",
            "indent_matches_applied_value",
            "vertical_alignment",
            "vertically_stacked",
            "wrap_text",
            "hyphenation",
            "text_direction",
            "forbidden_character_rules_enabled",
        },
    }
    for observer, values in projections.items():
        for projection in values:
            routes[f"{observer}:{projection}"] = {
                "observer": "calc.cell.formatting",
                "observer_arguments": {"projection": projection},
                "semantic_projection_map": {projection: projection},
            }
    routes.update(
        {
            "calc_cell:background_color": {
                "observer": "calc.cell.background",
                "semantic_projection_map": {
                    "background_color": "background_color"
                },
            },
            "calc_cell:numeric_value": {
                "observer": "calc.cell.value",
                "semantic_projection_map": {"numeric_value": "numeric_value"},
            },
            "inspect_cell:property_value": {
                "observer": "calc.cell.property",
                "semantic_projection_map": {"property_value": "property_value"},
            },
            "number_format_dialog_state:text": {
                "observer": "calc.cell.formatting",
                "observer_arguments": {"projection": "text"},
                "semantic_projection_map": {"text": "text"},
            },
            "dialog_control:text": {
                "observer": "calc.cell.formatting",
                "observer_arguments": {"projection": "text"},
                "semantic_projection_map": {"text": "text"},
            },
            "inspect_dialog:text": {
                "observer": "calc.row.height",
                "semantic_projection_map": {"text": "text"},
            },
            "inspect_row_height:formatted_height": {
                "observer": "calc.row.height",
                "semantic_projection_map": {
                    "formatted_height": "formatted_height"
                },
            },
            "inspect_row_height:uses_default_height": {
                "observer": "calc.row.height",
                "semantic_projection_map": {
                    "uses_default_height": "uses_default_height"
                },
            },
        }
    )
    return routes


def _calc_content_checkpoint_routes() -> dict[str, dict[str, Any]]:
    return {
        "calc_cell:has_nonempty_text": {
            "observer": "calc.cell.string",
            "semantic_projection_map": {
                "has_nonempty_text": "has_nonempty_text"
            },
        },
        "spreadsheet_cell:has_text": {
            "observer": "calc.cell.string",
            "semantic_projection_map": {"has_text": "has_text"},
        },
        "spreadsheet_cell:string": {
            "observer": "calc.cell.string",
            "semantic_projection_map": {"string": "string"},
        },
        "spreadsheet_cell:formula": {
            "observer": "calc.cell.formula",
            "semantic_projection_map": {"formula": "formula"},
        },
        "spreadsheet_cell:numeric_value": {
            "observer": "calc.cell.value",
            "semantic_projection_map": {"numeric_value": "numeric_value"},
        },
        "inspect_spreadsheet_cell:numeric_value": {
            "observer": "calc.cell.value",
            "semantic_projection_map": {"numeric_value": "numeric_value"},
        },
        "inspect_spreadsheet_cell:formula": {
            "observer": "calc.cell.formula",
            "semantic_projection_map": {"formula": "formula"},
        },
        "calc_document:cell.value": {
            "observer": "calc.cell.value",
            "semantic_projection_map": {"cell.value": "cell.value"},
        },
        "calc_document:cells": {
            "observer": "calc.range.cells",
            "semantic_projection_map": {"cells": "cells"},
        },
        "parse_spreadsheet:numeric_value": {
            "observer": "calc.cell.value",
            "semantic_projection_map": {"numeric_value": "numeric_value"},
        },
        "calc_document:draw_object_count": {
            "observer": "calc.draw_objects",
            "semantic_projection_map": {
                "draw_object_count": "draw_object_count"
            },
        },
    }


def _calc_data_checkpoint_routes() -> dict[str, dict[str, Any]]:
    routes: dict[str, dict[str, Any]] = {
        "parse_tables:cells": {
            "observer": "calc.sheet.cells",
            "semantic_projection_map": {"cells": "cells"},
        },
        "get_cell_by_position:value": {
            "observer": "calc.cell.value",
            "semantic_projection_map": {"value": "value"},
        },
        "parse_spreadsheet:has_text": {
            "observer": "calc.cell.string",
            "semantic_projection_map": {"has_text": "has_text"},
        },
        "parse_spreadsheet_cell:string_value": {
            "observer": "calc.cell.string",
            "semantic_projection_map": {"string_value": "string_value"},
        },
        "inspect_spreadsheet_range:numeric_values": {
            "observer": "calc.statistics.range",
            "observer_arguments": {"projection": "numeric_values"},
            "semantic_projection_map": {"numeric_values": "numeric_values"},
        },
    }
    for observer in (
        "calc_cell",
        "spreadsheet_cell",
        "spreadsheet_document",
        "inspect_spreadsheet_cell",
        "parse_spreadsheet",
        "read_cell",
    ):
        for projection in (
            "string",
            "text",
            "display_text",
            "numeric_value",
            "value",
            "rounded_numeric_value",
        ):
            routes[f"{observer}:{projection}"] = {
                "observer": "calc.statistics.cell",
                "observer_arguments": {"projection": projection},
                "semantic_projection_map": {projection: projection},
            }
    for projection in (
        "function",
        "source_range_count",
        "destination",
        "group_by_row_labels",
        "group_by_column_labels",
    ):
        routes[f"inspect_consolidation_settings:{projection}"] = {
            "observer": "calc.consolidation.settings",
            "observer_arguments": {"projection": projection},
            "semantic_projection_map": {projection: projection},
        }
    return routes


def _calc_lifecycle_checkpoint_routes() -> dict[str, dict[str, Any]]:
    routes = {
        "spreadsheet_cell:string": {
            "observer": "calc.cell.string",
            "semantic_projection_map": {"string": "string"},
        },
    }
    for projection in ("hidden", "all_hidden"):
        routes[f"calc_row_visibility:{projection}"] = {
            "observer": "calc.row.visibility",
            "observer_arguments": {"projection": projection},
            "semantic_projection_map": {projection: projection},
        }
    for projection in (
        "header_on",
        "footer_on",
        "first_page_header_is_shared",
        "first_page_footer_is_shared",
    ):
        routes[f"parse_spreadsheet_page_styles:{projection}"] = {
            "observer": "calc.page.style",
            "observer_arguments": {"projection": projection},
            "semantic_projection_map": {projection: projection},
        }
    return routes


def _calc_filter_checkpoint_routes() -> dict[str, dict[str, Any]]:
    routes = _calc_data_checkpoint_routes()
    for observer in ("calc_document", "inspect_sheet_row", "observe_calc_row"):
        for projection in ("hidden", "visible"):
            routes[f"{observer}:{projection}"] = {
                "observer": "calc.row.visibility",
                "observer_arguments": {"projection": projection},
                "semantic_projection_map": {projection: projection},
            }
    return routes


class _PendingModuleUNOConnector(AppConnector):
    backend = SAME_APP_BACKEND
    app_id = ""
    capability_catalog: Mapping[str, Mapping[str, Any]] = MappingProxyType({})
    identity_observer_catalog: Mapping[tuple[str, str], str] = MappingProxyType({})

    def __init__(self, **connector_options: Any):
        self.connector_options = dict(connector_options)

    def _pending(self, operation: str) -> ConnectorRecord:
        raise ConnectorError(
            f"{self.app_id} connector operation {operation} is not enabled; "
            "an app-specific capability catalog must pass its dynamic canary first"
        )

    def launch(self) -> ConnectorRecord:
        return self._pending("launch")

    def connect(self) -> ConnectorRecord:
        return self._pending("connect")

    def reset(self, seed: Mapping[str, Any] | None = None) -> ConnectorRecord:
        del seed
        return self._pending("reset")

    def execute(
        self, capability: str, arguments: Mapping[str, Any]
    ) -> ConnectorRecord:
        del capability, arguments
        return self._pending("execute")

    def observe(
        self, channel: str, arguments: Mapping[str, Any] | None = None
    ) -> ConnectorRecord:
        del channel, arguments
        return self._pending("observe")

    def export_artifact(self, path: Path) -> ConnectorRecord:
        del path
        return self._pending("export_artifact")

    def teardown(self) -> ConnectorRecord:
        return self._pending("teardown")


class LibreOfficeCalcUNOConnector(LibreOfficeUNOConnector):
    app_id = CALC_APP
    capability_catalog = {
        "calc.sheet.insert": {
            "command": "calc-insert-sheets",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["count"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                **_calc_data_checkpoint_routes(),
                **_calc_format_checkpoint_routes(),
                **_calc_filter_checkpoint_routes(),
                **_calc_statistics_checkpoint_routes(),
                "parse_spreadsheet:sheet_count_delta": {
                    "observer": "calc.sheet.count",
                    "semantic_projection_map": {
                        "sheet_count_delta": "sheet_count_delta"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.sheet.rename": {
            "command": "calc-rename-sheet",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["new_name"],
            "optional_arguments": ["current_name", "operation"],
            "capability_aliases": ["spreadsheet.sheet.rename"],
            "capability_alias_operations": {
                "spreadsheet.sheet.rename": ["rename_sheet"],
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {"operation": ["rename_sheet"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_sheet:name": {
                    "observer": "calc.sheet.name",
                    "semantic_projection_map": {"name": "name"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.cell.set_text": {
            "command": "calc-set-cell-text",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell", "text"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                key: {
                    "observer": "calc.cell.number_format",
                    "observer_argument_map": {"cell": "cell"},
                    "semantic_projection_map": {projection: projection},
                    "prestate_required": False,
                }
                for key, projection in (
                    ("format_cells_dialog:selected_category", "selected_category"),
                    ("format_cells_dialog:decimal_places_text", "decimal_places_text"),
                    ("format_cells_dialog:leading_zeroes_text", "leading_zeroes_text"),
                    ("format_cells_dialog:format_code_text", "format_code_text"),
                )
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.cell.set_formula": {
            "command": "calc-set-cell-formula",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "source_cell",
                "source_text",
                "formula_cell",
                "cell",
                "formula",
            ],
            "capability_aliases": ["spreadsheet.cell.set_formula"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "calc_document:cell.value": {
                    "observer": "calc.cell.value",
                    "semantic_projection_map": {"cell.value": "cell.value"},
                },
                "calc_document:value": {
                    "observer": "calc.cell.value",
                    "semantic_projection_map": {"value": "value"},
                },
                "spreadsheet_cell:value": {
                    "observer": "calc.cell.value",
                    "semantic_projection_map": {"value": "value"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.row_height.set": {
            "command": "calc-set-row-height",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["height"],
            "optional_arguments": ["row", "selection_start", "selection_end"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_row_height:formatted_height": {
                    "observer": "calc.row.height",
                    "semantic_projection_map": {
                        "formatted_height": "formatted_height"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.column_width.set": {
            "command": "calc-set-column-width",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["width"],
            "optional_arguments": ["column", "selection_start", "selection_end"],
            "argument_alternatives": [
                ["column"],
                ["selection_start", "selection_end"],
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_column:formatted_width": {
                    "observer": "calc.column.width",
                    "semantic_projection_map": {
                        "formatted_width": "formatted_width"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.comment.set": {
            "command": "calc-set-cell-comment",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell", "text"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell_comment:text": {
                    "observer": "calc.cell.comment",
                    "semantic_projection_map": {"text": "text"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.range.sort": {
            "command": "calc-sort-range",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "capability_aliases": [
                "calc.range.sort",
                "calc.sort.apply_to_range",
                "calc.sort.apply_to_rows",
                "calc.sort.natural",
                "calc.sort.quick",
                "spreadsheet.data.sort",
                "spreadsheet.sort.apply",
            ],
            "intent_operation_argument": "operation",
            "intent_argument_map": {
                "selected_range": "range",
                "sort_range": "range",
                "selected_cell": "anchor_cell",
                "direction": "order",
                "has_header": "contains_header",
                "key": "sort_key",
                "primary_sort_key": "sort_key",
                "numeric_behavior": "number_behavior",
            },
            "optional_arguments": [
                "range",
                "include_annotations",
                "include_formats",
                "cell",
                "text",
                "anchor_cell",
                "order",
                "natural_sort",
                "number_behavior",
                "options_tab",
                "values",
                "operation",
                "orientation",
                "contains_header",
                "sort_key",
                "secondary_sort_key",
                "target",
                "tab_count",
                "command",
                "select_rows_command",
                "sort_command",
                "input_cells",
                "cells",
                "apply_group_by",
                "apply_subtotal_column",
                "remove_group_by",
                "remove_subtotal_column",
                "sales_column_cell",
                "product_column_cell",
                "salesman_column_cell",
                "region_column_cell",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string": "string"},
                },
                "parse_cell_annotations:annotation_text": {
                    "observer": "calc.cell.comment",
                    "semantic_projection_map": {
                        "annotation_text": "annotation_text"
                    },
                },
                "inspect_spreadsheet:background_color": {
                    "observer": "calc.cell.background",
                    "semantic_projection_map": {
                        "background_color": "background_color"
                    },
                },
                "inspect_database_range:auto_filter_enabled": {
                    "observer": "calc.database_range.autofilter",
                    "semantic_projection_map": {
                        "auto_filter_enabled": "auto_filter_enabled"
                    },
                },
                **{
                    key: {
                        "observer": "calc.cell.value",
                        "semantic_projection_map": {
                            "numeric_value": "numeric_value"
                        },
                    }
                    for key in (
                        "calc_document:numeric_value",
                        "inspect_spreadsheet_cell:numeric_value",
                        "parse_spreadsheet_cells:numeric_value",
                        "read_cell:numeric_value",
                        "spreadsheet_cell:numeric_value",
                    )
                },
                **{
                    key: {
                        "observer": "calc.cell.string",
                        "semantic_projection_map": {
                            "string_value": "string_value"
                        },
                    }
                    for key in (
                        "parse_spreadsheet_cell:string_value",
                        "parse_spreadsheet_cells:string_value",
                    )
                },
                "parse_spreadsheet_cells:numeric_arithmetic_sequence": {
                    "observer": "calc.range.numeric_sequence",
                    "semantic_projection_map": {
                        "numeric_arithmetic_sequence": "numeric_arithmetic_sequence"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.filter.standard": {
            "command": "calc-apply-standard-filter",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["range"],
            "argument_alternatives": [
                ["criteria"],
                ["field", "value"],
                ["field", "criterion_value"],
            ],
            "optional_arguments": [
                "criteria",
                "field",
                "value",
                "criterion_value",
                "condition",
                "operator",
                "case_sensitive",
                "regular_expression",
                "contains_header",
                "cells",
                "column_index",
                "row_index",
                "filter_menu_item_text",
                "operation",
            ],
            "capability_aliases": [
                "calc.autofilter.standard_filter.apply",
                "calc.filter.apply_standard",
                "calc.filter.standard.apply",
                "calc.standard_filter.apply",
                "spreadsheet.filter.apply_standard",
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "apply_standard_filter",
                    "populate_enable_and_apply_standard_filter",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_filter_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.filter.copy_result": {
            "command": "calc-copy-filtered-result",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [
                "source_range",
                "criterion_1_index",
                "criterion_1_field",
                "criterion_1_value",
                "criterion_2_index",
                "criterion_2_connector",
                "criterion_2_field",
                "criterion_2_value",
                "destination",
            ],
            "optional_arguments": ["operation"],
            "capability_aliases": ["spreadsheet.filter.copy_result"],
            "capability_alias_operations": {
                "spreadsheet.filter.copy_result": ["copy_standard_filter_result"],
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["copy_standard_filter_result"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_data_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.filter.autofilter.remove": {
            "command": "calc-remove-autofilter",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["range"],
            "optional_arguments": ["operation"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {"operation": ["remove_filter"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_filter_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.pivot.filter": {
            "command": "calc-apply-pivot-filter",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "argument_alternatives": [
                ["column_index", "row_index", "entry_index"],
                [
                    "column_six_index",
                    "column_six_row_index",
                    "column_six_entry_index",
                    "column_five_index",
                    "column_five_row_index",
                    "column_five_entry_index",
                ],
            ],
            "optional_arguments": [
                "column_index",
                "row_index",
                "entry_index",
                "column_six_index",
                "column_six_row_index",
                "column_six_entry_index",
                "column_five_index",
                "column_five_row_index",
                "column_five_entry_index",
                "sheet_index",
                "operation",
            ],
            "capability_aliases": ["spreadsheet.pivot_table.filter.apply"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["apply_pivot_filter", "apply_pivot_filters"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                **_calc_data_checkpoint_routes(),
                "inspect_pivot_filter:is_checked": {
                    "observer": "calc.pivot.item_visibility",
                    "semantic_projection_map": {"is_checked": "is_checked"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.sheet.delete": {
            "command": "calc-delete-sheets",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": ["sheet", "confirm", "next_sheet_count", "include_current_sheet"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "calc_document:sheets.count": {
                    "observer": "calc.sheet.count",
                    "semantic_projection_map": {"sheets.count": "sheets.count"},
                },
                "parse_spreadsheet:sheet_count_delta": {
                    "observer": "calc.sheet.count",
                    "semantic_projection_map": {"sheet_count_delta": "sheet_count_delta"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.history.undo": {
            "command": "calc-undo",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "capability_aliases": [
                "spreadsheet.history.undo",
                "document.history.undo",
                "application.history.undo",
                "spreadsheet.edit.undo",
                "calc.edit.undo",
                "calc.document.undo",
            ],
            "capability_alias_operations": {
                "spreadsheet.history.undo": ["undo"],
                "document.history.undo": ["undo"],
                "application.history.undo": ["undo"],
                "spreadsheet.edit.undo": ["undo"],
                "calc.edit.undo": ["undo"],
                "calc.document.undo": ["undo"],
            },
            "history_policy": "contiguous_prior_intents",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                **_calc_data_checkpoint_routes(),
                **_calc_format_checkpoint_routes(),
                **_calc_filter_checkpoint_routes(),
                **_calc_statistics_checkpoint_routes(),
                "parse_spreadsheet:sheet_count_delta": {
                    "observer": "calc.sheet.count",
                    "semantic_projection_map": {"sheet_count_delta": "sheet_count_delta"},
                },
                "calc_document:sheets.count": {
                    "observer": "calc.sheet.count",
                    "semantic_projection_map": {"sheets.count": "sheets.count"},
                },
                "inspect_pivot_filter:is_checked": {
                    "observer": "calc.pivot.item_visibility",
                    "semantic_projection_map": {"is_checked": "is_checked"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.history.redo": {
            "command": "calc-redo",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "capability_aliases": ["spreadsheet.history.redo"],
            "capability_alias_operations": {
                "spreadsheet.history.redo": ["redo"],
            },
            "history_policy": "contiguous_prior_intents",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                **_calc_data_checkpoint_routes(),
                **_calc_format_checkpoint_routes(),
                **_calc_filter_checkpoint_routes(),
                **_calc_statistics_checkpoint_routes(),
                "parse_spreadsheet:sheet_count_delta": {
                    "observer": "calc.sheet.count",
                    "semantic_projection_map": {"sheet_count_delta": "sheet_count_delta"},
                },
                "calc_document:sheets.count": {
                    "observer": "calc.sheet.count",
                    "semantic_projection_map": {"sheets.count": "sheets.count"},
                },
                "inspect_pivot_filter:is_checked": {
                    "observer": "calc.pivot.item_visibility",
                    "semantic_projection_map": {"is_checked": "is_checked"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.sheet.copy": {
            "command": "calc-copy-sheet",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "source_sheet",
                "new_sheet_name",
                "print_area_range",
                "repeating_rows",
                "repeating_columns",
                "operation",
            ],
            "capability_aliases": ["spreadsheet.sheet.copy"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {"operation": ["copy_current_sheet"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_print_area_settings:print_area.range": {
                    "observer": "calc.print_settings",
                    "semantic_projection_map": {
                        "print_area.range": "print_area.range"
                    },
                },
                "inspect_print_area_settings:print_titles.repeating_rows": {
                    "observer": "calc.print_settings",
                    "semantic_projection_map": {
                        "print_titles.repeating_rows": "print_titles.repeating_rows"
                    },
                },
                "inspect_print_area_settings:print_titles.repeating_columns": {
                    "observer": "calc.print_settings",
                    "semantic_projection_map": {
                        "print_titles.repeating_columns": "print_titles.repeating_columns"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.column.insert": {
            "command": "calc-insert-column",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string": "string"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.column.insert": {
            "command": "calc-insert-columns",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["selection"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_column:formatted_width": {
                    "observer": "calc.column.width",
                    "semantic_projection_map": {"formatted_width": "formatted_width"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.sheet.activate": {
            "command": "calc-activate-sheet",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["sheet_name"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_spreadsheet:active_sheet_index": {
                    "observer": "calc.sheet.active",
                    "semantic_projection_map": {"active_sheet_index": "active_sheet_index"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.column.delete": {
            "command": "calc-delete-column-undo-redo",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string": "string"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.row.delete": {
            "command": "calc-delete-row-undo-redo",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string": "string"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.row.insert": {
            "command": "calc-insert-rows-after",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["source_cell", "source_row", "source_height", "selected_row", "count"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_row_height:formatted_height": {
                    "observer": "calc.row.height",
                    "semantic_projection_map": {"formatted_height": "formatted_height"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.sheet.insert": {
            "command": "calc-insert-sheet",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["position"],
            "allowed_argument_values": {"position": ["after_current"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "get_active_sheet:index": {
                    "observer": "calc.sheet.active",
                    "semantic_projection_map": {"index": "index"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.cells.set_values": {
            "command": "calc-set-cell-values", "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cells"], "semantic_projection_map": {}, "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {"spreadsheet_cell:string": {"observer": "calc.cell.string", "semantic_projection_map": {"string": "string"}}},
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.cells.clear": {
            "command": "calc-clear-cells", "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["range", "clear_mode"], "allowed_argument_values": {"clear_mode": ["all"]},
            "semantic_projection_map": {}, "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {"parse_cells:text": {"observer": "calc.cell.string", "semantic_projection_map": {"text": "string"}}},
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.cells.clear_contents": {
            "command": "calc-clear-contents", "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["content_types"], "optional_arguments": ["cells", "range"],
            "argument_alternatives": [["range"], ["cells"]],
            "semantic_projection_map": {}, "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {"observer": "calc.cell.string", "semantic_projection_map": {"string": "string"}},
                "parse_sheet_cell:numeric_value": {"observer": "calc.cell.value", "semantic_projection_map": {"numeric_value": "value"}},
                "inspect_cell_format:font_style": {"observer": "calc.cell.format", "semantic_projection_map": {"font_style": "font_style"}},
            }, "artifact_observer": "connector_reopen",
        },
        "spreadsheet.comment.insert": {
            "command": "calc-insert-comment", "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell", "text"], "semantic_projection_map": {}, "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {"inspect_navigator:item_count": {"observer": "calc.comment.count", "semantic_projection_map": {"item_count": "item_count"}}},
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.comment.delete": {
            "command": "calc-delete-comment", "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell"], "semantic_projection_map": {}, "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {"inspect_navigator:item_count": {"observer": "calc.comment.count", "semantic_projection_map": {"item_count": "item_count"}}},
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.cell.set_text": {
            "command": "calc-set-text", "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell", "text"], "semantic_projection_map": {}, "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {"spreadsheet_cell:string": {"observer": "calc.cell.string", "semantic_projection_map": {"string": "string"}}},
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.range.merge_cells": {
            "command": "calc-merge-range", "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["range", "content_handling"],
            "allowed_argument_values": {"content_handling": ["move_to_first_cell", "keep_contents"]},
            "semantic_projection_map": {}, "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {"spreadsheet_cell:string": {"observer": "calc.cell.string", "semantic_projection_map": {"string": "string"}}},
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.cells.merge": {
            "command": "calc-merge-undo", "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["range"], "semantic_projection_map": {}, "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {"spreadsheet_cell:string": {"observer": "calc.cell.string", "semantic_projection_map": {"string": "string"}}},
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.range.fill_down": {
            "command": "calc-fill-down", "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["source_cell", "source_text", "selected_cell", "destination_cell"],
            "semantic_projection_map": {}, "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {"spreadsheet_cell:string": {"observer": "calc.cell.string", "semantic_projection_map": {"string": "string"}}},
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.text_case.change": {
            "command": "calc-change-text-case",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "range",
                "initial_range",
                "replacement_range",
                "extended_range",
                "operation",
            ],
            "argument_alternatives": [
                ["range"],
                ["replacement_range", "extended_range"],
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "change_to_title_case",
                    "change_to_sentence_case",
                    "toggle_case",
                    "change_to_uppercase",
                    "change_to_lowercase",
                    "rotate_case",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "calc_cell:text": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"text": "text"},
                }
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.cell.hyperlink.edit": {
            "command": "calc-edit-cell-hyperlinks",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell", "target"],
            "optional_arguments": ["operation"],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_spreadsheet_cell:string_value": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string_value": "string_value"},
                },
                "parse_cell_hyperlinks:count": {
                    "observer": "calc.cell.hyperlinks",
                    "semantic_projection_map": {"count": "count"},
                },
                "parse_cell_hyperlinks:url": {
                    "observer": "calc.cell.hyperlinks",
                    "semantic_projection_map": {"url": "url"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.search_replace.replace_all": {
            "command": "calc-search-replace-all",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["search_text", "replacement_text"],
            "optional_arguments": [
                "cell",
                "text",
                "cells",
                "range",
                "scope",
                "regular_expression_enabled",
                "match_case_enabled",
            ],
            "argument_defaults": {
                "scope": "current_sheet",
                "regular_expression_enabled": False,
                "match_case_enabled": False,
            },
            "allowed_argument_values": {
                "scope": ["current_sheet", "all_sheets", "selection"],
            },
            "capability_aliases": ["spreadsheet.search_replace.replace_all"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string": "string"},
                },
                "inspect_spreadsheet_cell:numeric_value": {
                    "observer": "calc.cell.value",
                    "semantic_projection_map": {
                        "numeric_value": "numeric_value"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "spreadsheet.text_to_columns.apply": {
            "command": "calc-text-to-columns",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "delimiter",
                "column_type",
                "range",
                "column",
                "source",
                "source_cell",
                "source_text",
                "source_cells",
                "sheet_index",
                "disabled_delimiter",
                "overwrite_confirmation",
                "number_format_target",
                "split_target",
                "confirm",
                "table",
                "command",
                "separated_mode_enabled",
                "custom_separator_enabled",
            ],
            "argument_alternatives": [["delimiter"], ["column_type"]],
            "capability_aliases": [
                "spreadsheet.data.text_to_columns",
                "calc.data.text_to_columns.apply",
                "spreadsheet.text_to_columns.split",
                "calc.text_to_columns.apply",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "calc_cell:text": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"text": "text"},
                },
                "spreadsheet_cell:string": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string": "string"},
                },
                "spreadsheet_cell:numeric_value": {
                    "observer": "calc.cell.value",
                    "semantic_projection_map": {
                        "numeric_value": "numeric_value"
                    },
                },
                **{
                    key: {
                        "observer": "calc.cell.value",
                        "semantic_projection_map": {projection: projection},
                    }
                    for key, projection in (
                        ("calc_document:value", "value"),
                        ("inspect_spreadsheet_cell:value", "value"),
                        ("parse_spreadsheet:numeric_value", "numeric_value"),
                        ("parse_spreadsheet_cell:value", "value"),
                    )
                },
                "parse_spreadsheet:text_value": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"text_value": "text_value"},
                },
                "parse_tables:cells": {
                    "observer": "calc.sheet.cells",
                    "semantic_projection_map": {"cells": "cells"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.validation.configure": {
            "command": "calc-configure-validation",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "argument_alternatives": [["cell"], ["cells"]],
            "optional_arguments": [
                "cell",
                "cells",
                "entries",
                "formula",
                "allow",
                "source_range",
                "allow_type",
                "allow_empty",
                "condition",
                "minimum",
                "maximum",
                "action",
                "enabled",
                "title",
                "message",
                "operation",
            ],
            "capability_aliases": [
                "calc.validation.apply",
                "spreadsheet.validation.configure_criteria",
                "spreadsheet.validation.configure_error_alert",
                "spreadsheet.validation.configure_input_help",
            ],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "validation_dialog:selected_text": {
                    "observer": "calc.validation",
                    "semantic_projection_map": {"selected_text": "selected_text"},
                },
                "validation_dialog:text": {
                    "observer": "calc.validation",
                    "semantic_projection_map": {"text": "text"},
                },
                **{
                    f"inspect_cell_validation:{projection}": {
                        "observer": "calc.validation",
                        "semantic_projection_map": {projection: projection},
                    }
                    for projection in (
                        "criteria.allow_type",
                        "criteria.allow_empty",
                        "criteria.condition",
                        "criteria.minimum",
                        "criteria.maximum",
                        "input_help.enabled",
                        "input_help.title",
                        "input_help.message",
                        "error_alert.action",
                        "error_alert.title",
                        "error_alert.message",
                    )
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.validation.show_invalid": {
            "command": "calc-show-invalid-data",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": ["operation"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {"operation": ["show_invalid_data"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "calc_document:draw_object_count": {
                    "observer": "calc.draw_objects",
                    "semantic_projection_map": {
                        "draw_object_count": "draw_object_count"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.chart.create": {
            "command": "calc-create-chart",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "cell",
                "text",
                "range",
                "selected_range",
                "sentinel_cell",
                "sentinel_text",
                "selection_condition",
                "finish_dialog",
                "operation",
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "open_and_advance_chart_wizard",
                    "create_chart_from_empty_selection_preserving_existing_cell",
                    "create_chart_with_data_range",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_content_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.chart.copy_paste": {
            "command": "calc-insert-copy-paste-chart",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["source_range"],
            "optional_arguments": ["chart_object_name", "operation"],
            "capability_aliases": ["spreadsheet.chart.copy_paste"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["insert_copy_and_paste_chart"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_content_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.clipboard.transfer": {
            "command": "calc-transfer-cell-range",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "argument_alternatives": [
                ["source_cell"],
                ["source_range"],
                ["source_column"],
                ["cells"],
                ["cell"],
            ],
            "optional_arguments": [
                "source_cell",
                "source_formula",
                "source_text",
                "source_value",
                "source_range",
                "source_column",
                "source_row",
                "source_height",
                "selected_row",
                "cell",
                "cells",
                "destination_cell",
                "destination",
                "destination_column",
                "direction",
                "count",
                "paste_origin",
                "destination_document_type",
                "target_range",
                "paste_all_option",
                "transpose_option",
                "separated_by_delimiters",
                "tab_delimiter",
                "merge_delimiters",
                "skip_empty_cells",
                "confirm",
                "existing_destination_cell",
                "existing_destination_text",
                "formatted_cell",
                "reset_options_to_defaults",
                "content_types",
                "included_content",
                "toggled_options",
                "link",
                "operation",
            ],
            "capability_aliases": [
                "clipboard.content.paste",
                "spreadsheet.clipboard.paste",
                "calc.clipboard.paste_only_text",
                "calc.clipboard.paste_only_value",
                "calc.clipboard.paste_only_formula",
                "calc.selection.paste",
                "spreadsheet.clipboard.paste_special",
                "spreadsheet.clipboard.paste_unformatted",
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "paste_clipboard_content",
                    "paste_into_selection",
                    "paste_only_text",
                    "paste_only_value",
                    "paste_only_formula",
                    "copy_column_to_destination",
                    "copy_column_to_column",
                    "paste_selection",
                    "cut_and_paste_transposed_range",
                    "paste_copied_cell_with_default_special_options",
                    "paste_unformatted_text",
                    "configure_and_apply_paste_special",
                    "apply_paste_special_defaults",
                    "paste_special",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                **_calc_data_checkpoint_routes(),
                "spreadsheet_cell:formula": {
                    "observer": "calc.cell.formula",
                    "semantic_projection_map": {"formula": "formula"},
                },
                "parse_spreadsheet:formula": {
                    "observer": "calc.cell.formula",
                    "semantic_projection_map": {"formula": "formula"},
                },
                "spreadsheet_column:formatted_width": {
                    "observer": "calc.column.width",
                    "semantic_projection_map": {
                        "formatted_width": "formatted_width"
                    },
                },
                "inspect_row_height:formatted_height": {
                    "observer": "calc.row.height",
                    "semantic_projection_map": {
                        "formatted_height": "formatted_height"
                    },
                },
                "get_cell:comment": {
                    "observer": "calc.cell.comment",
                    "semantic_projection_map": {"comment": "comment"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.cell.copy_text": {
            "command": "calc-copy-cell-text",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["source_cell", "source_text", "destination_cell"],
            "optional_arguments": [
                "copy_target",
                "destination_selection",
                "operation",
            ],
            "capability_aliases": ["spreadsheet.cell.copy_text"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["copy_cell_text_via_input_line"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_content_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.range.cut": {
            "command": "calc-cut-range",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "argument_alternatives": [["cut_range"], ["selected_range"]],
            "optional_arguments": ["cut_range", "selected_range", "operation"],
            "capability_aliases": ["spreadsheet.range.cut"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {"operation": ["cut_selection"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_data_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.tracked_changes.resolve_all": {
            "command": "calc-resolve-all-tracked-changes",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": ["operation"],
            "capability_aliases": [
                "spreadsheet.tracked_changes.accept_all",
                "spreadsheet.tracked_changes.reject_all",
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["accept_all_changes", "reject_all_changes"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_content_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.named_range.configure": {
            "command": "calc-configure-named-range",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "name",
                "scope",
                "reference",
                "source_cell",
                "source_text",
                "target_cell",
                "inserted_name",
                "context",
                "new_sheet_name",
                "range",
                "label_position",
                "operation",
            ],
            "capability_aliases": [
                "spreadsheet.named_range.create_and_insert_reference",
                "spreadsheet.named_range.create",
                "spreadsheet.named_range.create_from_labels",
                "spreadsheet.named_range.insert_reference_on_new_sheet",
            ],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string": "string"},
                },
                "spreadsheet_cell:formula": {
                    "observer": "calc.cell.formula",
                    "semantic_projection_map": {"formula": "formula"},
                },
                "position_display:text": {
                    "observer": "calc.position_display",
                    "semantic_projection_map": {"text": "text"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.print_setup.configure": {
            "command": "calc-configure-print-setup",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "range",
                "row_reference",
                "print_area_range",
                "repeating_row_reference",
                "repeating_column_reference",
                "column_reference",
                "mode",
                "steps",
                "axis",
                "operation",
            ],
            "capability_aliases": [
                "spreadsheet.print_titles.set_rows",
                "spreadsheet.print_titles.set_columns",
                "spreadsheet.print_area.delete",
                "spreadsheet.print_area.define",
                "spreadsheet.page_format.set_scaling_mode",
                "spreadsheet.page_format.adjust_scale_width",
                "spreadsheet.page_format.adjust_scale_height",
            ],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                **{
                    f"inspect_print_area_settings:{projection}": {
                        "observer": "calc.print_settings",
                        "semantic_projection_map": {projection: projection},
                    }
                    for projection in (
                        "print_area.range",
                        "print_area.selection_entry_text",
                        "print_titles.repeating_rows",
                        "print_titles.repeating_columns",
                        "text",
                        "selected_entry_text",
                    )
                },
                **{
                    f"inspect_page_format_scale:{projection}": {
                        "observer": "calc.page_scale",
                        "semantic_projection_map": {projection: projection},
                    }
                    for projection in (
                        "scaling_mode",
                        "page_width_text",
                        "page_height_text",
                    )
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.page_style.first_page_header_shared": {
            "command": "calc-set-first-page-header-sharing",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["target_state"],
            "optional_arguments": ["operation"],
            "capability_aliases": [
                "spreadsheet.page_style.header.set_first_page_shared"
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["toggle_first_page_header_sharing"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_page_format_dialog:selected": {
                    "observer": "calc.page.style",
                    "observer_arguments": {
                        "projection": "first_page_header_is_shared"
                    },
                    "semantic_projection_map": {
                        "selected": "first_page_header_is_shared"
                    },
                }
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.statistics.matrix": {
            "command": "calc-generate-statistics-matrix",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["input_range", "output_start_cell", "grouped_by"],
            "optional_arguments": ["operation"],
            "capability_aliases": [
                "spreadsheet.statistics.correlation",
                "spreadsheet.statistics.covariance",
            ],
            "capability_alias_operations": {
                "spreadsheet.statistics.correlation": ["run_correlation"],
                "spreadsheet.statistics.covariance": [
                    "run_covariance",
                    "calculate_covariance",
                ],
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "grouped_by": ["columns", "rows"],
                "operation": [
                    "run_correlation",
                    "run_covariance",
                    "calculate_covariance",
                ],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_statistics_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.statistics.series": {
            "command": "calc-generate-statistics-series",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["input_range", "output_start_cell", "grouped_by"],
            "optional_arguments": [
                "interval",
                "smoothing_factor",
                "operation",
            ],
            "capability_aliases": [
                "calc.statistics.moving_average.calculate",
                "spreadsheet.statistics.exponential_smoothing",
            ],
            "capability_alias_operations": {
                "calc.statistics.moving_average.calculate": [
                    "calculate_moving_average"
                ],
                "spreadsheet.statistics.exponential_smoothing": [
                    "run_exponential_smoothing"
                ],
            },
            "intent_argument_map": {
                "output_start": "output_start_cell",
                "grouping": "grouped_by",
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "grouped_by": ["columns", "rows"],
                "operation": [
                    "calculate_moving_average",
                    "run_exponential_smoothing",
                ],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_statistics_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.statistics.sampling.periodic": {
            "command": "calc-run-periodic-sampling",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["input_range", "output_start_cell", "period"],
            "optional_arguments": ["method", "operation"],
            "capability_aliases": ["spreadsheet.statistics.sampling.run"],
            "capability_alias_operations": {
                "spreadsheet.statistics.sampling.run": [
                    "run_periodic_sampling"
                ]
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "method": ["periodic"],
                "operation": ["run_periodic_sampling"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_statistics_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.statistics.simple_report": {
            "command": "calc-generate-statistics-report",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["input_range", "output_start_cell"],
            "optional_arguments": ["grouped_by", "operation"],
            "capability_aliases": ["spreadsheet.statistics.descriptive"],
            "capability_alias_operations": {
                "spreadsheet.statistics.descriptive": [
                    "calculate_descriptive_statistics"
                ],
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "grouped_by": ["columns", "rows"],
                "operation": ["calculate_descriptive_statistics"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_statistics_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.statistics.chi_square": {
            "command": "calc-generate-chi-square-report",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["input_range", "output_start_cell"],
            "optional_arguments": ["grouped_by", "operation"],
            "capability_aliases": ["spreadsheet.statistics.chi_square"],
            "capability_alias_operations": {
                "spreadsheet.statistics.chi_square": ["run_chi_square_test"]
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "grouped_by": ["columns", "rows"],
                "operation": ["run_chi_square_test"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_statistics_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.statistics.two_variable_test": {
            "command": "calc-generate-two-variable-statistics-report",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [
                "variable_1_range",
                "variable_2_range",
                "output_start_cell",
            ],
            "optional_arguments": [
                "sheet",
                "range",
                "values",
                "cells",
                "grouped_by",
                "operation",
            ],
            "capability_aliases": [
                "spreadsheet.statistics.f_test",
                "spreadsheet.statistics.paired_t_test.run",
                "spreadsheet.statistics.ztest.run",
            ],
            "capability_alias_operations": {
                "spreadsheet.statistics.f_test": ["run_f_test"],
                "spreadsheet.statistics.paired_t_test.run": [
                    "run_paired_t_test"
                ],
                "spreadsheet.statistics.ztest.run": ["run_ztest"],
            },
            "intent_argument_map": {"grouping": "grouped_by"},
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "grouped_by": ["columns", "rows"],
                "operation": ["run_f_test", "run_paired_t_test", "run_ztest"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_statistics_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.statistics.anova": {
            "command": "calc-generate-anova-report",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["input_range", "output_start_cell"],
            "optional_arguments": [
                "alpha",
                "model",
                "grouped_by",
                "operation",
            ],
            "argument_defaults": {
                "alpha": 0.05,
                "model": "single_factor",
                "grouped_by": "columns",
            },
            "capability_aliases": ["spreadsheet.statistics.anova.run"],
            "capability_alias_operations": {
                "spreadsheet.statistics.anova.run": [
                    "run_single_factor_anova"
                ]
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "model": ["single_factor"],
                "grouped_by": ["columns", "rows"],
                "operation": ["run_single_factor_anova"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_statistics_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.formula.direct_commit": {
            "command": "calc-commit-formula-operation",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "cell",
                "formula",
                "ranges",
                "operation",
            ],
            "capability_aliases": [
                "spreadsheet.cell.enter_formula",
                "calc.formula.autosum",
                "spreadsheet.function_wizard.commit_formula",
            ],
            "capability_alias_operations": {
                "spreadsheet.cell.enter_formula": ["enter_formula"],
                "calc.formula.autosum": ["apply_autosum"],
                "spreadsheet.function_wizard.commit_formula": ["commit_formula"],
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["enter_formula", "apply_autosum", "commit_formula"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string": "string"},
                },
                "parse_spreadsheet:value": {
                    "observer": "calc.cell.value",
                    "semantic_projection_map": {"value": "value"},
                },
                "parse_spreadsheet:formula": {
                    "observer": "calc.cell.formula",
                    "semantic_projection_map": {"formula": "formula"},
                },
                "inspect_external_links:count": {
                    "observer": "calc.dde_links",
                    "semantic_projection_map": {"count": "count"},
                },
                **{
                    f"inspect_dde_link_editor:{projection}": {
                        "observer": "calc.dde_links",
                        "semantic_projection_map": {projection: projection},
                    }
                    for projection in ("application", "file", "category")
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.formula.toggle_reference_type": {
            "command": "calc-toggle-formula-reference-type",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "argument_alternatives": [["formula_cell"], ["selection"]],
            "optional_arguments": [
                "formula_cell",
                "selection",
                "selection_start",
                "selection_end",
                "selected_cell",
                "initial_cells",
                "operation",
            ],
            "capability_aliases": [
                "spreadsheet.formula.toggle_reference_type"
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {"operation": ["toggle_reference_type"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_content_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.formula.inline_array_correction": {
            "command": "calc-commit-inline-array-correction",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell"],
            "argument_alternatives": [["formula_text"]],
            "optional_arguments": [
                "formula_text",
                "commit_key",
                "correction_response",
                "operation",
            ],
            "capability_aliases": ["calc.cell.formula"],
            "capability_alias_operations": {
                "calc.cell.formula": ["commit_formula_with_correction_response"],
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["commit_formula_with_correction_response"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_cell:formula": {
                    "observer": "calc.cell.formula",
                    "semantic_projection_map": {"formula": "formula"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.formula.text_correction_reject": {
            "command": "calc-reject-text-formula-correction",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell", "text"],
            "optional_arguments": ["confirmation_cell", "operation"],
            "capability_aliases": ["spreadsheet.formula.confirm_entry"],
            "capability_alias_operations": {
                "spreadsheet.formula.confirm_entry": [
                    "enter_formula_text_and_reject_correction"
                ]
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["enter_formula_text_and_reject_correction"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string": "string"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.formula.text_correction_accept": {
            "command": "calc-accept-text-formula-correction",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell", "text"],
            "optional_arguments": ["confirmation_cell", "operation"],
            "capability_aliases": ["spreadsheet.formula.confirm_entry"],
            "capability_alias_operations": {
                "spreadsheet.formula.confirm_entry": [
                    "undo_reenter_and_accept_formula_correction"
                ]
            },
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["undo_reenter_and_accept_formula_correction"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {
                    "observer": "calc.cell.string",
                    "semantic_projection_map": {"string": "string"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "calc.format.number_persisted": {
            "command": "calc-configure-number-format",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "cell",
                "format_code",
                "amount",
                "enabled",
                "entry_text",
                "locale",
                "decimal_places",
                "leading_zeroes",
                "negative_numbers_red",
                "thousands_separator",
                "operation",
            ],
            "capability_aliases": [
                "calc.cell_format.numbers.set",
                "calc.cell.format.negative_numbers",
                "calc.cell_format.numbers.select_format",
                "spreadsheet.number_format.code.set",
                "spreadsheet.number_format.negative_numbers_red.toggle",
            ],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_format_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.format.cell_properties": {
            "command": "calc-configure-cell-format-properties",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "cell",
                "rows",
                "color",
                "horizontal_alignment",
                "indent_increment_steps",
                "vertical_alignment",
                "vertically_stacked",
                "wrap_text",
                "hyphenation",
                "text_direction",
                "enabled",
                "options",
                "effects",
                "western_script",
                "western_size",
                "western_language",
                "east_asian_script",
                "east_asian_size",
                "east_asian_language",
                "complex_text_script",
                "complex_text_size",
                "complex_text_language",
                "steps",
                "operation",
            ],
            "capability_aliases": [
                "calc.cell.format.background",
                "spreadsheet.cell_format.alignment.set",
                "spreadsheet.cell_format.asian_typography.set",
                "calc.cell_format.font.set_script_properties",
                "calc.cell_format.alignment.adjust_rotation",
                "calc.cell_format.protection.toggle_options",
            ],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_format_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.format.font_effects": {
            "command": "calc-configure-font-effects",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["effects"],
            "optional_arguments": ["cell", "operation"],
            "capability_aliases": ["calc.cell_format.font_effects.set"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {"operation": ["set_font_effects"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_format_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.format.borders": {
            "command": "calc-format-all-borders",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["preset", "line_width"],
            "optional_arguments": ["operation"],
            "capability_aliases": ["spreadsheet.cells.format_borders"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "preset": ["all_borders"],
                "operation": ["set_all_borders"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_format_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.row_height.adjust": {
            "command": "calc-adjust-row-height",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": ["cell", "row", "operation"],
            "capability_aliases": [
                "calc.row.height",
            ],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_format_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.content.mutate": {
            "command": "calc-mutate-cell-content",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell"],
            "optional_arguments": [
                "content",
                "initial_text",
                "caret_left_count",
                "operation",
            ],
            "capability_aliases": [
                "calc.cell.clear",
                "calc.cell.set_content",
                "spreadsheet.cell.edit",
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "delete_cell_contents",
                    "set_cell_content",
                    "delete_previous_word_in_cell_edit",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_content_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.series.generate": {
            "command": "calc-fill-series",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "cell",
                "value",
                "range",
                "sheet",
                "direction",
                "start_value",
                "end_value",
                "increment",
                "custom_list_range",
                "custom_list_values",
                "custom_list_source_range",
                "clear_range",
                "seed_cell",
                "seed_value",
                "fill_range",
                "fill_seed_cell",
                "operation",
            ],
            "capability_aliases": [
                "calc.series.fill",
                "calc.series.dialog.set_value",
                "spreadsheet.fill_series.apply",
                "spreadsheet.series.fill",
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "fill_selected_range",
                    "set_start_value",
                    "apply_autofill",
                    "fill_linear_series",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_content_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.random.degenerate_uniform": {
            "command": "calc-fill-degenerate-uniform-random-range",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["range", "distribution", "minimum", "maximum"],
            "optional_arguments": ["operation"],
            "capability_aliases": ["spreadsheet.range.fill_random_numbers"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {"operation": ["fill_random_numbers"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_content_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.data.consolidate": {
            "command": "calc-consolidate-data",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "function",
                "source_ranges",
                "group_by_row_labels",
                "group_by_column_labels",
                "use_row_labels",
                "destination",
                "destination_cell",
                "index",
                "operation",
            ],
            "capability_aliases": [
                "calc.consolidation.apply",
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "apply_data_consolidation",
                    "remove_source_range_by_index",
                    "apply_consolidation",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_data_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.data.consolidate_persisted": {
            "command": "calc-consolidate-data",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["function", "source_ranges", "destination_cell"],
            "optional_arguments": ["use_row_labels", "operation"],
            "capability_aliases": ["spreadsheet.data.consolidation.apply"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {"operation": ["apply_consolidation"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_data_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.data.multiple_operations": {
            "command": "calc-apply-multiple-operations",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["target_range", "column_input_cell"],
            "optional_arguments": [
                "formula_input_cells",
                "column_input_values",
                "source_cells",
                "selected_range",
                "formula_cell",
                "formulas_range",
                "sheet_index",
                "operation",
            ],
            "capability_aliases": [
                "spreadsheet.data_table.calculate",
                "calc.data.multiple_operations",
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "calculate_one_variable_table",
                    "apply_column_input_operation",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_data_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.data.goal_seek": {
            "command": "calc-goal-seek",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["formula_cell", "target_value", "variable_cell"],
            "optional_arguments": ["operation"],
            "capability_aliases": ["spreadsheet.goal_seek.solve"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["solve_and_accept_result"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_data_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.data.subtotals_multilevel": {
            "command": "calc-apply-subtotals",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["range", "levels"],
            "optional_arguments": [
                "summary_below",
                "operation",
                "group_by",
                "subtotal_columns",
                "include_formats",
            ],
            "capability_aliases": ["spreadsheet.subtotals.apply"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "apply_multi_level_subtotals",
                    "apply_subtotals",
                    "configure_and_apply_subtotals",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_data_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.data.subtotals": {
            "command": "calc-apply-subtotals",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["range"],
            "optional_arguments": [
                "group_by",
                "selected_column_entry_index",
                "tab_index",
                "configuration_tabs_inspected",
                "operation",
            ],
            "intent_argument_map": {"source_range": "range"},
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "apply_existing_dialog_configuration",
                    "configure_and_apply",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_data_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.document.persist": {
            "command": "calc-store-document",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": [],
            "optional_arguments": [
                "target_basename",
                "source_basename",
                "save_path",
                "reload_path",
                "format",
                "operation",
            ],
            "capability_aliases": [
                "document.file.persistence",
                "spreadsheet.document.persistence_round_trip",
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["save_and_reopen_document", "save_as_and_reload"]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_lifecycle_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
        "calc.sheet.protection_cycle": {
            "command": "calc-apply-sheet-protection-cycle",
            "observer": "libreoffice_calc.checkpoint_bundle",
            "arguments": ["cell", "text"],
            "optional_arguments": [
                "protected_sheet",
                "protection_enabled",
                "protection_password",
                "confirmation_password",
                "unprotected_sheet",
                "unprotection_password",
                "canceled_sheet",
                "sheet_index",
                "operation",
            ],
            "capability_aliases": ["spreadsheet.sheet.protection"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "protect_unprotect_and_set_cell_text",
                    "cancel_protect_sheet_and_set_cell_text",
                ]
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": _calc_lifecycle_checkpoint_routes(),
            "artifact_observer": "connector_reopen",
        },
    }
    identity_observer_catalog: Mapping[tuple[str, str], str] = MappingProxyType({})

    def reset(self, seed: Mapping[str, Any] | None = None) -> ConnectorRecord:
        if self.desktop is None:
            raise ConnectorError("connect must be called before reset")
        if self.document is not None and self.owns_document:
            self._close_document(self.document)
        seed = dict(seed or {})
        artifact = seed.get("artifact_path")
        uno = self._load_uno()
        if artifact is None:
            load_url = "private:factory/scalc"
            artifact_path = None
        else:
            if not isinstance(artifact, str) or not artifact:
                raise ConnectorError("Calc artifact_path must be a non-empty string")
            artifact_path = Path(artifact).expanduser().resolve()
            if not artifact_path.is_file():
                raise ConnectorError(
                    f"Calc seed artifact does not exist: {artifact_path}"
                )
            load_url = uno.systemPathToFileUrl(str(artifact_path))
        self.document = self.desktop.loadComponentFromURL(load_url, "_blank", 0, ())
        if self.document is None or not self.document.supportsService(
            "com.sun.star.sheet.SpreadsheetDocument"
        ):
            raise ConnectorError("LibreOffice did not load a Calc document")
        self.owns_document = True
        self._seed_artifact_path = artifact_path
        return ConnectorRecord(
            "reset",
            True,
            {
                "document": "calc",
                "artifact_path": (
                    str(artifact_path) if artifact_path is not None else None
                ),
                "asset_names": [],
            },
        )

    def _active_sheet(self) -> Any:
        controller = self._require_document().getCurrentController()
        get_active = getattr(controller, "getActiveSheet", None)
        return get_active() if callable(get_active) else controller.ActiveSheet

    @staticmethod
    def _length_in_hundredth_mm(value: Any) -> int:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if value <= 0:
                raise ConnectorError("Calc length must be positive")
            return int(round(float(value)))
        if not isinstance(value, str):
            raise ConnectorError("Calc length must be numeric or a unit string")
        match = re.fullmatch(
            r"\s*([0-9]+(?:\.[0-9]+)?)\s*(cm|mm|in|pt)\s*", value.lower()
        )
        if match is None:
            raise ConnectorError(f"unsupported Calc length: {value!r}")
        number = float(match.group(1))
        factor = {"cm": 1000.0, "mm": 100.0, "in": 2540.0, "pt": 2540.0 / 72.0}[
            match.group(2)
        ]
        result = int(round(number * factor))
        if result <= 0:
            raise ConnectorError("Calc length must be positive")
        return result

    @staticmethod
    def _numeric(value: float) -> int | float:
        return int(value) if float(value).is_integer() else float(value)

    @staticmethod
    def _parse_text_to_columns_date(value: str, column_type: str) -> datetime:
        order = {
            "Date (DMY)": "%d/%m/%Y",
            "Date (MDY)": "%m/%d/%Y",
            "Date (YMD)": "%Y/%m/%d",
        }.get(column_type)
        if order is None:
            raise ConnectorError(
                "Calc Text-to-Columns column type is unsupported"
            )
        formats = (
            f"{order} %I:%M %p",
            f"{order} %H:%M:%S",
            f"{order} %H:%M",
            order,
        )
        stripped = value.strip()
        for format_string in formats:
            try:
                return datetime.strptime(stripped, format_string)
            except ValueError:
                continue
        raise ConnectorError(
            f"Calc Text-to-Columns cannot parse {column_type} source text"
        )

    @staticmethod
    def _observer_cache_key(value: Any) -> Any:
        if isinstance(value, Mapping):
            return tuple(
                sorted(
                    (
                        str(name),
                        LibreOfficeCalcUNOConnector._observer_cache_key(item),
                    )
                    for name, item in value.items()
                )
            )
        if isinstance(value, (list, tuple)):
            return tuple(
                LibreOfficeCalcUNOConnector._observer_cache_key(item)
                for item in value
            )
        return value

    @staticmethod
    def _sheet_index(arguments: Mapping[str, Any]) -> int:
        value = arguments.get("sheet_index", arguments.get("sheet", 0))
        if isinstance(value, str) and value.startswith("sheet_index_"):
            value = value.rsplit("_", 1)[-1]
        index = int(value)
        if index < 0:
            raise ConnectorError("Calc sheet index must be non-negative")
        return index

    def _sheet(self, arguments: Mapping[str, Any]) -> Any:
        sheets = self._require_document().getSheets()
        value = arguments.get(
            "sheet_index", arguments.get("sheet", arguments.get("table", 0))
        )
        if isinstance(value, Mapping):
            value = value.get("sheet_index", 0)
        if isinstance(value, str):
            match = re.fullmatch(r"sheet_index[:_](\d+)", value)
            if match is not None:
                value = match.group(1)
        if (
            isinstance(value, str)
            and not value.startswith("sheet_index_")
            and not re.fullmatch(r"-?\d+", value)
        ):
            if not value or not sheets.hasByName(value):
                raise ConnectorError(f"Calc sheet does not exist: {value}")
            return sheets.getByName(value)
        return sheets.getByIndex(self._sheet_index(arguments))

    def _cell(self, arguments: Mapping[str, Any]) -> Any:
        sheet = self._sheet(arguments)
        if "cell" in arguments:
            name = str(arguments["cell"])
            if not name:
                raise ConnectorError("Calc cell name is empty")
            address = sheet.getCellRangeByName(name).getCellAddress()
            return sheet.getCellByPosition(address.Column, address.Row)
        column = int(arguments.get("column_index", arguments.get("column", 0)))
        row = int(arguments.get("row_index", arguments.get("row", 0)))
        if min(column, row) < 0:
            raise ConnectorError("Calc cell coordinates must be non-negative")
        return sheet.getCellByPosition(column, row)

    def _numeric_sequence(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        sheet = self._sheet(arguments)
        range_name = arguments.get("range")
        if not isinstance(range_name, str) or not range_name:
            raise ConnectorError("Calc numeric-sequence range must be source-bound")
        address = sheet.getCellRangeByName(range_name).getRangeAddress()
        if address.StartColumn != address.EndColumn and address.StartRow != address.EndRow:
            raise ConnectorError("Calc numeric sequence requires one row or one column")
        values = [
            self._numeric(float(sheet.getCellByPosition(column, row).getValue()))
            for row in range(address.StartRow, address.EndRow + 1)
            for column in range(address.StartColumn, address.EndColumn + 1)
        ]
        if not values:
            raise ConnectorError("Calc numeric-sequence range is empty")
        return {
            "first": values[0],
            "last": values[-1],
            "step": 0 if len(values) == 1 else values[1] - values[0],
            "count": len(values),
        }

    def _range_cell_values(self, arguments: Mapping[str, Any]) -> list[dict[str, Any]]:
        sheet, target = self._source_range(arguments)
        address = target.getRangeAddress()

        def column_name(index: int) -> str:
            result = ""
            value = index + 1
            while value:
                value, remainder = divmod(value - 1, 26)
                result = chr(ord("A") + remainder) + result
            return result

        return [
            {
                "cell": f"{column_name(column)}{row + 1}",
                "value": self._numeric(
                    float(sheet.getCellByPosition(column, row).getValue())
                ),
            }
            for row in range(address.StartRow, address.EndRow + 1)
            for column in range(address.StartColumn, address.EndColumn + 1)
        ]

    @staticmethod
    def _a1_coordinates(reference: str) -> tuple[int, int]:
        match = re.fullmatch(r"\$?([A-Za-z]+)\$?([1-9][0-9]*)", reference)
        if match is None:
            raise ConnectorError(f"invalid Calc A1 reference: {reference}")
        column = 0
        for character in match.group(1).upper():
            column = column * 26 + ord(character) - ord("A") + 1
        return column - 1, int(match.group(2)) - 1

    def _statistics_range(self, reference: Any) -> tuple[Any, Any]:
        if not isinstance(reference, str) or not reference:
            raise ConnectorError("Calc statistics range must be source-bound")
        match = re.fullmatch(
            r"(?:(\$?(?:'(?:[^']|'')+'|[^.]+))\.)?"
            r"(\$?[A-Za-z]+\$?[1-9][0-9]*)"
            r"(?::(\$?[A-Za-z]+\$?[1-9][0-9]*))?",
            reference,
        )
        if match is None:
            raise ConnectorError(f"invalid Calc statistics range: {reference}")
        sheet_name = match.group(1)
        if sheet_name is None:
            sheet = self._active_sheet()
        else:
            sheet_name = sheet_name.lstrip("$")
            if sheet_name.startswith("'") and sheet_name.endswith("'"):
                sheet_name = sheet_name[1:-1].replace("''", "'")
            sheets = self._require_document().getSheets()
            if not sheets.hasByName(sheet_name):
                raise ConnectorError(
                    f"Calc statistics sheet does not exist: {sheet_name}"
                )
            sheet = sheets.getByName(sheet_name)
        start_column, start_row = self._a1_coordinates(match.group(2))
        end_column, end_row = self._a1_coordinates(
            match.group(3) or match.group(2)
        )
        if end_column < start_column or end_row < start_row:
            raise ConnectorError("Calc statistics range is reversed")
        target = sheet.getCellRangeByPosition(
            start_column, start_row, end_column, end_row
        )
        return sheet, target.getRangeAddress()

    @staticmethod
    def _statistics_range_formula(sheet: Any, address: Any) -> str:
        name = str(sheet.getName())
        sheet_token = (
            name
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)
            else "'" + name.replace("'", "''") + "'"
        )
        start = LibreOfficeCalcUNOConnector._a1_name(
            int(address.StartColumn), int(address.StartRow)
        )
        end = LibreOfficeCalcUNOConnector._a1_name(
            int(address.EndColumn), int(address.EndRow)
        )
        start_match = re.fullmatch(r"([A-Z]+)([0-9]+)", start)
        end_match = re.fullmatch(r"([A-Z]+)([0-9]+)", end)
        if start_match is None or end_match is None:
            raise ConnectorError("Calc statistics A1 formatting failed")
        absolute_start = f"${start_match.group(1)}${start_match.group(2)}"
        absolute_end = f"${end_match.group(1)}${end_match.group(2)}"
        return f"${sheet_token}.{absolute_start}:{absolute_end}"

    def _statistics_subranges(
        self, sheet: Any, address: Any, grouped_by: str
    ) -> list[str]:
        return [
            self._statistics_range_formula(sheet, item)
            for item in self._statistics_group_addresses(address, grouped_by)
        ]

    @staticmethod
    def _statistics_group_addresses(
        address: Any, grouped_by: str
    ) -> list[Any]:
        if grouped_by == "columns":
            addresses = [
                type(
                    "StatisticsRangeAddress",
                    (),
                    {
                        "StartColumn": column,
                        "EndColumn": column,
                        "StartRow": int(address.StartRow),
                        "EndRow": int(address.EndRow),
                    },
                )()
                for column in range(
                    int(address.StartColumn), int(address.EndColumn) + 1
                )
            ]
        elif grouped_by == "rows":
            addresses = [
                type(
                    "StatisticsRangeAddress",
                    (),
                    {
                        "StartColumn": int(address.StartColumn),
                        "EndColumn": int(address.EndColumn),
                        "StartRow": row,
                        "EndRow": row,
                    },
                )()
                for row in range(int(address.StartRow), int(address.EndRow) + 1)
            ]
        else:
            raise ConnectorError(f"unsupported Calc statistics grouping: {grouped_by}")
        return addresses

    @staticmethod
    def _statistics_absolute_cell(column: int, row: int) -> str:
        name = LibreOfficeCalcUNOConnector._a1_name(column, row)
        match = re.fullmatch(r"([A-Z]+)([0-9]+)", name)
        if match is None:
            raise ConnectorError("Calc statistics cell formatting failed")
        return f"${match.group(1)}${match.group(2)}"

    def _statistics_qualified_cell(
        self, sheet: Any, column: int, row: int
    ) -> str:
        address = type(
            "StatisticsRangeAddress",
            (),
            {
                "StartColumn": column,
                "EndColumn": column,
                "StartRow": row,
                "EndRow": row,
            },
        )()
        return self._statistics_range_formula(sheet, address).split(":", 1)[0]

    def _statistics_qualified_range(
        self,
        sheet: Any,
        start_column: int,
        start_row: int,
        end_column: int,
        end_row: int,
    ) -> str:
        address = type(
            "StatisticsRangeAddress",
            (),
            {
                "StartColumn": start_column,
                "EndColumn": end_column,
                "StartRow": start_row,
                "EndRow": end_row,
            },
        )()
        return self._statistics_range_formula(sheet, address)

    def _statistics_series(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        input_sheet, input_address = self._statistics_range(
            arguments.get("input_range")
        )
        output_sheet, output_address = self._statistics_range(
            arguments.get("output_start_cell")
        )
        grouped_by = str(arguments.get("grouped_by", ""))
        groups = self._statistics_group_addresses(input_address, grouped_by)
        output_column = int(output_address.StartColumn)
        output_row = int(output_address.StartRow)
        axis = "Column" if grouped_by == "columns" else "Row"

        if operation == "calculate_moving_average":
            interval = int(arguments.get("interval", 0))
            if interval < 1:
                raise ConnectorError(
                    "Calc moving-average interval must be positive"
                )
            half = interval // 2
            remainder = interval % 2
            for group_index, group in enumerate(groups):
                target_column = output_column + group_index
                output_sheet.getCellByPosition(
                    target_column, output_row
                ).setString(f"{axis} {group_index + 1}")
                coordinates = [
                    (column, row)
                    for row in range(group.StartRow, group.EndRow + 1)
                    for column in range(
                        group.StartColumn, group.EndColumn + 1
                    )
                ]
                for position in range(len(coordinates)):
                    target = output_sheet.getCellByPosition(
                        target_column, output_row + position + 1
                    )
                    first = position - half
                    last = position + half - 1 + remainder
                    if first < 0 or last >= len(coordinates):
                        target.setFormula("=#N/A")
                        continue
                    start_column, start_row = coordinates[first]
                    end_column, end_row = coordinates[last]
                    interval_address = type(
                        "StatisticsRangeAddress",
                        (),
                        {
                            "StartColumn": start_column,
                            "EndColumn": end_column,
                            "StartRow": start_row,
                            "EndRow": end_row,
                        },
                    )()
                    target.setFormula(
                        "=AVERAGE("
                        + self._statistics_range_formula(
                            input_sheet, interval_address
                        )
                        + ")"
                    )
        elif operation == "run_exponential_smoothing":
            factor = float(arguments.get("smoothing_factor", -1))
            if not 0 <= factor <= 1:
                raise ConnectorError(
                    "Calc smoothing factor must be between zero and one"
                )
            output_sheet.getCellByPosition(output_column, output_row).setString(
                "Alpha"
            )
            output_sheet.getCellByPosition(
                output_column, output_row + 1
            ).setValue(factor)
            factor_reference = self._statistics_absolute_cell(
                output_column, output_row + 1
            )
            for group_index, group in enumerate(groups):
                target_column = output_column + group_index
                output_sheet.getCellByPosition(
                    target_column, output_row + 2
                ).setString(f"{axis} {group_index + 1}")
                coordinates = [
                    (column, row)
                    for row in range(group.StartRow, group.EndRow + 1)
                    for column in range(
                        group.StartColumn, group.EndColumn + 1
                    )
                ]
                first_column, first_row = coordinates[0]
                first_address = type(
                    "StatisticsRangeAddress",
                    (),
                    {
                        "StartColumn": first_column,
                        "EndColumn": first_column,
                        "StartRow": first_row,
                        "EndRow": first_row,
                    },
                )()
                first_reference = self._statistics_range_formula(
                    input_sheet, first_address
                ).split(":", 1)[0]
                output_sheet.getCellByPosition(
                    target_column, output_row + 3
                ).setFormula(f"={first_reference}")
                for position, (column, row) in enumerate(coordinates):
                    input_cell = type(
                        "StatisticsRangeAddress",
                        (),
                        {
                            "StartColumn": column,
                            "EndColumn": column,
                            "StartRow": row,
                            "EndRow": row,
                        },
                    )()
                    input_reference = self._statistics_range_formula(
                        input_sheet, input_cell
                    ).split(":", 1)[0]
                    previous_reference = self._statistics_absolute_cell(
                        target_column, output_row + 3 + position
                    )
                    output_sheet.getCellByPosition(
                        target_column, output_row + 4 + position
                    ).setFormula(
                        f"={factor_reference}*{input_reference}"
                        f"+(1-{factor_reference})*{previous_reference}"
                    )
        else:
            raise ConnectorError(
                f"unsupported Calc statistics series operation: {operation}"
            )
        calculate = getattr(self._require_document(), "calculateAll", None)
        if callable(calculate):
            calculate()

    def _statistics_periodic_sampling(
        self, arguments: Mapping[str, Any]
    ) -> None:
        period = int(arguments.get("period", 0))
        if period < 1:
            raise ConnectorError("Calc sampling period must be positive")
        input_sheet, input_address = self._statistics_range(
            arguments.get("input_range")
        )
        output_sheet, output_address = self._statistics_range(
            arguments.get("output_start_cell")
        )
        output_start_column = int(output_address.StartColumn)
        output_start_row = int(output_address.StartRow)
        for column_offset, input_column in enumerate(
            range(input_address.StartColumn, input_address.EndColumn + 1)
        ):
            output_row = output_start_row
            for position, input_row in enumerate(
                range(input_address.StartRow, input_address.EndRow + 1),
                start=1,
            ):
                if position % period != 0:
                    continue
                value = float(
                    input_sheet.getCellByPosition(
                        input_column, input_row
                    ).getValue()
                )
                output_sheet.getCellByPosition(
                    output_start_column + column_offset, output_row
                ).setValue(value)
                output_row += 1

    def _statistics_simple_report(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        input_sheet, input_address = self._statistics_range(
            arguments.get("input_range")
        )
        output_sheet, output_address = self._statistics_range(
            arguments.get("output_start_cell")
        )
        start_column = int(output_address.StartColumn)
        start_row = int(output_address.StartRow)
        grouped_by = str(arguments.get("grouped_by", "columns"))
        input_formula = self._statistics_range_formula(
            input_sheet, input_address
        )

        if operation == "run_chi_square_test":
            labels = [
                "Test of Independence (Chi-Square)",
                "Alpha",
                "df",
                "P-value",
                "Test Statistic",
                "Critical Value",
            ]
            for offset, label in enumerate(labels):
                output_sheet.getCellByPosition(
                    start_column, start_row + offset
                ).setString(label)
            output_sheet.getCellByPosition(
                start_column + 1, start_row + 1
            ).setValue(0.05)
            alpha = self._statistics_absolute_cell(
                start_column + 1, start_row + 1
            )
            degrees = self._statistics_absolute_cell(
                start_column + 1, start_row + 2
            )
            p_value = self._statistics_absolute_cell(
                start_column + 1, start_row + 3
            )
            output_sheet.getCellByPosition(
                start_column + 1, start_row + 2
            ).setFormula(
                f"=(COLUMNS({input_formula})-1)*(ROWS({input_formula})-1)"
            )
            output_sheet.getCellByPosition(
                start_column + 1, start_row + 3
            ).setFormula(
                f"=CHITEST({input_formula};"
                f"MMULT(MMULT({input_formula};TRANSPOSE(IF(COLUMN({input_formula}))));"
                f"MMULT(TRANSPOSE(IF(ROW({input_formula})));{input_formula}))"
                f"/SUM({input_formula}))"
            )
            output_sheet.getCellByPosition(
                start_column + 1, start_row + 4
            ).setFormula(f"=CHIINV({p_value};{degrees})")
            output_sheet.getCellByPosition(
                start_column + 1, start_row + 5
            ).setFormula(f"=CHIINV({alpha};{degrees})")
        elif operation == "calculate_descriptive_statistics":
            groups = self._statistics_group_addresses(
                input_address, grouped_by
            )
            axis = "Column" if grouped_by == "columns" else "Row"
            for index, group in enumerate(groups):
                label = str(
                    input_sheet.getCellByPosition(
                        int(group.StartColumn), int(group.StartRow)
                    ).getString()
                )
                output_sheet.getCellByPosition(
                    start_column + index + 1, start_row
                ).setString(label or f"{axis} {index + 1}")
            definitions = [
                ("Mean", "=AVERAGE(%RANGE%)"),
                ("Standard Error", "=SQRT(VAR(%RANGE%)/COUNT(%RANGE%))"),
                ("Mode", "=MODE(%RANGE%)"),
                ("Median", "=MEDIAN(%RANGE%)"),
                ("First Quartile", "=QUARTILE(%RANGE%;1)"),
                ("Third Quartile", "=QUARTILE(%RANGE%;3)"),
                ("Variance", "=VAR(%RANGE%)"),
                ("Standard Deviation", "=STDEV(%RANGE%)"),
                ("Kurtosis", "=KURT(%RANGE%)"),
                ("Skewness", "=SKEW(%RANGE%)"),
                ("Range", "=MAX(%RANGE%)-MIN(%RANGE%)"),
                ("Minimum", "=MIN(%RANGE%)"),
                ("Maximum", "=MAX(%RANGE%)"),
                ("Sum", "=SUM(%RANGE%)"),
                ("Count", "=COUNT(%RANGE%)"),
            ]
            for row_offset, (label, _) in enumerate(definitions, start=1):
                output_sheet.getCellByPosition(
                    start_column, start_row + row_offset
                ).setString(label)
            for group_index, group in enumerate(groups):
                group_formula = self._statistics_range_formula(
                    input_sheet, group
                )
                for row_offset, (_, formula) in enumerate(
                    definitions, start=1
                ):
                    output_sheet.getCellByPosition(
                        start_column + group_index + 1,
                        start_row + row_offset,
                    ).setFormula(formula.replace("%RANGE%", group_formula))
        else:
            raise ConnectorError(
                f"unsupported Calc simple statistics report: {operation}"
            )
        calculate = getattr(self._require_document(), "calculateAll", None)
        if callable(calculate):
            calculate()

    @staticmethod
    def _statistics_set_formula(
        sheet: Any,
        column: int,
        row: int,
        formula: str,
        *,
        array: bool = False,
    ) -> None:
        if array:
            target = sheet.getCellRangeByPosition(column, row, column, row)
            setter = getattr(target, "setArrayFormula", None)
            if callable(setter):
                setter(formula)
                return
        sheet.getCellByPosition(column, row).setFormula(formula)

    def _statistics_populate_source_values(
        self, arguments: Mapping[str, Any]
    ) -> None:
        sheet = self._sheet(arguments)
        values = arguments.get("values")
        range_name = arguments.get("range")
        if values is not None:
            if (
                not isinstance(values, list)
                or not values
                or not all(isinstance(row, list) for row in values)
                or not isinstance(range_name, str)
                or not range_name
            ):
                raise ConnectorError(
                    "Calc statistics setup values require a source-bound matrix range"
                )
            target = sheet.getCellRangeByName(range_name)
            target.setDataArray(tuple(tuple(row) for row in values))
        cells = arguments.get("cells")
        if cells is not None:
            if not isinstance(cells, list) or not all(
                isinstance(item, Mapping)
                and isinstance(item.get("cell"), str)
                and item.get("cell")
                and "value" in item
                for item in cells
            ):
                raise ConnectorError("Calc statistics setup cells are invalid")
            for item in cells:
                value = item["value"]
                cell = sheet.getCellRangeByName(str(item["cell"]))
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    cell.setValue(float(value))
                elif isinstance(value, str) and re.fullmatch(
                    r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", value
                ):
                    cell.setValue(float(value))
                else:
                    cell.setString(str(value))

    def _statistics_two_variable_test(
        self, arguments: Mapping[str, Any]
    ) -> None:
        self._statistics_populate_source_values(arguments)
        variable_1_sheet, variable_1_address = self._statistics_range(
            arguments.get("variable_1_range")
        )
        variable_2_sheet, variable_2_address = self._statistics_range(
            arguments.get("variable_2_range")
        )
        output_sheet, output_address = self._statistics_range(
            arguments.get("output_start_cell")
        )
        grouped_by = str(arguments.get("grouped_by", "columns"))
        variable_1 = self._statistics_subranges(
            variable_1_sheet, variable_1_address, grouped_by
        )[0]
        variable_2 = self._statistics_subranges(
            variable_2_sheet, variable_2_address, grouped_by
        )[0]
        column = int(output_address.StartColumn)
        row = int(output_address.StartRow)
        operation = str(arguments.get("operation", ""))

        def string(row_offset: int, value: str, column_offset: int = 0) -> None:
            output_sheet.getCellByPosition(
                column + column_offset, row + row_offset
            ).setString(value)

        def value(row_offset: int, number: float, column_offset: int = 1) -> None:
            output_sheet.getCellByPosition(
                column + column_offset, row + row_offset
            ).setValue(number)

        def formula(
            row_offset: int,
            expression: str,
            column_offset: int = 1,
            *,
            array: bool = False,
        ) -> None:
            self._statistics_set_formula(
                output_sheet,
                column + column_offset,
                row + row_offset,
                expression,
                array=array,
            )

        alpha = self._statistics_absolute_cell(column + 1, row + 1)
        if operation == "run_f_test":
            string(0, "F-test")
            string(1, "Alpha")
            value(1, 0.05)
            string(2, "Variable 1", 1)
            string(2, "Variable 2", 2)
            for offset, label in enumerate(
                [
                    "Mean",
                    "Variance",
                    "Observations",
                    "df",
                    "F",
                    "P (F<=f) right-tail",
                    "F Critical right-tail",
                    "P (F<=f) left-tail",
                    "F Critical left-tail",
                    "P two-tail",
                    "F Critical two-tail",
                ],
                start=3,
            ):
                string(offset, label)
            formula(3, f"=AVERAGE({variable_1})")
            formula(3, f"=AVERAGE({variable_2})", 2)
            formula(4, f"=VAR({variable_1})")
            formula(4, f"=VAR({variable_2})", 2)
            formula(5, f"=COUNT({variable_1})")
            formula(5, f"=COUNT({variable_2})", 2)
            var1 = self._statistics_absolute_cell(column + 1, row + 4)
            var2 = self._statistics_absolute_cell(column + 2, row + 4)
            obs1 = self._statistics_absolute_cell(column + 1, row + 5)
            obs2 = self._statistics_absolute_cell(column + 2, row + 5)
            formula(6, f"={obs1}-1")
            formula(6, f"={obs2}-1", 2)
            df1 = self._statistics_absolute_cell(column + 1, row + 6)
            df2 = self._statistics_absolute_cell(column + 2, row + 6)
            formula(7, f"={var1}/{var2}")
            f_value = self._statistics_absolute_cell(column + 1, row + 7)
            formula(8, f"=FDIST({f_value};{df1};{df2})")
            p_right = self._statistics_absolute_cell(column + 1, row + 8)
            formula(9, f"=FINV({alpha};{df1};{df2})")
            formula(10, f"=1-{p_right}")
            p_left = self._statistics_absolute_cell(column + 1, row + 10)
            formula(11, f"=FINV(1-{alpha};{df1};{df2})")
            formula(12, f"=2*MIN({p_right};{p_left})")
            formula(13, f"=FINV(1-({alpha}/2);{df1};{df2})")
            formula(13, f"=FINV({alpha}/2;{df1};{df2})", 2)
        elif operation == "run_paired_t_test":
            string(0, "Paired t-test")
            string(1, "Alpha")
            value(1, 0.05)
            string(2, "Hypothesized Mean Difference")
            value(2, 0)
            string(3, "Variable 1", 1)
            string(3, "Variable 2", 2)
            for offset, label in enumerate(
                [
                    "Mean",
                    "Variance",
                    "Observations",
                    "Pearson Correlation",
                    "Observed Mean Difference",
                    "Variance of the Differences",
                    "df",
                    "t Stat",
                    "P (T<=t) one-tail",
                    "t Critical one-tail",
                    "P (T<=t) two-tail",
                    "t Critical two-tail",
                ],
                start=4,
            ):
                string(offset, label)
            formula(4, f"=AVERAGE({variable_1})")
            formula(4, f"=AVERAGE({variable_2})", 2)
            formula(5, f"=VAR({variable_1})")
            formula(5, f"=VAR({variable_2})", 2)
            formula(6, f"=COUNT({variable_1})")
            formula(6, f"=COUNT({variable_2})", 2)
            formula(7, f"=CORREL({variable_1};{variable_2})")
            formula(
                8,
                f'=AVERAGE(IF(ISODD(IF(ISNUMBER({variable_1});1;0)*'
                f'IF(ISNUMBER({variable_2});1;0));{variable_1}-{variable_2};"NA"))',
                array=True,
            )
            formula(
                9,
                f'=VAR(IF(ISODD(IF(ISNUMBER({variable_1});1;0)*'
                f'IF(ISNUMBER({variable_2});1;0));{variable_1}-{variable_2};"NA"))',
                array=True,
            )
            formula(
                10,
                f"=SUM(IF(ISNUMBER({variable_1});1;0)*"
                f"IF(ISNUMBER({variable_2});1;0))-1",
                array=True,
            )
            hypothesized = self._statistics_absolute_cell(column + 1, row + 2)
            observed = self._statistics_absolute_cell(column + 1, row + 8)
            difference_variance = self._statistics_absolute_cell(
                column + 1, row + 9
            )
            degrees = self._statistics_absolute_cell(column + 1, row + 10)
            formula(
                11,
                f"=({observed}-{hypothesized})/"
                f"({difference_variance}/({degrees}+1))^0.5",
            )
            statistic = self._statistics_absolute_cell(column + 1, row + 11)
            formula(12, f"=TDIST(ABS({statistic});{degrees};1)")
            formula(13, f"=TINV(2*{alpha};{degrees})")
            formula(14, f"=TDIST(ABS({statistic});{degrees};2)")
            formula(15, f"=TINV({alpha};{degrees})")
        elif operation == "run_ztest":
            string(0, "z-test")
            string(1, "Alpha")
            value(1, 0.05)
            string(2, "Hypothesized Mean Difference")
            value(2, 0)
            string(3, "Variable 1", 1)
            string(3, "Variable 2", 2)
            for offset, label in enumerate(
                [
                    "Known Variance",
                    "Mean",
                    "Observations",
                    "Observed Mean Difference",
                    "z",
                    "P (Z<=z) one-tail",
                    "z Critical one-tail",
                    "P (Z<=z) two-tail",
                    "z Critical two-tail",
                ],
                start=4,
            ):
                string(offset, label)
            value(4, 0)
            value(4, 0, 2)
            formula(5, f"=AVERAGE({variable_1})")
            formula(5, f"=AVERAGE({variable_2})", 2)
            formula(6, f"=COUNT({variable_1})")
            formula(6, f"=COUNT({variable_2})", 2)
            mean1 = self._statistics_absolute_cell(column + 1, row + 5)
            mean2 = self._statistics_absolute_cell(column + 2, row + 5)
            formula(7, f"={mean1}-{mean2}", array=True)
            hypothesized = self._statistics_absolute_cell(column + 1, row + 2)
            known1 = self._statistics_absolute_cell(column + 1, row + 4)
            known2 = self._statistics_absolute_cell(column + 2, row + 4)
            obs1 = self._statistics_absolute_cell(column + 1, row + 6)
            obs2 = self._statistics_absolute_cell(column + 2, row + 6)
            observed = self._statistics_absolute_cell(column + 1, row + 7)
            formula(
                8,
                f"=({observed}-{hypothesized})/"
                f"SQRT({known1}/{obs1}+{known2}/{obs2})",
            )
            statistic = self._statistics_absolute_cell(column + 1, row + 8)
            formula(9, f"=1-NORMSDIST(ABS({statistic}))")
            formula(10, f"=-NORMSINV({alpha})")
            formula(11, f"=2*NORMSDIST(-ABS({statistic}))")
            formula(12, f"=-NORMSINV({alpha}/2)")
        else:
            raise ConnectorError(
                f"unsupported Calc two-variable statistics test: {operation}"
            )
        calculate = getattr(self._require_document(), "calculateAll", None)
        if callable(calculate):
            calculate()

    def _statistics_anova(self, arguments: Mapping[str, Any]) -> None:
        if arguments.get("model") != "single_factor":
            raise ConnectorError("Calc ANOVA supports only the single-factor model")
        input_sheet, input_address = self._statistics_range(
            arguments.get("input_range")
        )
        output_sheet, output_address = self._statistics_range(
            arguments.get("output_start_cell")
        )
        grouped_by = str(arguments.get("grouped_by", "columns"))
        ranges = self._statistics_subranges(
            input_sheet, input_address, grouped_by
        )
        column = int(output_address.StartColumn)
        row = int(output_address.StartRow)
        axis = "Column" if grouped_by == "columns" else "Row"

        def string(row_offset: int, column_offset: int, text: str) -> None:
            output_sheet.getCellByPosition(
                column + column_offset, row + row_offset
            ).setString(text)

        def formula(row_offset: int, column_offset: int, text: str) -> None:
            output_sheet.getCellByPosition(
                column + column_offset, row + row_offset
            ).setFormula(text)

        string(0, 0, "ANOVA - Single Factor")
        string(1, 0, "Alpha")
        output_sheet.getCellByPosition(column + 1, row + 1).setValue(
            float(arguments.get("alpha", 0.05))
        )
        for offset, label in enumerate(
            ["Groups", "Count", "Sum", "Mean", "Variance"]
        ):
            string(3, offset, label)
        for index, source_range in enumerate(ranges):
            output_row = 4 + index
            string(output_row, 0, f"{axis} {index + 1}")
            formula(output_row, 1, f"=COUNT({source_range})")
            formula(output_row, 2, f"=SUM({source_range})")
            formula(output_row, 3, f"=AVERAGE({source_range})")
            formula(output_row, 4, f"=VAR({source_range})")

        analysis_header_row = 5 + len(ranges)
        for offset, label in enumerate(
            ["Source of Variation", "SS", "df", "MS", "F", "P-value", "F critical"]
        ):
            string(analysis_header_row, offset, label)
        between_row = analysis_header_row + 1
        within_row = analysis_header_row + 2
        total_row = analysis_header_row + 3
        string(between_row, 0, "Between Groups")
        string(within_row, 0, "Within Groups")
        string(total_row, 0, "Total")

        first_summary_row = row + 4
        last_summary_row = first_summary_row + len(ranges) - 1
        count_range = self._statistics_qualified_range(
            output_sheet,
            column + 1,
            first_summary_row,
            column + 1,
            last_summary_row,
        )
        sum_range = self._statistics_qualified_range(
            output_sheet,
            column + 2,
            first_summary_row,
            column + 2,
            last_summary_row,
        )
        mean_range = self._statistics_qualified_range(
            output_sheet,
            column + 3,
            first_summary_row,
            column + 3,
            last_summary_row,
        )
        formula(
            between_row,
            1,
            f"=SUMPRODUCT({sum_range};{mean_range})-"
            f"SUM({sum_range})^2/SUM({count_range})",
        )
        between_ss = self._statistics_qualified_cell(
            output_sheet, column + 1, row + between_row
        )
        formula(between_row, 2, f"=COUNT({sum_range})-1")
        between_df = self._statistics_qualified_cell(
            output_sheet, column + 2, row + between_row
        )
        formula(between_row, 3, f"={between_ss} / {between_df}")
        between_ms = self._statistics_qualified_cell(
            output_sheet, column + 3, row + between_row
        )
        within_ms = self._statistics_qualified_cell(
            output_sheet, column + 3, row + within_row
        )
        within_df = self._statistics_qualified_cell(
            output_sheet, column + 2, row + within_row
        )
        formula(between_row, 4, f"={between_ms} / {within_ms}")
        f_value = self._statistics_qualified_cell(
            output_sheet, column + 4, row + between_row
        )
        alpha = self._statistics_qualified_cell(
            output_sheet, column + 1, row + 1
        )
        formula(
            between_row,
            5,
            f"=FDIST({f_value}; {between_df}; {within_df})",
        )
        formula(
            between_row,
            6,
            f"=FINV({alpha}; {between_df}; {within_df})",
        )
        devsq_arguments = ";".join(ranges)
        within_devsq = ";".join(f"DEVSQ({item})" for item in ranges)
        formula(within_row, 1, f"=SUM({within_devsq})")
        within_ss = self._statistics_qualified_cell(
            output_sheet, column + 1, row + within_row
        )
        formula(
            within_row,
            2,
            f"=SUM({count_range})-COUNT({count_range})",
        )
        formula(within_row, 3, f"={within_ss} / {within_df}")
        formula(total_row, 1, f"=DEVSQ({devsq_arguments})")
        formula(total_row, 2, f"=SUM({count_range}) - 1")
        calculate = getattr(self._require_document(), "calculateAll", None)
        if callable(calculate):
            calculate()

    def _formula_operation(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        sheet = self._active_sheet()
        if operation == "enter_formula":
            cell_name = arguments.get("cell")
            formula = arguments.get("formula")
            if not isinstance(cell_name, str) or not cell_name:
                raise ConnectorError("Calc formula entry requires a target cell")
            if not isinstance(formula, str) or not formula.startswith("="):
                raise ConnectorError("Calc formula entry requires a formula")
            sheet.getCellRangeByName(cell_name).setFormula(formula)
        elif operation == "apply_autosum":
            ranges = arguments.get("ranges")
            if not isinstance(ranges, list) or not ranges:
                raise ConnectorError("Calc AutoSum requires source-bound ranges")
            for range_name in ranges:
                if not isinstance(range_name, str) or not range_name:
                    raise ConnectorError("Calc AutoSum range is invalid")
                address = sheet.getCellRangeByName(range_name).getRangeAddress()
                if address.StartRow != address.EndRow:
                    raise ConnectorError("Calc row AutoSum requires one-row ranges")
                source = self._range_text(address)
                target = sheet.getCellByPosition(
                    int(address.EndColumn) + 1, int(address.StartRow)
                )
                target.setFormula(f"=SUM({source.replace('$', '')})")
        elif operation == "commit_formula":
            formula = arguments.get("formula")
            if not isinstance(formula, str) or not formula:
                raise ConnectorError("Calc function commit requires a formula")
            if not formula.startswith("="):
                formula = "=" + formula
            formula = self._formula_ui_text_to_uno(formula)
            cell_name = str(arguments.get("cell", "A1"))
            sheet.getCellRangeByName(cell_name).setFormula(formula)
        else:
            raise ConnectorError(f"unsupported Calc formula operation: {operation}")
        calculate = getattr(self._require_document(), "calculateAll", None)
        if callable(calculate):
            calculate()

    @staticmethod
    def _formula_ui_text_to_uno(formula: str) -> str:
        result = []
        in_string = False
        brace_depth = 0
        index = 0
        while index < len(formula):
            character = formula[index]
            if character == '"':
                if in_string and index + 1 < len(formula) and formula[index + 1] == '"':
                    result.extend(('"', '"'))
                    index += 2
                    continue
                in_string = not in_string
                result.append(character)
            elif not in_string and character == "{":
                brace_depth += 1
                result.append(character)
            elif not in_string and character == "}":
                brace_depth = max(0, brace_depth - 1)
                result.append(character)
            elif not in_string and brace_depth == 0 and character == ",":
                result.append(";")
            else:
                result.append(character)
            index += 1
        return "".join(result)

    @staticmethod
    def _formula_correct_brackets(formula: str) -> str:
        opening_to_closing = {"(": ")", "{": "}"}
        closing = set(opening_to_closing.values())
        stack: list[str] = []
        result = []
        in_string = False
        index = 0
        while index < len(formula):
            character = formula[index]
            if character == '"':
                if in_string and index + 1 < len(formula) and formula[index + 1] == '"':
                    result.extend(('"', '"'))
                    index += 2
                    continue
                in_string = not in_string
                result.append(character)
            elif not in_string and character in opening_to_closing:
                stack.append(character)
                result.append(character)
            elif not in_string and character in closing:
                if stack:
                    result.append(opening_to_closing[stack.pop()])
                else:
                    result.append(character)
            else:
                result.append(character)
            index += 1
        while stack:
            result.append(opening_to_closing[stack.pop()])
        return "".join(result)

    def _set_number_format_code(
        self, cell: Any, code: str, locale_name: str | None = None
    ) -> None:
        if not code:
            raise ConnectorError("Calc number format code must not be empty")
        uno = self._load_uno()
        locale = uno.createUnoStruct("com.sun.star.lang.Locale")
        if locale_name == "English (USA)":
            locale.Language = "en"
            locale.Country = "US"
        formats = self._require_document().getNumberFormats()
        key = int(formats.queryKey(code, locale, True))
        if key < 0:
            key = int(formats.addNew(code, locale))
        cell.NumberFormat = key

    def _number_format_operation(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        cell = self._cell(arguments)
        current = self._number_format_details(cell)["format_code"]
        if operation == "set_number_format_code_with_decimal_places":
            code = str(arguments.get("format_code", ""))
            amount = int(arguments.get("amount", 0))
            if amount < 0:
                raise ConnectorError("Calc decimal-place amount cannot be negative")
            if amount:
                positive, *rest = code.split(";")
                if "." in positive:
                    positive += "0" * amount
                else:
                    positive += "." + "0" * amount
                code = ";".join([positive, *rest])
        elif operation == "toggle_negative_numbers_red":
            explicit = arguments.get("enabled")
            enabled = (
                bool(explicit)
                if isinstance(explicit, bool)
                else "[RED]" not in current.upper()
            )
            sections = current.split(";")
            if len(sections) == 1:
                sections.append("-" + sections[0])
            sections[1] = re.sub(r"(?i)\[RED\]", "", sections[1])
            if enabled:
                sections[1] = "[RED]" + sections[1]
            code = ";".join(sections)
        elif operation == "set_number_format":
            decimal_places = int(arguments.get("decimal_places", 0))
            leading_zeroes = int(arguments.get("leading_zeroes", 1))
            integer = ("," if bool(arguments.get("thousands_separator")) else "")
            integer = "#" + integer + "#" + "0" * max(1, leading_zeroes)
            positive = integer + ("." + "0" * decimal_places if decimal_places else "")
            negative = "-" + positive
            if bool(arguments.get("negative_numbers_red")):
                negative = "[RED]" + negative
            code = positive + ";" + negative
        elif operation == "select_number_format_entry":
            entry = str(arguments.get("entry_text", ""))
            code = {
                "ONE HUNDRED": "[NatNum12 upper cardinal]0",
                "One Hundred": "[NatNum12 title cardinal]0",
                "One hundred": "[NatNum12 capitalize cardinal]0",
                "one hundred": "[NatNum12 cardinal]0",
            }.get(entry, "")
            if not code:
                raise ConnectorError(
                    f"unsupported Calc spell-out number format: {entry}"
                )
        else:
            raise ConnectorError(f"unsupported Calc number-format operation: {operation}")
        self._set_number_format_code(
            cell, code, str(arguments.get("locale", "")) or None
        )

    def _number_format_details(self, cell: Any) -> dict[str, Any]:
        properties = self._require_document().getNumberFormats().getByKey(
            int(cell.NumberFormat)
        )
        code = str(properties.FormatString)
        positive = code.split(";", 1)[0]
        integer, _, fractional = positive.partition(".")
        locale = properties.Locale
        locale_text = (
            "English (USA)"
            if str(locale.Language).lower() == "en"
            and str(locale.Country).upper() == "US"
            else (
                "[None]"
                if not str(locale.Language)
                else str(locale.Language)
                + (f" ({locale.Country})" if str(locale.Country) else "")
            )
        )
        return {
            "category": "Number",
            "locale": locale_text,
            "decimal_places": str(sum(ch in {"0", "#"} for ch in fractional)),
            "leading_zeroes": str(integer.count("0")),
            "negative_numbers_red": "[RED]" in code.upper(),
            "thousands_separator": "," in integer,
            "format_code": code,
            "text": code,
        }

    def _cell_format_operation(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        if operation == "set_background_color_after_selection_move":
            row = int(arguments.get("rows", 0))
            cell = self._active_sheet().getCellByPosition(0, row)
            cell.CellBackColor = int(arguments["color"])
            return
        cell = self._cell(arguments)
        uno = self._load_uno()
        if operation == "set_cell_alignment":
            cell.HoriJustify = uno.Enum(
                "com.sun.star.table.CellHoriJustify",
                str(arguments.get("horizontal_alignment", "STANDARD")).upper(),
            )
            cell.VertJustify = uno.Enum(
                "com.sun.star.table.CellVertJustify",
                str(arguments.get("vertical_alignment", "STANDARD")).upper(),
            )
            cell.ParaIndent = int(cell.ParaIndent) + 100 * int(
                arguments.get("indent_increment_steps", 0)
            )
            cell.Orientation = uno.Enum(
                "com.sun.star.table.CellOrientation",
                "STACKED" if bool(arguments.get("vertically_stacked")) else "STANDARD",
            )
            cell.IsTextWrapped = bool(arguments.get("wrap_text"))
            cell.ParaIsHyphenation = bool(arguments.get("hyphenation"))
            cell.WritingMode = 0
        elif operation == "enable_forbidden_character_rules":
            cell.ParaIsForbiddenRules = bool(arguments.get("enabled"))
        elif operation == "toggle_format_options":
            protection = cell.CellProtection
            for option in arguments.get("options", []):
                name = {
                    "hide_formula": "IsFormulaHidden",
                    "hide_all": "IsHidden",
                    "hide_when_printing": "IsPrintHidden",
                }.get(str(option))
                if name is None:
                    raise ConnectorError("unsupported Calc protection option")
                setattr(protection, name, not bool(getattr(protection, name)))
            cell.CellProtection = protection
        elif operation == "set_font_effects":
            effects = arguments.get("effects")
            if not isinstance(effects, Mapping):
                raise ConnectorError("Calc font effects must be source-bound")
            cell.CharRelief = 1 if effects.get("relief") == "Embossed" else 0
            cell.CharOverline = 1 if effects.get("overline") == "Single" else 0
            cell.CharStrikeout = 1 if effects.get("strikeout") == "Single" else 0
            cell.CharUnderline = 1 if effects.get("underline") == "Single" else 0
            emphasis = 1 if effects.get("emphasis") == "Dot" else 0
            if effects.get("emphasis_position") == "Below text":
                emphasis = 11 if emphasis else 0
            cell.CharEmphasis = emphasis
        elif operation == "set_script_font_properties":
            for prefix, suffix in (
                ("western", ""),
                ("east_asian", "Asian"),
                ("complex_text", "Complex"),
            ):
                setattr(cell, "CharHeight" + suffix, float(arguments[f"{prefix}_size"]))
                locale = uno.createUnoStruct("com.sun.star.lang.Locale")
                language = str(arguments.get(f"{prefix}_language", "[None]"))
                locale.Language = "zxx" if language == "[None]" else language
                setattr(cell, "CharLocale" + suffix, locale)
        elif operation in {"decrement_rotation_angle", "increment_rotation_angle"}:
            delta = 500 * int(arguments.get("steps", 0))
            if operation == "decrement_rotation_angle":
                delta = -delta
            cell.RotateAngle = (int(cell.RotateAngle) + delta) % 36000
        else:
            raise ConnectorError(f"unsupported Calc cell-format operation: {operation}")

    def _format_all_borders(self, arguments: Mapping[str, Any]) -> None:
        width = self._length_in_hundredth_mm(arguments["line_width"])
        uno = self._load_uno()
        line = uno.createUnoStruct("com.sun.star.table.BorderLine2")
        line.Color = 0
        line.InnerLineWidth = 0
        line.OuterLineWidth = width
        line.LineDistance = 0
        line.LineStyle = 0
        sheets = self._require_document().getSheets()
        for index in range(sheets.getCount()):
            sheet = sheets.getByIndex(index)
            target = sheet.getCellRangeByPosition(0, 0, 1023, 1048575)
            border = target.TableBorder2
            for name in (
                "TopLine",
                "BottomLine",
                "LeftLine",
                "RightLine",
                "HorizontalLine",
                "VerticalLine",
            ):
                setattr(border, name, line)
                setattr(border, f"Is{name}Valid", True)
            target.TableBorder2 = border

    def _row_height_adjust(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        sheet = self._active_sheet()
        if operation == "set_optimal_row_height":
            cell = str(arguments.get("cell", ""))
            if not cell:
                raise ConnectorError("Calc optimal row height requires a cell")
            row = sheet.getCellRangeByName(cell).getCellAddress().Row
            sheet.getRows().getByIndex(row).OptimalHeight = True
        else:
            raise ConnectorError(
                f"unsupported persisted Calc row-height operation: {operation}"
            )

    def _content_operation(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        cell = self._cell(arguments)
        if operation == "delete_cell_contents":
            uno = self._load_uno()
            flags = sum(
                int(
                    uno.getConstantByName(
                        f"com.sun.star.sheet.CellFlags.{name}"
                    )
                )
                for name in ("VALUE", "DATETIME", "STRING", "FORMULA")
            )
            cell.clearContents(flags)
        elif operation == "set_cell_content":
            content = arguments.get("content")
            if not isinstance(content, str):
                raise ConnectorError("Calc cell content must be source-bound text")
            cell.setFormula(content)
        elif operation == "delete_previous_word_in_cell_edit":
            initial_text = arguments.get("initial_text")
            left_count = arguments.get("caret_left_count")
            if (
                not isinstance(initial_text, str)
                or isinstance(left_count, bool)
                or not isinstance(left_count, int)
                or left_count < 0
            ):
                raise ConnectorError(
                    "Calc word deletion requires source-bound text and caret offset"
                )
            caret = len(initial_text) - left_count
            if caret < 0:
                raise ConnectorError("Calc caret offset exceeds cell text")
            uno = self._load_uno()
            word_type = int(
                uno.getConstantByName(
                    "com.sun.star.i18n.WordType.ANYWORD_IGNOREWHITESPACES"
                )
            )
            locale = cell.CharLocale
            boundary = self._service(
                "com.sun.star.i18n.BreakIterator"
            ).previousWord(initial_text, caret, locale, word_type)
            start = int(boundary.startPos)
            if start < 0 or start > caret:
                raise ConnectorError("Calc break iterator found no previous word")
            cell.setString(initial_text[:start] + initial_text[caret:])
        else:
            raise ConnectorError(
                f"unsupported persisted Calc content operation: {operation}"
            )
        calculate = getattr(self._require_document(), "calculateAll", None)
        if callable(calculate):
            calculate()

    def _source_range(self, arguments: Mapping[str, Any], name: str = "range") -> tuple[Any, Any]:
        reference = arguments.get(name)
        if not isinstance(reference, str) or not reference:
            raise ConnectorError(f"Calc {name} must be source-bound")
        if "." in reference:
            sheet, address = self._statistics_range(reference)
            return (
                sheet,
                sheet.getCellRangeByPosition(
                    address.StartColumn,
                    address.StartRow,
                    address.EndColumn,
                    address.EndRow,
                ),
            )
        sheet = self._sheet(arguments)
        return sheet, sheet.getCellRangeByName(reference)

    def _series_operation(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        if operation == "set_start_value":
            value = arguments.get("value")
            if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                raise ConnectorError("Calc series start value must be source-bound")
            self._cell(arguments).setFormula(str(value))
            return
        if operation == "apply_autofill":
            values = arguments.get("custom_list_values")
            if (
                not isinstance(values, list)
                or not values
                or not all(
                    isinstance(row, list)
                    and len(row) == 1
                    and isinstance(row[0], str)
                    for row in values
                )
            ):
                raise ConnectorError("Calc custom list must be a one-column string matrix")
            list_value = ",".join(row[0] for row in values)
            settings = self._service("com.sun.star.sheet.GlobalSheetSettings")
            user_lists = list(settings.UserLists)
            if list_value not in user_lists:
                settings.UserLists = tuple([*user_lists, list_value])
            sheet, source = self._source_range(arguments, "custom_list_source_range")
            source.setDataArray(tuple(tuple(row) for row in values))
            clear_range = arguments.get("clear_range")
            if not isinstance(clear_range, str) or not clear_range:
                raise ConnectorError("Calc custom-list clear range is missing")
            uno = self._load_uno()
            content_flags = sum(
                int(
                    uno.getConstantByName(
                        f"com.sun.star.sheet.CellFlags.{name}"
                    )
                )
                for name in ("VALUE", "DATETIME", "STRING", "FORMULA")
            )
            sheet.getCellRangeByName(clear_range).clearContents(content_flags)
            seed_cell = arguments.get("seed_cell")
            seed_value = arguments.get("seed_value")
            fill_range = arguments.get("fill_range")
            if not all(
                isinstance(value, str) and value
                for value in (seed_cell, seed_value, fill_range)
            ):
                raise ConnectorError("Calc custom-list autofill target is incomplete")
            sheet.getCellRangeByName(seed_cell).setString(seed_value)
            target = sheet.getCellRangeByName(fill_range)
            address = target.getRangeAddress()
            direction = "TO_BOTTOM" if (
                address.StartColumn == address.EndColumn
            ) else "TO_RIGHT"
            target.fillAuto(
                uno.Enum("com.sun.star.sheet.FillDirection", direction), 1
            )
            return
        if operation not in {"fill_selected_range", "fill_linear_series"}:
            raise ConnectorError(f"unsupported Calc series operation: {operation}")
        _sheet, target = self._source_range(arguments)
        address = target.getRangeAddress()
        start_value = float(arguments["start_value"])
        count = (
            address.EndRow - address.StartRow + 1
            if address.StartColumn == address.EndColumn
            else address.EndColumn - address.StartColumn + 1
        )
        increment = arguments.get("increment")
        end_value = arguments.get("end_value")
        if increment in {None, ""}:
            if end_value in {None, ""} or count < 2:
                raise ConnectorError(
                    "Calc blank series increment requires an end value and multiple cells"
                )
            step = (float(end_value) - start_value) / (count - 1)
        else:
            step = float(increment)
        if end_value in {None, ""}:
            end = start_value + step * (count - 1)
        else:
            end = float(end_value)
        direction_name = str(arguments.get("direction", "down")).lower()
        direction = {
            "down": "TO_BOTTOM",
            "up": "TO_TOP",
            "right": "TO_RIGHT",
            "left": "TO_LEFT",
        }.get(direction_name)
        if direction is None:
            raise ConnectorError(f"unsupported Calc series direction: {direction_name}")
        if direction == "TO_BOTTOM":
            origin = target.getCellByPosition(0, 0)
        elif direction == "TO_TOP":
            origin = target.getCellByPosition(0, address.EndRow - address.StartRow)
        elif direction == "TO_RIGHT":
            origin = target.getCellByPosition(0, 0)
        else:
            origin = target.getCellByPosition(address.EndColumn - address.StartColumn, 0)
        origin.setValue(start_value)
        uno = self._load_uno()
        target.fillSeries(
            uno.Enum("com.sun.star.sheet.FillDirection", direction),
            uno.Enum("com.sun.star.sheet.FillMode", "LINEAR"),
            uno.Enum("com.sun.star.sheet.FillDateMode", "FILL_DATE_DAY"),
            step,
            end,
        )

    def _degenerate_uniform_fill(self, arguments: Mapping[str, Any]) -> None:
        if str(arguments.get("distribution", "")) != "Uniform":
            raise ConnectorError(
                "public UNO adapter currently supports only degenerate Uniform ranges"
            )
        minimum = float(arguments["minimum"])
        maximum = float(arguments["maximum"])
        if minimum != maximum:
            raise ConnectorError(
                "non-degenerate random generation has no qualified public UNO bridge"
            )
        _sheet, target = self._source_range(arguments)
        address = target.getRangeAddress()
        rows = address.EndRow - address.StartRow + 1
        columns = address.EndColumn - address.StartColumn + 1
        target.setDataArray(
            tuple(tuple(minimum for _ in range(columns)) for _ in range(rows))
        )

    def _consolidation_source_address(self, reference: Any) -> Any:
        if not isinstance(reference, str) or not reference:
            raise ConnectorError("Calc consolidation source must be source-bound")
        document = self._require_document()
        get_names = getattr(document, "getNamedRanges", None)
        names = get_names() if callable(get_names) else document.NamedRanges
        if names.hasByName(reference):
            referred = names.getByName(reference).getReferredCells()
            if referred is None:
                raise ConnectorError(
                    f"Calc named consolidation range is unresolved: {reference}"
                )
            return referred.getRangeAddress()
        _sheet, target = self._source_range({"range": reference})
        return target.getRangeAddress()

    def _consolidation_operation(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        document = self._require_document()
        if operation == "remove_source_range_by_index":
            descriptor = document.createConsolidationDescriptor(False)
            sources = list(descriptor.getSources())
            index = arguments.get("index")
            if (
                isinstance(index, bool)
                or not isinstance(index, int)
                or index < 0
                or index >= len(sources)
            ):
                raise ConnectorError("Calc consolidation source index is invalid")
            sources.pop(index)
            descriptor.setSources(tuple(sources))
            document.consolidate(descriptor)
            return
        if operation not in {"apply_data_consolidation", "apply_consolidation"}:
            raise ConnectorError(
                f"unsupported Calc consolidation operation: {operation}"
            )
        source_ranges = arguments.get("source_ranges")
        destination = arguments.get(
            "destination", arguments.get("destination_cell")
        )
        if not isinstance(source_ranges, list) or not source_ranges:
            raise ConnectorError("Calc consolidation requires source ranges")
        if not isinstance(destination, str) or not destination:
            raise ConnectorError("Calc consolidation requires a destination")
        function = str(arguments.get("function", "")).upper()
        if function != "SUM":
            raise ConnectorError(
                f"unsupported Calc consolidation function: {function}"
            )
        descriptor = document.createConsolidationDescriptor(True)
        uno = self._load_uno()
        descriptor.setFunction(
            uno.Enum("com.sun.star.sheet.GeneralFunction", function)
        )
        descriptor.setSources(
            tuple(
                self._consolidation_source_address(reference)
                for reference in source_ranges
            )
        )
        _sheet, destination_range = self._source_range(
            {"range": destination}
        )
        destination_address = destination_range.getRangeAddress()
        output = uno.createUnoStruct("com.sun.star.table.CellAddress")
        output.Sheet = int(destination_address.Sheet)
        output.Column = int(destination_address.StartColumn)
        output.Row = int(destination_address.StartRow)
        descriptor.setStartOutputPosition(output)
        descriptor.setUseRowHeaders(
            bool(
                arguments.get(
                    "group_by_row_labels", arguments.get("use_row_labels", False)
                )
            )
        )
        descriptor.setUseColumnHeaders(
            bool(arguments.get("group_by_column_labels", False))
        )
        descriptor.setInsertLinks(False)
        document.consolidate(descriptor)

    @staticmethod
    def _set_source_cells(sheet: Any, rows: Any) -> None:
        if rows is None:
            return
        if not isinstance(rows, list) or not all(
            isinstance(row, Mapping)
            and isinstance(row.get("cell"), str)
            and row.get("cell")
            and isinstance(row.get("content"), str)
            for row in rows
        ):
            raise ConnectorError("Calc source-cell bindings are invalid")
        for row in rows:
            sheet.getCellRangeByName(str(row["cell"])).setFormula(
                str(row["content"])
            )

    def _multiple_operations(self, arguments: Mapping[str, Any]) -> None:
        sheet = self._sheet(arguments)
        for name in ("formula_input_cells", "column_input_values", "source_cells"):
            self._set_source_cells(sheet, arguments.get(name))
        calculate = getattr(self._require_document(), "calculateAll", None)
        if callable(calculate):
            calculate()
        formula_reference = arguments.get(
            "formulas_range", arguments.get("formula_cell")
        )
        if not isinstance(formula_reference, str) or not formula_reference:
            raise ConnectorError("Calc multiple operations require formula cells")
        formulas = sheet.getCellRangeByName(formula_reference)
        column_input = sheet.getCellRangeByName(
            str(arguments["column_input_cell"])
        )
        target = sheet.getCellRangeByName(str(arguments["target_range"]))
        uno = self._load_uno()
        unused = uno.createUnoStruct("com.sun.star.table.CellAddress")
        target.setTableOperation(
            formulas.getRangeAddress(),
            uno.Enum("com.sun.star.sheet.TableOperationMode", "COLUMN"),
            column_input.getCellAddress(),
            unused,
        )

    def _goal_seek(self, arguments: Mapping[str, Any]) -> None:
        document = self._require_document()
        formula = self._cell({"cell": arguments["formula_cell"]})
        variable = self._cell({"cell": arguments["variable_cell"]})
        target = str(arguments["target_value"])
        result = document.seekGoal(
            formula.getCellAddress(), variable.getCellAddress(), target
        )
        variable.setValue(float(result.Result))
        calculate = getattr(document, "calculateAll", None)
        if callable(calculate):
            calculate()

    @staticmethod
    def _filter_numeric_value(value: Any) -> float | None:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        if not isinstance(value, str):
            return None
        text = value.strip()
        try:
            return float(text[:-1]) / 100.0 if text.endswith("%") else float(text)
        except ValueError:
            return None

    @staticmethod
    def _filter_field_index(field: Any, headers: list[str]) -> int:
        if isinstance(field, int) and not isinstance(field, bool):
            if 0 <= field < len(headers):
                return field
            raise ConnectorError("Calc filter field index is outside the range")
        if not isinstance(field, str) or not field.strip():
            raise ConnectorError("Calc filter field must be source-bound")
        text = field.strip()
        for index, header in enumerate(headers):
            if text.casefold() == header.casefold():
                return index
        match = re.fullmatch(r"(?:Column\s+)?([A-Z]+)", text, re.IGNORECASE)
        if match is not None:
            number = 0
            for character in match.group(1).upper():
                number = number * 26 + ord(character) - 64
            index = number - 1
            if 0 <= index < len(headers):
                return index
        raise ConnectorError(f"Calc filter field does not exist: {field}")

    def _standard_filter_operation(self, arguments: Mapping[str, Any]) -> None:
        normalized_arguments = dict(arguments)
        if "source_range" in normalized_arguments and "range" not in normalized_arguments:
            normalized_arguments["range"] = normalized_arguments["source_range"]
        sheet, target = self._source_range(normalized_arguments)
        cells = arguments.get("cells")
        if cells is not None:
            if not isinstance(cells, list):
                raise ConnectorError("Calc filter source cells must be a list")
            for item in cells:
                if (
                    not isinstance(item, Mapping)
                    or not isinstance(item.get("cell"), str)
                    or "value" not in item
                ):
                    raise ConnectorError("Calc filter source cell binding is invalid")
                sheet.getCellRangeByName(str(item["cell"])).setFormula(
                    str(item["value"])
                )
        address = target.getRangeAddress()
        headers = [
            str(sheet.getCellByPosition(column, address.StartRow).getString())
            for column in range(address.StartColumn, address.EndColumn + 1)
        ]
        operation = str(arguments.get("operation", ""))
        criteria = arguments.get("criteria")
        if operation == "copy_standard_filter_result":
            first_index = arguments.get("criterion_1_index")
            second_index = arguments.get("criterion_2_index")
            if (
                isinstance(first_index, bool)
                or not isinstance(first_index, int)
                or isinstance(second_index, bool)
                or not isinstance(second_index, int)
                or first_index < 1
                or second_index <= first_index
            ):
                raise ConnectorError("Calc copied-filter criterion order is invalid")
            criteria = [
                {
                    "field": arguments.get("criterion_1_field"),
                    "value": arguments.get("criterion_1_value"),
                    "condition": "=",
                    "connector": "AND",
                },
                {
                    "field": arguments.get("criterion_2_field"),
                    "value": arguments.get("criterion_2_value"),
                    "condition": "=",
                    "connector": arguments.get("criterion_2_connector"),
                },
            ]
        if criteria is None:
            criteria = [
                {
                    "field": arguments.get("field"),
                    "condition": arguments.get(
                        "condition", arguments.get("operator", "=")
                    ),
                    "value": arguments.get(
                        "value", arguments.get("criterion_value")
                    ),
                }
            ]
        if not isinstance(criteria, list) or not criteria:
            raise ConnectorError("Calc standard filter criteria are invalid")
        uno = self._load_uno()
        fields = []
        use_regex = bool(arguments.get("regular_expression", False))
        for index, criterion in enumerate(criteria):
            if not isinstance(criterion, Mapping):
                raise ConnectorError("Calc standard filter criterion is invalid")
            field_index = self._filter_field_index(criterion.get("field"), headers)
            value = criterion.get("value")
            condition = str(criterion.get("condition", "=")).strip()
            normalized = condition.casefold()
            operator = {
                "=": "EQUAL",
                "equal": "EQUAL",
                "<>": "NOT_EQUAL",
                "!=": "NOT_EQUAL",
                "not equal": "NOT_EQUAL",
                ">": "GREATER",
                ">=": "GREATER_EQUAL",
                "<": "LESS",
                "<=": "LESS_EQUAL",
            }.get(normalized)
            string_value = str(value if value is not None else "")
            if operator is None:
                patterns = {
                    "begins with": ("EQUAL", f"^{re.escape(string_value)}.*"),
                    "contains": ("EQUAL", f".*{re.escape(string_value)}.*"),
                    "ends with": ("EQUAL", f".*{re.escape(string_value)}$"),
                    "does not begin with": (
                        "NOT_EQUAL",
                        f"^{re.escape(string_value)}.*",
                    ),
                    "does not contain": (
                        "NOT_EQUAL",
                        f".*{re.escape(string_value)}.*",
                    ),
                    "does not end with": (
                        "NOT_EQUAL",
                        f".*{re.escape(string_value)}$",
                    ),
                }
                if normalized not in patterns:
                    raise ConnectorError(
                        f"unsupported Calc standard filter condition: {condition}"
                    )
                operator, string_value = patterns[normalized]
                use_regex = True
            numeric = None if use_regex else self._filter_numeric_value(value)
            field_record = uno.createUnoStruct(
                "com.sun.star.sheet.TableFilterField"
            )
            field_record.Connection = uno.Enum(
                "com.sun.star.sheet.FilterConnection",
                str(criterion.get("connector", "AND" if index else "AND")).upper(),
            )
            field_record.Field = field_index
            field_record.Operator = uno.Enum(
                "com.sun.star.sheet.FilterOperator", operator
            )
            field_record.IsNumeric = numeric is not None
            if numeric is not None:
                field_record.NumericValue = numeric
            else:
                field_record.StringValue = string_value
            fields.append(field_record)
        descriptor = target.createFilterDescriptor(True)
        descriptor.ContainsHeader = bool(arguments.get("contains_header", True))
        descriptor.IsCaseSensitive = bool(arguments.get("case_sensitive", False))
        descriptor.UseRegularExpressions = use_regex
        descriptor.setFilterFields(tuple(fields))
        if operation == "copy_standard_filter_result":
            destination = arguments.get("destination")
            if not isinstance(destination, str) or not destination:
                raise ConnectorError("Calc copied-filter destination is incomplete")
            match = re.fullmatch(
                r"(?:(?:\$?'?([^'.]+)'?)\.)?\$?([A-Za-z]+)\$?([1-9][0-9]*)",
                destination,
            )
            if match is None:
                raise ConnectorError("Calc copied-filter destination is not an A1 cell")
            sheet_name, column, row = match.groups()
            destination_sheet = sheet
            if sheet_name is not None:
                sheets = self._require_document().getSheets()
                if not sheets.hasByName(sheet_name):
                    raise ConnectorError(
                        f"Calc copied-filter destination sheet does not exist: {sheet_name}"
                    )
                destination_sheet = sheets.getByName(sheet_name)
            destination_cell = destination_sheet.getCellRangeByName(
                f"{column.upper()}{row}"
            )
            descriptor.CopyOutputData = True
            descriptor.SaveOutputPosition = True
            descriptor.OutputPosition = destination_cell.getCellAddress()
        target.filter(descriptor)

    def _subtotal_operation(self, arguments: Mapping[str, Any]) -> None:
        sheet, target = self._source_range(arguments)
        operation = str(arguments.get("operation", ""))
        if operation == "apply_existing_dialog_configuration":
            descriptor = target.createSubTotalDescriptor(False)
            target.applySubTotals(descriptor, True)
            return
        if operation == "configure_and_apply":
            address = target.getRangeAddress()
            headers = [
                str(sheet.getCellByPosition(column, address.StartRow).getString())
                for column in range(address.StartColumn, address.EndColumn + 1)
            ]
            group_by = arguments.get("group_by")
            subtotal_index = arguments.get("selected_column_entry_index")
            if (
                group_by not in headers
                or isinstance(subtotal_index, bool)
                or not isinstance(subtotal_index, int)
                or subtotal_index < 0
                or subtotal_index >= len(headers)
            ):
                raise ConnectorError("Calc subtotal grouping is incomplete")
            descriptor = target.createSubTotalDescriptor(True)
            uno = self._load_uno()
            column = uno.createUnoStruct("com.sun.star.sheet.SubTotalColumn")
            column.Column = subtotal_index
            column.Function = uno.Enum(
                "com.sun.star.sheet.GeneralFunction", "SUM"
            )
            descriptor.addNew((column,), headers.index(str(group_by)))
            setter = getattr(descriptor, "setPropertyValue", None)
            if callable(setter):
                setter("BindFormatsToContent", True)
            target.applySubTotals(descriptor, True)
            return
        levels = arguments.get("levels")
        if not isinstance(levels, list) or not levels:
            raise ConnectorError("Calc subtotals require source-bound levels")
        address = target.getRangeAddress()
        headers = [
            str(sheet.getCellByPosition(column, address.StartRow).getString())
            for column in range(address.StartColumn, address.EndColumn + 1)
        ]
        if arguments.get("summary_below") is False:
            raise ConnectorError(
                "Calc public UNO subtotal descriptor does not expose summary-above placement"
            )
        descriptor = target.createSubTotalDescriptor(True)
        uno = self._load_uno()
        grouped_columns: dict[str, list[Any]] = {}
        for level in levels:
            if not isinstance(level, Mapping):
                raise ConnectorError("Calc subtotal level is invalid")
            group_by = level.get("group_by")
            subtotal_column = level.get("subtotal_column")
            if group_by not in headers or subtotal_column not in headers:
                raise ConnectorError("Calc subtotal headers do not exist in range")
            column = uno.createUnoStruct("com.sun.star.sheet.SubTotalColumn")
            column.Column = headers.index(str(subtotal_column))
            column.Function = uno.Enum(
                "com.sun.star.sheet.GeneralFunction", "SUM"
            )
            grouped_columns.setdefault(str(group_by), []).append(column)
        for group_by, columns in grouped_columns.items():
            descriptor.addNew(tuple(columns), headers.index(group_by))
        target.applySubTotals(descriptor, True)

    def _document_persist(self, arguments: Mapping[str, Any]) -> None:
        del arguments
        document = self._require_document()
        store = getattr(document, "store", None)
        if not callable(store):
            raise ConnectorError("Calc document exposes no public store operation")
        store()

    def _sheet_protection_cycle(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        sheet = self._sheet(arguments)
        if operation == "protect_unprotect_and_set_cell_text":
            protection_password = arguments.get("protection_password")
            unprotection_password = arguments.get("unprotection_password")
            if not all(
                isinstance(value, str) for value in (
                    protection_password,
                    unprotection_password,
                )
            ):
                raise ConnectorError("Calc sheet protection passwords are incomplete")
            sheet.protect(protection_password)
            sheet.unprotect(unprotection_password)
        elif operation != "cancel_protect_sheet_and_set_cell_text":
            raise ConnectorError(
                f"unsupported Calc sheet-protection operation: {operation}"
            )
        self._cell(arguments).setString(str(arguments["text"]))

    def _formula_correction_commit(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        cell = self._cell(arguments)
        if operation == "enter_formula_text_and_reject_correction":
            text = arguments.get("text")
            if not isinstance(text, str):
                raise ConnectorError("Calc rejected correction requires text")
            cell.setString(text)
        elif operation == "undo_reenter_and_accept_formula_correction":
            text = arguments.get("text")
            if not isinstance(text, str):
                raise ConnectorError("Calc accepted correction requires text")
            formula = text if text.startswith("=") else "=" + text
            formula = self._formula_correct_brackets(
                self._formula_ui_text_to_uno(formula)
            )
            cell.setFormula(formula)
        elif operation == "commit_formula_with_correction_response":
            formula = arguments.get("formula_text")
            response = arguments.get("correction_response")
            if not isinstance(formula, str) or not formula.startswith("="):
                raise ConnectorError("Calc correction commit requires formula text")
            if response not in {"yes", "no"}:
                raise ConnectorError("Calc correction response must be yes or no")
            formula = self._formula_ui_text_to_uno(formula)
            if response == "yes":
                formula = self._formula_correct_brackets(formula)
            cell.setFormula(formula)
        else:
            raise ConnectorError(
                f"unsupported Calc correction operation: {operation}"
            )
        calculate = getattr(self._require_document(), "calculateAll", None)
        if callable(calculate):
            calculate()

    def _statistics_matrix(self, arguments: Mapping[str, Any]) -> None:
        operation = str(arguments.get("operation", ""))
        function, label = {
            "run_correlation": ("CORREL", "Correlations"),
            "run_covariance": ("COVAR", "Covariances"),
            "calculate_covariance": ("COVAR", "Covariances"),
        }.get(operation, (None, None))
        if function is None or label is None:
            raise ConnectorError(
                f"unsupported Calc statistics matrix operation: {operation}"
            )
        input_sheet, input_address = self._statistics_range(
            arguments.get("input_range")
        )
        output_sheet, output_address = self._statistics_range(
            arguments.get("output_start_cell")
        )
        ranges = self._statistics_subranges(
            input_sheet, input_address, str(arguments.get("grouped_by"))
        )
        start_column = int(output_address.StartColumn)
        start_row = int(output_address.StartRow)
        output_sheet.getCellByPosition(start_column, start_row).setString(label)
        axis = "Column" if arguments.get("grouped_by") == "columns" else "Row"
        for index in range(len(ranges)):
            output_sheet.getCellByPosition(
                start_column + index + 1, start_row
            ).setString(f"{axis} {index + 1}")
            output_sheet.getCellByPosition(
                start_column, start_row + index + 1
            ).setString(f"{axis} {index + 1}")
        for first, first_range in enumerate(ranges):
            for second, second_range in enumerate(ranges):
                if second < first:
                    continue
                output_sheet.getCellByPosition(
                    start_column + first + 1,
                    start_row + second + 1,
                ).setFormula(
                    f"={function}({first_range};{second_range})"
                )
        calculate = getattr(self._require_document(), "calculateAll", None)
        if callable(calculate):
            calculate()

    def _sheet_cells(self, arguments: Mapping[str, Any]) -> Any:
        raw_table = arguments.get("table", arguments.get("sheet_index", 0))
        if isinstance(raw_table, Mapping):
            raw_table = raw_table.get("sheet_index", 0)
        if isinstance(raw_table, str):
            match = re.fullmatch(r"sheet_index[:_](\d+)", raw_table)
            if match is not None:
                raw_table = match.group(1)
        sheet = self._sheet({"table": raw_table})
        range_name = arguments.get("range")
        if range_name is not None:
            if not isinstance(range_name, str) or not range_name:
                raise ConnectorError("Calc sheet-cell range must be source-bound")
            address = sheet.getCellRangeByName(range_name).getRangeAddress()
        else:
            cursor = sheet.createCursor()
            cursor.gotoEndOfUsedArea(True)
            address = cursor.getRangeAddress()
        if (
            address.StartColumn == address.EndColumn
            and address.StartRow == address.EndRow
        ):
            cell = sheet.getCellByPosition(address.StartColumn, address.StartRow)
            get_type = getattr(cell, "getType", None)
            cell_type = str(get_type()).upper() if callable(get_type) else ""
            return (
                self._numeric(float(cell.getValue()))
                if "VALUE" in cell_type or "FORMULA" in cell_type
                else str(cell.getString())
            )
        return [
            [
                {
                    "formula": str(sheet.getCellByPosition(column, row).getFormula()),
                    "string": str(sheet.getCellByPosition(column, row).getString()),
                    "value": self._numeric(
                        float(sheet.getCellByPosition(column, row).getValue())
                    ),
                }
                for column in range(address.StartColumn, address.EndColumn + 1)
            ]
            for row in range(address.StartRow, address.EndRow + 1)
        ]

    @staticmethod
    def _uno_member(value: Any, name: str) -> Any:
        getter = getattr(value, f"get{name}", None)
        if callable(getter):
            return getter()
        return getattr(value, name)

    def _validation_state(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        validation = self._cell(arguments).Validation
        validation_type = str(
            getattr(self._uno_member(validation, "Type"), "value", self._uno_member(validation, "Type"))
        ).rsplit(".", 1)[-1].upper()
        formula1 = str(self._uno_member(validation, "Formula1"))
        allow = {
            "ANY": "All values",
            "WHOLE": "Integer",
            "DECIMAL": "Decimal",
            "DATE": "Date",
            "TIME": "Time",
            "TEXT_LEN": "Text length",
            "LIST": "Cell range" if formula1.startswith("$") else "List",
            "CUSTOM": "Custom",
        }.get(validation_type, validation_type)
        operator_value = self._uno_member(validation, "Operator")
        operator = str(getattr(operator_value, "value", operator_value)).rsplit(
            ".", 1
        )[-1].upper()
        condition = {
            "BETWEEN": "valid range",
            "NOT_BETWEEN": "invalid range",
            "EQUAL": "equal",
            "NOT_EQUAL": "not equal",
            "GREATER": "greater than",
            "LESS": "less than",
            "GREATER_EQUAL": "greater than or equal to",
            "LESS_EQUAL": "less than or equal to",
        }.get(operator, operator)
        alert = validation.ErrorAlertStyle
        alert_name = str(getattr(alert, "value", alert)).rsplit(".", 1)[-1].upper()
        list_entries = formula1
        if re.fullmatch(r'"(?:[^"]|"")*"(?:;"(?:[^"]|"")*")*', formula1):
            list_entries = "\n".join(
                item.replace('""', '"')
                for item in re.findall(r'"((?:[^"]|"")*)"', formula1)
            )
        return {
            "allow": allow,
            "formula": formula1.replace(";", ","),
            "source_range": formula1,
            "list_entries": list_entries,
            "criteria.allow_type": allow,
            "criteria.allow_empty": (
                "true" if bool(validation.IgnoreBlankCells) else "false"
            ),
            "criteria.condition": condition,
            "criteria.minimum": formula1,
            "criteria.maximum": str(self._uno_member(validation, "Formula2")),
            "input_help.enabled": (
                "true" if bool(validation.ShowInputMessage) else "false"
            ),
            "input_help.title": str(validation.InputTitle),
            "input_help.message": str(validation.InputMessage),
            "error_alert.action": {
                "STOP": "Stop",
                "WARNING": "Warning",
                "INFO": "Information",
                "MACRO": "Macro",
            }.get(alert_name, alert_name),
            "error_alert.title": str(validation.ErrorTitle),
            "error_alert.message": str(validation.ErrorMessage),
        }

    def _position_display(self, arguments: Mapping[str, Any]) -> str:
        document = self._require_document()
        if any(
            name in arguments
            for name in ("cell", "column", "column_index", "row", "row_index")
        ):
            address = self._cell(arguments).getCellAddress()
        else:
            controller = document.getCurrentController()
            selection = controller.getSelection()
            get_cell_address = getattr(selection, "getCellAddress", None)
            if callable(get_cell_address):
                address = get_cell_address()
            else:
                range_address = selection.getRangeAddress()
                address = type(
                    "CalcAddress",
                    (),
                    {
                        "Sheet": range_address.Sheet,
                        "Column": range_address.StartColumn,
                        "Row": range_address.StartRow,
                    },
                )()
        names = document.NamedRanges
        for name in names.getElementNames():
            referred = names.getByName(name).getReferredCells()
            if referred is None:
                continue
            target = referred.getRangeAddress()
            if (
                target.Sheet == address.Sheet
                and target.StartColumn <= address.Column <= target.EndColumn
                and target.StartRow <= address.Row <= target.EndRow
            ):
                return str(name)
        column = address.Column + 1
        label = ""
        while column:
            column, remainder = divmod(column - 1, 26)
            label = chr(65 + remainder) + label
        return f"{label}{address.Row + 1}"

    def _page_style(self) -> Any:
        document = self._require_document()
        get_families = getattr(document, "getStyleFamilies", None)
        families = (
            get_families() if callable(get_families) else document.StyleFamilies
        )
        page_styles = families.getByName("PageStyles")
        name = str(self._active_sheet().PageStyle)
        return page_styles.getByName(name)

    @staticmethod
    def _range_text(address: Any, *, rows: bool = False) -> str:
        if rows:
            return (
                f"${address.StartRow + 1}"
                if address.StartRow == address.EndRow
                else f"${address.StartRow + 1}:${address.EndRow + 1}"
            )
        def column_name(index: int) -> str:
            value = index + 1
            result = ""
            while value:
                value, remainder = divmod(value - 1, 26)
                result = chr(65 + remainder) + result
            return result
        start = f"${column_name(address.StartColumn)}${address.StartRow + 1}"
        end = f"${column_name(address.EndColumn)}${address.EndRow + 1}"
        return start if start == end else f"{start}:{end}"

    def _print_settings(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        sheet = self._active_sheet()
        print_areas = tuple(sheet.getPrintAreas())
        area = ";".join(self._range_text(item) for item in print_areas)
        rows = (
            self._range_text(sheet.getTitleRows(), rows=True)
            if sheet.getPrintTitleRows()
            else ""
        )
        columns_address = sheet.getTitleColumns()
        columns = ""
        if sheet.getPrintTitleColumns():
            start = self._range_text(columns_address).split("$", 2)[1]
            end = self._range_text(columns_address).rsplit("$", 2)[-2]
            columns = f"${start.rstrip('0123456789')}"
            if start.rstrip("0123456789") != end.rstrip("0123456789"):
                columns += f":${end.rstrip('0123456789')}"
        values = {
            "print_area.range": area,
            "print_area.selection_entry_text": (
                "- selection -" if print_areas else "- entire sheet -"
            ),
            "print_titles.repeating_rows": rows,
            "print_titles.repeating_columns": columns,
            "print_area_range": area,
            "print_area_mode": "- selection -" if print_areas else "- entire sheet -",
            "repeating_rows": rows,
            "repeating_columns": columns,
        }
        field = arguments.get("field")
        if isinstance(field, str) and field in values:
            projection = (
                "selected_entry_text"
                if field == "print_area_mode"
                else "text"
            )
            values[projection] = values[field]
        return values

    @staticmethod
    def _set_uno_member(value: Any, name: str, member: Any) -> None:
        setter = getattr(value, f"set{name}", None)
        if callable(setter):
            setter(member)
        else:
            setattr(value, name, member)

    def _current_region(self, sheet: Any, anchor: str) -> Any:
        cell = sheet.getCellRangeByName(anchor)
        cursor = sheet.createCursorByRange(cell)
        cursor.collapseToCurrentRegion()
        address = cursor.getRangeAddress()
        return sheet.getCellRangeByPosition(
            address.StartColumn,
            address.StartRow,
            address.EndColumn,
            address.EndRow,
        )

    def _sort_target(self, sheet: Any, arguments: Mapping[str, Any]) -> Any:
        range_name = arguments.get("range")
        if isinstance(range_name, str) and range_name:
            return sheet.getCellRangeByName(range_name)
        anchor = arguments.get("anchor_cell", arguments.get("cell"))
        if not isinstance(anchor, str) or not anchor:
            for name in (
                "sales_column_cell",
                "product_column_cell",
                "salesman_column_cell",
                "region_column_cell",
            ):
                candidate = arguments.get(name)
                if isinstance(candidate, str) and candidate:
                    anchor = candidate
                    break
        if not isinstance(anchor, str) or not anchor:
            controller = self._require_document().getCurrentController()
            get_selection = getattr(controller, "getSelection", None)
            selection = (
                get_selection()
                if callable(get_selection)
                else getattr(controller, "Selection", None)
            )
            if selection is not None:
                get_count = getattr(selection, "getCount", None)
                if callable(get_count) and int(get_count()) > 0:
                    selection = selection.getByIndex(0)
                get_range_address = getattr(selection, "getRangeAddress", None)
                if callable(get_range_address):
                    address = get_range_address()
                    anchor = self._a1_name(
                        int(address.StartColumn), int(address.StartRow)
                    )
                else:
                    get_cell_address = getattr(selection, "getCellAddress", None)
                    if callable(get_cell_address):
                        address = get_cell_address()
                        anchor = self._a1_name(address.Column, address.Row)
        if not isinstance(anchor, str) or not anchor:
            anchor = "A1"
        return self._current_region(sheet, anchor)

    @staticmethod
    def _a1_name(column: int, row: int) -> str:
        if min(column, row) < 0:
            raise ConnectorError("Calc A1 coordinates must be non-negative")
        label = ""
        value = column + 1
        while value:
            value, remainder = divmod(value - 1, 26)
            label = chr(ord("A") + remainder) + label
        return f"{label}{row + 1}"

    def _sort_key_index(
        self,
        sheet: Any,
        target: Any,
        arguments: Mapping[str, Any],
        *,
        sort_columns: bool,
        anchor_override: str | None = None,
    ) -> int:
        address = target.getRangeAddress()
        width = int(address.EndColumn - address.StartColumn + 1)
        height = int(address.EndRow - address.StartRow + 1)
        limit = height if sort_columns else width

        def validated(index: int) -> int:
            if index < 0 or index >= limit:
                raise ConnectorError("Calc sort key is outside the source range")
            return index

        anchor = anchor_override or arguments.get(
            "anchor_cell", arguments.get("cell")
        )
        if isinstance(anchor, str) and anchor:
            cell_address = sheet.getCellRangeByName(anchor).getCellAddress()
            return validated(int(
                cell_address.Row - address.StartRow
                if sort_columns
                else cell_address.Column - address.StartColumn
            ))
        tab_count = arguments.get("tab_count")
        if isinstance(tab_count, int) and not isinstance(tab_count, bool):
            return validated(int(tab_count % limit))
        key = arguments.get("sort_key")
        if isinstance(key, str) and key and key != "- undefined -":
            column_match = re.fullmatch(r"(?:Column\s+)?([A-Za-z]+)", key)
            if column_match is not None and not sort_columns:
                column = sheet.getCellRangeByName(
                    f"{column_match.group(1).upper()}1"
                ).getCellAddress().Column
                return validated(int(column - address.StartColumn))
            if sort_columns:
                for row in range(address.StartRow, address.EndRow + 1):
                    if str(sheet.getCellByPosition(address.StartColumn, row).getString()) == key:
                        return validated(int(row - address.StartRow))
            else:
                for column in range(address.StartColumn, address.EndColumn + 1):
                    if str(sheet.getCellByPosition(column, address.StartRow).getString()) == key:
                        return validated(int(column - address.StartColumn))
            raise ConnectorError(f"Calc sort key is absent from the source range: {key}")
        return validated(0)

    @staticmethod
    def _sort_contains_header(
        sheet: Any,
        target: Any,
        arguments: Mapping[str, Any],
        *,
        sort_columns: bool,
    ) -> bool:
        explicit = arguments.get("contains_header")
        if isinstance(explicit, bool):
            return explicit
        key = arguments.get("sort_key")
        if isinstance(key, str) and key and not key.startswith("Column "):
            return key != "- undefined -"
        if isinstance(arguments.get("tab_count"), int):
            return True
        if arguments.get("operation") == "natural_sort":
            return False
        address = target.getRangeAddress()
        if sort_columns:
            if address.StartColumn == address.EndColumn:
                return False
            first = [
                str(sheet.getCellByPosition(address.StartColumn, row).getType()).upper()
                for row in range(address.StartRow, address.EndRow + 1)
            ]
            second = [
                str(sheet.getCellByPosition(address.StartColumn + 1, row).getType()).upper()
                for row in range(address.StartRow, address.EndRow + 1)
            ]
        else:
            if address.StartRow == address.EndRow:
                return False
            first = [
                str(sheet.getCellByPosition(column, address.StartRow).getType()).upper()
                for column in range(address.StartColumn, address.EndColumn + 1)
            ]
            second = [
                str(sheet.getCellByPosition(column, address.StartRow + 1).getType()).upper()
                for column in range(address.StartColumn, address.EndColumn + 1)
            ]
        return bool(first) and all("TEXT" in item for item in first) and any(
            left != right for left, right in zip(first, second)
        )

    def _sort_range(
        self,
        sheet: Any,
        target: Any,
        *,
        ascending: bool,
        field_index: int = 0,
        contains_header: bool = False,
        sort_columns: bool = False,
        number_behavior: str,
        include_formats: bool,
        include_annotations: bool,
    ) -> None:
        range_address = target.getRangeAddress()
        row_signatures: list[tuple[str, ...]] = []
        row_annotations: list[tuple[str, ...]] = []
        annotations = None
        if include_annotations:
            annotations = sheet.getAnnotations()
            include_annotations = any(
                range_address.StartColumn
                <= annotations.getByIndex(index).getPosition().Column
                <= range_address.EndColumn
                and range_address.StartRow
                <= annotations.getByIndex(index).getPosition().Row
                <= range_address.EndRow
                for index in range(annotations.getCount())
            )
        if include_annotations:
            for row in range(range_address.StartRow, range_address.EndRow + 1):
                row_signatures.append(
                    tuple(
                        str(sheet.getCellByPosition(column, row).getString())
                        for column in range(
                            range_address.StartColumn, range_address.EndColumn + 1
                        )
                    )
                )
                row_annotations.append(
                    tuple(
                        str(
                            sheet.getCellByPosition(column, row)
                            .getAnnotation()
                            .getString()
                        )
                        for column in range(
                            range_address.StartColumn, range_address.EndColumn + 1
                        )
                    )
                )
        descriptor = list(target.createSortDescriptor())
        field = self._load_uno().createUnoStruct(
            "com.sun.star.table.TableSortField"
        )
        if field_index < 0:
            raise ConnectorError("Calc sort field index must be non-negative")
        field.Field = field_index
        field.IsAscending = ascending
        field.IsCaseSensitive = False
        field.FieldType = self._load_uno().Enum(
            "com.sun.star.table.TableSortFieldType", "AUTOMATIC"
        )
        updates = {
            "SortFields": self._load_uno().Any(
                "[]com.sun.star.table.TableSortField", (field,)
            ),
            "ContainsHeader": contains_header,
            "IsSortColumns": sort_columns,
            "BindFormatsToContent": include_formats,
            "NumberBehavior": self._load_uno().getConstantByName(
                "com.sun.star.sheet.SortNumberBehavior."
                + ("DOUBLE" if number_behavior == "double" else "ALPHA_NUMERIC")
            ),
        }
        descriptor_names = {property_value.Name for property_value in descriptor}
        if not {"SortFields", "IsSortColumns"} <= descriptor_names:
            raise ConnectorError(
                "LibreOffice runtime does not expose TableSortDescriptor2"
            )
        if number_behavior == "double" and "NumberBehavior" not in descriptor_names:
            raise ConnectorError(
                "LibreOffice runtime does not expose public natural-sort semantics"
            )
        for property_value in descriptor:
            if property_value.Name in updates:
                property_value.Value = updates[property_value.Name]
        target.sort(
            tuple(
                property_value
                for property_value in descriptor
                if property_value.Name in updates
            )
        )
        if not include_annotations:
            return
        rows_by_signature: dict[tuple[str, ...], list[int]] = {}
        for old_index, signature in enumerate(row_signatures):
            rows_by_signature.setdefault(signature, []).append(old_index)
        old_row_for_new: list[int] = []
        for row in range(range_address.StartRow, range_address.EndRow + 1):
            signature = tuple(
                str(sheet.getCellByPosition(column, row).getString())
                for column in range(
                    range_address.StartColumn, range_address.EndColumn + 1
                )
            )
            candidates = rows_by_signature.get(signature, [])
            if not candidates:
                raise ConnectorError(
                    "Calc sort cannot preserve annotations because a sorted "
                    "row has no source-state identity"
                )
            old_row_for_new.append(candidates.pop(0))
        if annotations is None:
            raise ConnectorError("Calc annotation collection disappeared during sort")
        for index in range(annotations.getCount() - 1, -1, -1):
            position = annotations.getByIndex(index).getPosition()
            if (
                range_address.StartColumn
                <= position.Column
                <= range_address.EndColumn
                and range_address.StartRow
                <= position.Row
                <= range_address.EndRow
            ):
                annotations.removeByIndex(index)
        for new_offset, old_index in enumerate(old_row_for_new):
            row = range_address.StartRow + new_offset
            for column_offset, text in enumerate(row_annotations[old_index]):
                if not text:
                    continue
                column = range_address.StartColumn + column_offset
                position = sheet.getCellByPosition(column, row).getCellAddress()
                annotations.insertNew(position, text)

    @staticmethod
    def _pivot_item_hidden(item: Any) -> bool:
        getter = getattr(item, "getPropertyValue", None)
        value = getter("IsHidden") if callable(getter) else getattr(item, "IsHidden")
        return bool(value)

    @staticmethod
    def _set_pivot_item_hidden(item: Any, hidden: bool) -> None:
        setter = getattr(item, "setPropertyValue", None)
        if callable(setter):
            setter("IsHidden", bool(hidden))
        elif hasattr(item, "IsHidden"):
            item.IsHidden = bool(hidden)
        else:
            raise ConnectorError("Calc pivot item exposes no public IsHidden property")

    def _pivot_table_field_at(
        self, sheet: Any, *, column_index: int, row_index: int
    ) -> tuple[Any, Any]:
        if column_index < 0 or row_index < 0:
            raise ConnectorError("Calc pivot header coordinates must be non-negative")
        address = sheet.getCellByPosition(column_index, row_index).getCellAddress()
        tables = sheet.getDataPilotTables()
        diagnostics = []
        for name in tables.getElementNames():
            table = tables.getByName(name)
            output = table.getOutputRange()
            output_tuple = (
                int(output.StartColumn),
                int(output.StartRow),
                int(output.EndColumn),
                int(output.EndRow),
            )
            if not (
                int(output.StartColumn) <= column_index <= int(output.EndColumn)
                and int(output.StartRow) <= row_index <= int(output.EndRow)
            ):
                diagnostics.append((str(name), output_tuple, "outside_output", None))
                continue
            position = table.getPositionData(address)
            position_type = int(getattr(position, "PositionType", -1))
            position_data = getattr(position, "PositionData", None)
            position_data = getattr(position_data, "value", position_data)
            dimension = getattr(position_data, "Dimension", None)
            diagnostics.append(
                (
                    str(name),
                    output_tuple,
                    str(position_type),
                    str(dimension),
                )
            )
            if isinstance(dimension, int) and not isinstance(dimension, bool) and dimension >= 0:
                fields = table.getDataPilotFields()
                if dimension >= int(fields.getCount()):
                    raise ConnectorError("Calc pivot header dimension is outside public fields")
                return table, fields.getByIndex(dimension)
            if position_type == 4 and row_index == int(output.StartRow):
                row_fields = table.getRowFields()
                offset = column_index - int(output.StartColumn)
                if 0 <= offset < int(row_fields.getCount()):
                    return table, row_fields.getByIndex(offset)
                column_fields = table.getColumnFields()
                column_offset = offset - int(row_fields.getCount())
                if 0 <= column_offset < int(column_fields.getCount()):
                    return table, column_fields.getByIndex(column_offset)
        raise ConnectorError(
            "Calc pivot header does not resolve to a public DataPilot field: "
            f"{diagnostics}"
        )

    @staticmethod
    def _pivot_filter_steps(arguments: Mapping[str, Any]) -> list[tuple[int, int, int]]:
        operation = str(arguments.get("operation", ""))
        names = (
            (("column_index", "row_index", "entry_index"),)
            if operation == "apply_pivot_filter"
            else (
                (
                    "column_six_index",
                    "column_six_row_index",
                    "column_six_entry_index",
                ),
                (
                    "column_five_index",
                    "column_five_row_index",
                    "column_five_entry_index",
                ),
            )
            if operation == "apply_pivot_filters"
            else ()
        )
        if not names:
            raise ConnectorError(f"unsupported Calc pivot-filter operation: {operation}")
        steps = []
        for column_name, row_name, entry_name in names:
            values = (
                arguments.get(column_name),
                arguments.get(row_name),
                arguments.get(entry_name),
            )
            if any(
                isinstance(value, bool) or not isinstance(value, int)
                for value in values
            ):
                raise ConnectorError("Calc pivot-filter indices must be source-bound integers")
            column, row, entry = (int(value) for value in values)
            if min(column, row, entry) < 0:
                raise ConnectorError("Calc pivot-filter indices must be non-negative")
            steps.append((column, row, entry))
        return steps

    def _pivot_filter_operation(self, arguments: Mapping[str, Any]) -> list[dict[str, Any]]:
        sheet = self._sheet(arguments)
        applied = []
        for column, row, entry_index in self._pivot_filter_steps(arguments):
            table, field = self._pivot_table_field_at(
                sheet, column_index=column, row_index=row
            )
            items = field.getItems()
            if entry_index >= int(items.getCount()):
                raise ConnectorError("Calc pivot-filter entry index is outside the field")
            get_field_name = getattr(field, "getName", None)
            item_names = []
            for item_index in range(int(items.getCount())):
                candidate = items.getByIndex(item_index)
                get_candidate_name = getattr(candidate, "getName", None)
                item_names.append(
                    str(get_candidate_name()) if callable(get_candidate_name) else ""
                )
            item = items.getByIndex(entry_index)
            before_hidden = self._pivot_item_hidden(item)
            self._set_pivot_item_hidden(item, not before_hidden)
            table.refresh()
            get_name = getattr(item, "getName", None)
            applied.append({
                "column_index": column,
                "row_index": row,
                "entry_index": entry_index,
                "field_name": str(get_field_name()) if callable(get_field_name) else "",
                "item_names": item_names,
                "item_name": str(get_name()) if callable(get_name) else "",
                "before_hidden": before_hidden,
                "after_hidden": not before_hidden,
            })
        return applied

    def execute(
        self, capability: str, arguments: Mapping[str, Any]
    ) -> ConnectorRecord:
        document = self._require_document()
        arguments = dict(arguments)
        if capability == "calc.sheet.insert":
            count = arguments.get("count")
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise ConnectorError("Calc sheet count must be a positive integer")
            sheets = document.getSheets()
            for _ in range(count):
                number = 1
                while sheets.hasByName(f"Sheet{number}"):
                    number += 1
                sheets.insertNewByName(f"Sheet{number}", sheets.getCount())
        elif capability == "calc.sheet.rename":
            new_name = arguments.get("new_name")
            if not isinstance(new_name, str) or not new_name:
                raise ConnectorError("Calc sheet name must be non-empty")
            active = self._active_sheet()
            current_name = arguments.get("current_name")
            if current_name is not None and str(active.getName()) != current_name:
                raise ConnectorError("Calc active sheet differs from source-bound name")
            active.setName(new_name)
        elif capability == "calc.sheet.delete":
            sheets = document.getSheets()
            controller = document.getCurrentController()
            active = self._active_sheet()
            active_name = active.getName()
            names = list(sheets.getElementNames())
            if isinstance(arguments.get("sheet"), str):
                targets = [str(arguments["sheet"])]
            elif "next_sheet_count" in arguments:
                count = int(arguments["next_sheet_count"]) + (
                    1 if bool(arguments.get("include_current_sheet", False)) else 0
                )
                start = names.index(active_name)
                targets = [names[(start + offset) % len(names)] for offset in range(count)]
            else:
                targets = [active_name]
            if not targets or len(targets) >= sheets.getCount():
                raise ConnectorError("Calc sheet deletion must preserve one sheet")
            for name in reversed(targets):
                if not sheets.hasByName(name):
                    raise ConnectorError(f"Calc sheet does not exist: {name}")
                sheets.removeByName(name)
            remaining = sheets.getByIndex(0)
            set_active = getattr(controller, "setActiveSheet", None)
            if callable(set_active):
                set_active(remaining)
        elif capability in {"calc.history.undo", "calc.history.redo"}:
            get_undo_manager = getattr(document, "getUndoManager", None)
            if not callable(get_undo_manager):
                raise ConnectorError("Calc document exposes no public undo manager")
            undo_manager = get_undo_manager()
            if capability == "calc.history.undo":
                undo_manager.undo()
            else:
                undo_manager.redo()
        elif capability == "calc.sheet.copy":
            sheets = document.getSheets()
            source_name = arguments.get("source_sheet")
            if source_name is None:
                source_name = self._active_sheet().getName()
            if not isinstance(source_name, str) or not sheets.hasByName(source_name):
                raise ConnectorError(f"Calc source sheet does not exist: {source_name}")
            requested_name = arguments.get("new_sheet_name")
            if requested_name is not None and (
                not isinstance(requested_name, str) or not requested_name
            ):
                raise ConnectorError("Calc copied sheet name must be non-empty")
            new_name = requested_name
            if new_name is None:
                suffix = 2
                while sheets.hasByName(f"{source_name}_{suffix}"):
                    suffix += 1
                new_name = f"{source_name}_{suffix}"
            if sheets.hasByName(new_name):
                raise ConnectorError(f"Calc copied sheet already exists: {new_name}")
            sheets.copyByName(source_name, new_name, sheets.getCount())
            document.getCurrentController().setActiveSheet(
                sheets.getByName(new_name)
            )
        elif capability in {"calc.column.insert", "spreadsheet.column.insert"}:
            sheet = self._active_sheet()
            if capability == "calc.column.insert":
                address = sheet.getCellRangeByName(str(arguments["cell"])).getCellAddress()
                first, count = address.Column, 1
            else:
                selection = str(arguments["selection"])
                match = re.fullmatch(r"([A-Za-z]+):([A-Za-z]+)", selection)
                if match is None:
                    raise ConnectorError("Calc column selection must use A:C syntax")
                address = sheet.getCellRangeByName(
                    f"{match.group(1)}1:{match.group(2)}1"
                ).getRangeAddress()
                first = address.StartColumn
                count = address.EndColumn - address.StartColumn + 1
            sheet.getColumns().insertByIndex(first, count)
        elif capability == "spreadsheet.sheet.activate":
            name = str(arguments.get("sheet_name", ""))
            sheets = document.getSheets()
            if not sheets.hasByName(name):
                raise ConnectorError(f"Calc sheet does not exist: {name}")
            document.getCurrentController().setActiveSheet(sheets.getByName(name))
        elif capability in {"spreadsheet.column.delete", "spreadsheet.row.delete"}:
            sheet = self._active_sheet()
            cell = sheet.getCellRangeByName(str(arguments["cell"]))
            document.getCurrentController().select(cell)
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            frame = document.getCurrentController().getFrame()
            command = (
                ".uno:DeleteColumns"
                if capability == "spreadsheet.column.delete"
                else ".uno:DeleteRows"
            )
            dispatcher.executeDispatch(frame, command, "", 0, ())
            self._process_events_to_idle()
            dispatcher.executeDispatch(frame, ".uno:Undo", "", 0, ())
            self._process_events_to_idle()
            dispatcher.executeDispatch(frame, ".uno:Redo", "", 0, ())
        elif capability == "calc.row.insert":
            sheet = self._active_sheet()
            selected_row = int(arguments["selected_row"])
            count = int(arguments["count"])
            if selected_row < 1 or count < 1:
                raise ConnectorError("Calc row insertion arguments must be positive")
            source_index = int(arguments["source_row"]) - 1
            source_height = self._length_in_hundredth_mm(arguments["source_height"])
            sheet.getRows().getByIndex(source_index).Height = source_height
            insert_index = selected_row
            sheet.getRows().insertByIndex(insert_index, count)
            for index in range(insert_index, insert_index + count):
                sheet.getRows().getByIndex(index).Height = source_height
        elif capability == "spreadsheet.sheet.insert":
            sheets = document.getSheets()
            active_name = self._active_sheet().getName()
            active_index = list(sheets.getElementNames()).index(active_name)
            number = 1
            while sheets.hasByName(f"Sheet{number}"):
                number += 1
            name = f"Sheet{number}"
            sheets.insertNewByName(name, active_index + 1)
            document.getCurrentController().setActiveSheet(sheets.getByName(name))
        elif capability == "spreadsheet.cells.set_values":
            sheet = self._active_sheet()
            for item in arguments["cells"]:
                cell = sheet.getCellRangeByName(str(item["cell"]))
                cell.setFormula(str(item["value"]))
        elif capability in {"spreadsheet.cells.clear", "spreadsheet.cells.clear_contents"}:
            sheet = self._active_sheet()
            for item in arguments.get("cells", []):
                sheet.getCellRangeByName(str(item["cell"])).setFormula(str(item["value"]))
            range_name = arguments.get("range")
            if not isinstance(range_name, str):
                raise ConnectorError("Calc clear target range must be source-bound")
            target = sheet.getCellRangeByName(range_name)
            if capability == "spreadsheet.cells.clear":
                flags = 1023
            else:
                names = set(arguments["content_types"])
                constants = self._load_uno()
                mapping = {
                    "date_time": ["DATETIME"], "formats": ["HARDATTR", "STYLES", "EDITATTR"],
                    "formulas": ["FORMULA"], "text": ["STRING"], "numbers": ["VALUE"],
                }
                flags = sum(
                    int(constants.getConstantByName(f"com.sun.star.sheet.CellFlags.{name}"))
                    for content_type in names for name in mapping.get(content_type, [])
                )
                if flags == 0:
                    raise ConnectorError("unsupported Calc clear content type")
            target.clearContents(flags)
        elif capability in {"spreadsheet.comment.insert", "spreadsheet.comment.delete"}:
            sheet = self._active_sheet()
            address = sheet.getCellRangeByName(str(arguments["cell"])).getCellAddress()
            annotations = sheet.getAnnotations()
            if capability == "spreadsheet.comment.insert":
                annotations.insertNew(address, str(arguments["text"]))
            else:
                for index in range(annotations.getCount() - 1, -1, -1):
                    position = annotations.getByIndex(index).getPosition()
                    if position.Column == address.Column and position.Row == address.Row:
                        annotations.removeByIndex(index)
        elif capability == "spreadsheet.cell.set_text":
            self._active_sheet().getCellRangeByName(str(arguments["cell"])).setString(
                str(arguments["text"])
            )
        elif capability == "spreadsheet.range.merge_cells":
            target = self._active_sheet().getCellRangeByName(str(arguments["range"]))
            if arguments["content_handling"] == "move_to_first_cell":
                address = target.getRangeAddress()
                cells = [
                    self._active_sheet().getCellByPosition(column, row)
                    for row in range(address.StartRow, address.EndRow + 1)
                    for column in range(address.StartColumn, address.EndColumn + 1)
                ]
                values = [str(cell.getString()) for cell in cells if cell.getString()]
                for cell in cells[1:]:
                    cell.setFormula("")
                cells[0].setString(" ".join(values))
            target.merge(True)
        elif capability == "spreadsheet.cells.merge":
            target = self._active_sheet().getCellRangeByName(str(arguments["range"]))
            target.merge(True)
            target.merge(False)
        elif capability == "spreadsheet.range.fill_down":
            sheet = self._active_sheet()
            source = sheet.getCellRangeByName(str(arguments["source_cell"]))
            source.setString(str(arguments["source_text"]))
            destination = sheet.getCellRangeByName(str(arguments["destination_cell"]))
            destination.setFormula(source.getFormula())
        elif capability == "calc.cell.set_text":
            text = arguments.get("text")
            if not isinstance(text, str):
                raise ConnectorError("Calc cell text must be a string")
            cell = self._cell(arguments)
            cell.setFormula(text)
            if re.fullmatch(
                r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)[eE][+-]?[0-9]+",
                text,
            ):
                number_formats = document.getNumberFormats()
                scientific = self._load_uno().getConstantByName(
                    "com.sun.star.util.NumberFormat.SCIENTIFIC"
                )
                cell.NumberFormat = number_formats.getStandardFormat(
                    scientific, cell.CharLocale
                )
        elif capability == "calc.cell.set_formula":
            sheet = self._active_sheet()
            if "source_cell" in arguments:
                required = ("source_cell", "source_text", "formula_cell", "formula")
                if any(
                    not isinstance(arguments.get(name), str) for name in required
                ):
                    raise ConnectorError("Calc linked-formula arguments must be strings")
                sheet.getCellRangeByName(arguments["source_cell"]).setFormula(
                    arguments["source_text"]
                )
                sheet.getCellRangeByName(arguments["formula_cell"]).setFormula(
                    arguments["formula"]
                )
            else:
                cell_name = arguments.get("cell")
                formula = arguments.get("formula")
                if not isinstance(cell_name, str) or not isinstance(formula, str):
                    raise ConnectorError("Calc cell formula arguments must be strings")
                sheet.getCellRangeByName(cell_name).setFormula(formula)
        elif capability == "calc.row_height.set":
            sheet = self._active_sheet()
            height = self._length_in_hundredth_mm(arguments.get("height"))
            if "row" in arguments:
                row = arguments.get("row")
                if isinstance(row, bool) or not isinstance(row, int) or row < 1:
                    raise ConnectorError("Calc row number must be positive")
                first_row = last_row = row - 1
            else:
                start = arguments.get("selection_start")
                end = arguments.get("selection_end")
                if not isinstance(start, str) or not isinstance(end, str):
                    raise ConnectorError("Calc row selection must be source-bound")
                address = sheet.getCellRangeByName(f"{start}:{end}").getRangeAddress()
                first_row, last_row = address.StartRow, address.EndRow
            for row_index in range(first_row, last_row + 1):
                sheet.getRows().getByIndex(row_index).Height = height
        elif capability == "spreadsheet.column_width.set":
            sheet = self._active_sheet()
            width = self._length_in_hundredth_mm(arguments.get("width"))
            if "column" in arguments:
                column = arguments.get("column")
                if not isinstance(column, str) or not re.fullmatch(
                    r"[A-Za-z]+", column
                ):
                    raise ConnectorError("Calc column must be an A1 column label")
                address = sheet.getCellRangeByName(
                    f"{column.upper()}1"
                ).getCellAddress()
                first_column = last_column = address.Column
            else:
                start = arguments.get("selection_start")
                end = arguments.get("selection_end")
                if not isinstance(start, str) or not isinstance(end, str):
                    raise ConnectorError("Calc column selection must be source-bound")
                address = sheet.getCellRangeByName(f"{start}:{end}").getRangeAddress()
                first_column, last_column = (
                    address.StartColumn,
                    address.EndColumn,
                )
            for column_index in range(first_column, last_column + 1):
                sheet.getColumns().getByIndex(column_index).Width = width
        elif capability == "spreadsheet.comment.set":
            text = arguments.get("text")
            if not isinstance(text, str):
                raise ConnectorError("Calc comment text must be a string")
            sheet = self._active_sheet()
            target = sheet.getCellRangeByName(str(arguments.get("cell", "")))
            address = target.getCellAddress()
            annotation = sheet.getCellByPosition(
                address.Column, address.Row
            ).getAnnotation()
            if annotation.getString():
                annotation.setString(text)
            else:
                sheet.getAnnotations().insertNew(address, text)
        elif capability == "spreadsheet.text_case.change":
            operation = str(arguments.get("operation", ""))
            sheet = self._active_sheet()
            if operation == "rotate_case":
                range_names = (
                    [
                        str(arguments["replacement_range"]),
                        str(arguments["extended_range"]),
                    ]
                    if "replacement_range" in arguments
                    and "extended_range" in arguments
                    else [str(arguments.get("range", ""))]
                )
                if any(not name for name in range_names):
                    raise ConnectorError("Calc rotate-case ranges must be source-bound")
                targets = [sheet.getCellRangeByName(name) for name in range_names]
                cells = []
                for target in targets:
                    address = target.getRangeAddress()
                    cells.extend(
                        sheet.getCellByPosition(column, row)
                        for row in range(address.StartRow, address.EndRow + 1)
                        for column in range(address.StartColumn, address.EndColumn + 1)
                    )
                values = [str(cell.getString()) for cell in cells]
                if any(value and value != value.lower() for value in values):
                    raise ConnectorError(
                        "Calc rotate-case currently requires lowercase source text"
                    )
                for cell, value in zip(cells, values):
                    if value:
                        cell.setString(value[:1].upper() + value[1:])
                self._process_events_to_idle()
                return ConnectorRecord(
                    "execute",
                    True,
                    {
                        "capability": capability,
                        "operation": operation,
                        "ranges": range_names,
                    },
                )
            command = {
                "change_to_title_case": ".uno:ChangeCaseToTitleCase",
                "change_to_sentence_case": ".uno:ChangeCaseToSentenceCase",
                "toggle_case": ".uno:ChangeCaseToToggleCase",
                "change_to_uppercase": ".uno:ChangeCaseToUpper",
                "change_to_lowercase": ".uno:ChangeCaseToLower",
                "rotate_case": ".uno:ChangeCaseRotateCase",
            }.get(operation)
            if command is None:
                raise ConnectorError(f"unsupported Calc text-case operation: {operation}")
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            controller = document.getCurrentController()
            frame = controller.getFrame()
            if isinstance(arguments.get("range"), str):
                selection = sheet.getCellRangeByName(str(arguments["range"]))
            else:
                range_names = [
                    str(arguments["replacement_range"]),
                    str(arguments["extended_range"]),
                ]
                if any(not name for name in range_names):
                    raise ConnectorError("Calc text-case range must not be empty")
                selection = document.createInstance(
                    "com.sun.star.sheet.SheetCellRanges"
                )
                selection.addRangeAddresses(
                    tuple(
                        sheet.getCellRangeByName(name).getRangeAddress()
                        for name in range_names
                    ),
                    False,
                )
            if not controller.select(selection):
                raise ConnectorError("Calc text-case range selection failed")
            dispatcher.executeDispatch(frame, command, "", 0, ())
            self._process_events_to_idle()
        elif capability == "spreadsheet.cell.hyperlink.edit":
            target_url = arguments.get("target")
            if not isinstance(target_url, str) or not target_url:
                raise ConnectorError("Calc hyperlink target must be non-empty")
            fields = tuple(self._cell(arguments).getTextFields())
            if not fields:
                raise ConnectorError("Calc hyperlink edit requires an existing field")
            for field in fields:
                field.URL = target_url
        elif capability == "calc.search_replace.replace_all":
            sheet = self._active_sheet()
            cell_name = arguments.get("cell")
            text = arguments.get("text")
            if cell_name is not None or text is not None:
                if not isinstance(cell_name, str) or not isinstance(text, str):
                    raise ConnectorError(
                        "Calc replacement cell pre-action requires cell and text"
                    )
                sheet.getCellRangeByName(cell_name).setFormula(text)
            cells = arguments.get("cells")
            if cells is not None:
                if not isinstance(cells, list):
                    raise ConnectorError(
                        "Calc replacement cells pre-action must be a list"
                    )
                for item in cells:
                    if (
                        not isinstance(item, Mapping)
                        or not isinstance(item.get("cell"), str)
                        or not isinstance(item.get("text"), str)
                    ):
                        raise ConnectorError(
                            "Calc replacement cells require source-bound cell/text pairs"
                        )
                    sheet.getCellRangeByName(item["cell"]).setFormula(item["text"])
            scope = arguments["scope"]
            if scope == "all_sheets":
                sheets = document.getSheets()
                targets = [
                    sheets.getByIndex(index) for index in range(sheets.getCount())
                ]
            elif scope == "current_sheet":
                targets = [sheet]
            else:
                range_name = arguments.get("range")
                if not isinstance(range_name, str) or not range_name:
                    raise ConnectorError(
                        "Calc selection replacement requires a source-bound range"
                    )
                targets = [sheet.getCellRangeByName(range_name)]
            replaced_count = 0
            for target in targets:
                create_descriptor = getattr(
                    target, "createReplaceDescriptor", None
                )
                replace_all = getattr(target, "replaceAll", None)
                if not callable(create_descriptor) or not callable(replace_all):
                    raise ConnectorError(
                        "Calc replacement target lacks the public XReplaceable interface"
                    )
                descriptor = create_descriptor()
                descriptor.SearchString = arguments["search_text"]
                descriptor.ReplaceString = arguments["replacement_text"]
                descriptor.SearchRegularExpression = bool(
                    arguments["regular_expression_enabled"]
                )
                descriptor.SearchCaseSensitive = bool(
                    arguments["match_case_enabled"]
                )
                replaced_count += int(replace_all(descriptor))
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "scope": scope,
                    "replaced_count": replaced_count,
                },
            )
        elif capability == "spreadsheet.text_to_columns.apply":
            delimiter = arguments.get("delimiter")
            column_type = arguments.get("column_type")
            if delimiter is not None and (
                not isinstance(delimiter, str) or len(delimiter) != 1
            ):
                raise ConnectorError(
                    "Calc Text-to-Columns requires one source-bound delimiter"
                )
            if column_type is not None and column_type not in {
                "Date (DMY)",
                "Date (MDY)",
                "Date (YMD)",
            }:
                raise ConnectorError(
                    "Calc Text-to-Columns column type is unsupported"
                )
            if delimiter is None and column_type is None:
                raise ConnectorError(
                    "Calc Text-to-Columns requires a delimiter or column type"
                )
            sheet = (
                self._sheet(arguments)
                if "sheet_index" in arguments
                else self._active_sheet()
            )
            source_cell = arguments.get("source_cell")
            source_text = arguments.get("source_text")
            if source_cell is not None or source_text is not None:
                if not isinstance(source_cell, str) or not isinstance(
                    source_text, str
                ):
                    raise ConnectorError(
                        "Calc Text-to-Columns source cell/text must be paired"
                    )
                sheet.getCellRangeByName(source_cell).setFormula(source_text)
            source_cells = arguments.get("source_cells")
            if source_cells is not None:
                if not isinstance(source_cells, list):
                    raise ConnectorError(
                        "Calc Text-to-Columns source_cells must be a list"
                    )
                for item in source_cells:
                    if (
                        not isinstance(item, Mapping)
                        or not isinstance(item.get("cell"), str)
                        or not isinstance(item.get("value"), str)
                    ):
                        raise ConnectorError(
                            "Calc Text-to-Columns source_cells require cell/value pairs"
                        )
                    sheet.getCellRangeByName(item["cell"]).setFormula(item["value"])
            range_name = arguments.get("range")
            if isinstance(range_name, str) and range_name:
                target = sheet.getCellRangeByName(range_name)
            elif isinstance(arguments.get("column"), str) or arguments.get(
                "source"
            ) == "selected_column":
                used = sheet.createCursor()
                used.gotoEndOfUsedArea(True)
                used_address = used.getRangeAddress()
                column = (
                    str(arguments["column"])
                    if isinstance(arguments.get("column"), str)
                    else str(
                        sheet.getCellByPosition(
                            used_address.StartColumn, used_address.StartRow
                        ).getCellAddress().Column
                    )
                )
                if column.isdigit():
                    column_name = ""
                    number = int(column) + 1
                    while number:
                        number, remainder = divmod(number - 1, 26)
                        column_name = chr(65 + remainder) + column_name
                    column = column_name
                target = sheet.getCellRangeByName(
                    f"{column}{used_address.StartRow + 1}:{column}{used_address.EndRow + 1}"
                )
            else:
                controller = document.getCurrentController()
                get_selection = getattr(controller, "getSelection", None)
                target = get_selection() if callable(get_selection) else None
                if target is None or not callable(
                    getattr(target, "getRangeAddress", None)
                ):
                    raise ConnectorError(
                        "Calc Text-to-Columns target is not source-bound or persisted"
                    )
            address = target.getRangeAddress()
            if address.StartColumn != address.EndColumn:
                raise ConnectorError(
                    "Calc Text-to-Columns requires a one-column source range"
                )
            if column_type is not None:
                if delimiter is not None:
                    raise ConnectorError(
                        "combined delimiter and typed-column conversion is unsupported"
                    )
                number_formats = document.getNumberFormats()
                date_time = self._load_uno().getConstantByName(
                    "com.sun.star.util.NumberFormat.DATETIME"
                )
                converted = 0
                epoch = datetime(1899, 12, 30)
                for row in range(address.StartRow, address.EndRow + 1):
                    cell = sheet.getCellByPosition(address.StartColumn, row)
                    parsed = self._parse_text_to_columns_date(
                        str(cell.getString()), str(column_type)
                    )
                    cell.setValue((parsed - epoch).total_seconds() / 86400.0)
                    cell.NumberFormat = number_formats.getStandardFormat(
                        date_time, cell.CharLocale
                    )
                    converted += 1
                self._process_events_to_idle()
                return ConnectorRecord(
                    "execute",
                    True,
                    {
                        "capability": capability,
                        "column_type": column_type,
                        "rows": converted,
                    },
                )
            max_parts = 0
            for row in range(address.StartRow, address.EndRow + 1):
                source = str(
                    sheet.getCellByPosition(address.StartColumn, row).getString()
                )
                parts = source.split(delimiter)
                max_parts = max(max_parts, len(parts))
                for offset, part in enumerate(parts):
                    cell = sheet.getCellByPosition(address.StartColumn + offset, row)
                    if re.fullmatch(
                        r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", part
                    ):
                        cell.setValue(float(part))
                    else:
                        cell.setString(part)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "delimiter": delimiter,
                    "rows": address.EndRow - address.StartRow + 1,
                    "max_parts": max_parts,
                },
            )
        elif capability == "calc.validation.configure":
            operation = str(arguments.get("operation", ""))
            cell_names = (
                arguments["cells"]
                if "cells" in arguments
                else [arguments["cell"]]
            )
            if not isinstance(cell_names, list) or not all(
                isinstance(name, str) and name for name in cell_names
            ):
                raise ConnectorError("Calc validation cells must be source-bound")
            uno = self._load_uno()
            validation_type = None
            operator = None
            formula1 = None
            formula2 = None
            if operation == "set_list_validation":
                entries = arguments.get("entries")
                if not isinstance(entries, list) or not all(
                    isinstance(item, str) for item in entries
                ):
                    raise ConnectorError("Calc list validation requires string entries")
                validation_type = "LIST"
                formula1 = ";".join(
                    '"' + item.replace('"', '""') + '"' for item in entries
                )
            elif operation == "set_custom_formula_validation":
                formula = arguments.get("formula")
                if not isinstance(formula, str) or not formula:
                    raise ConnectorError("Calc custom validation requires formula")
                validation_type = "CUSTOM"
                formula1 = formula
            elif operation == "set_cell_range_validation":
                source_range = arguments.get("source_range")
                if not isinstance(source_range, str) or not source_range:
                    raise ConnectorError("Calc range validation requires source_range")
                validation_type = "LIST"
                formula1 = source_range
            elif operation == "set_cell_validation_criteria":
                if arguments.get("allow_type") != "Integer" or arguments.get(
                    "condition"
                ) != "valid range":
                    raise ConnectorError("Calc validation criteria are unsupported")
                validation_type = "WHOLE"
                operator = "BETWEEN"
                formula1 = str(arguments.get("minimum"))
                formula2 = str(arguments.get("maximum"))
            elif operation not in {
                "set_validation_error_alert",
                "set_validation_input_help",
            }:
                raise ConnectorError(f"unsupported Calc validation operation: {operation}")
            for cell_name in cell_names:
                cell = self._active_sheet().getCellRangeByName(cell_name)
                validation = cell.Validation
                if validation_type is not None:
                    validation.Type = uno.Enum(
                        "com.sun.star.sheet.ValidationType", validation_type
                    )
                if operator is not None:
                    self._set_uno_member(
                        validation,
                        "Operator",
                        uno.Enum("com.sun.star.sheet.ConditionOperator", operator),
                    )
                if formula1 is not None:
                    self._set_uno_member(validation, "Formula1", formula1)
                if formula2 is not None:
                    self._set_uno_member(validation, "Formula2", formula2)
                if operation == "set_cell_validation_criteria":
                    validation.IgnoreBlankCells = bool(arguments["allow_empty"])
                elif operation == "set_validation_error_alert":
                    action = str(arguments.get("action", "")).upper()
                    if action not in {"STOP", "WARNING", "INFORMATION", "MACRO"}:
                        raise ConnectorError("unsupported Calc validation alert action")
                    validation.ShowErrorMessage = True
                    validation.ErrorAlertStyle = uno.Enum(
                        "com.sun.star.sheet.ValidationAlertStyle",
                        "INFO" if action == "INFORMATION" else action,
                    )
                    validation.ErrorTitle = str(arguments.get("title", ""))
                    validation.ErrorMessage = str(arguments.get("message", ""))
                elif operation == "set_validation_input_help":
                    validation.ShowInputMessage = bool(arguments.get("enabled"))
                    validation.InputTitle = str(arguments.get("title", ""))
                    validation.InputMessage = str(arguments.get("message", ""))
                cell.Validation = validation
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "operation": operation}
            )
        elif capability == "calc.named_range.configure":
            operation = str(arguments.get("operation", ""))
            sheet = self._active_sheet()
            names = document.NamedRanges
            if operation == "create_named_ranges_from_labels":
                range_name = arguments.get("range")
                label_position = str(arguments.get("label_position", "")).upper()
                if not isinstance(range_name, str) or label_position not in {
                    "LEFT",
                    "RIGHT",
                    "TOP",
                    "BOTTOM",
                }:
                    raise ConnectorError(
                        "Calc create-from-labels arguments are incomplete"
                    )
                names.addNewFromTitles(
                    sheet.getCellRangeByName(range_name).getRangeAddress(),
                    self._load_uno().Enum(
                        "com.sun.star.sheet.Border", label_position
                    ),
                )
            elif operation in {
                "create_named_range",
                "create_and_insert_sheet_local_named_range_reference",
                "insert_sheet_local_named_range_reference_from_new_sheet",
            }:
                name = arguments.get("name")
                if not isinstance(name, str) or not name:
                    raise ConnectorError("Calc named range requires a name")
                source_cell = arguments.get("source_cell")
                source_text = arguments.get("source_text")
                if source_cell is not None or source_text is not None:
                    if not isinstance(source_cell, str) or not isinstance(
                        source_text, str
                    ):
                        raise ConnectorError(
                            "Calc named range source cell/text must be paired"
                        )
                    sheet.getCellRangeByName(source_cell).setFormula(source_text)
                controller = document.getCurrentController()
                selection = controller.getSelection()
                get_address = getattr(selection, "getCellAddress", None)
                position = (
                    get_address()
                    if callable(get_address)
                    else sheet.getCellRangeByName("A1").getCellAddress()
                )
                reference = arguments.get("reference")
                if reference == "current cell":
                    sheet_name = sheet.getName()
                    column = position.Column + 1
                    label = ""
                    while column:
                        column, remainder = divmod(column - 1, 26)
                        label = chr(65 + remainder) + label
                    reference = f"${sheet_name}.${label}${position.Row + 1}"
                if not isinstance(reference, str) or not reference:
                    raise ConnectorError(
                        "Calc named range reference must be source-bound"
                    )
                if operation == "create_named_range":
                    target_names = names
                else:
                    scope = arguments.get("scope")
                    if isinstance(scope, str) and scope:
                        sheets = document.getSheets()
                        if not sheets.hasByName(scope):
                            raise ConnectorError(
                                f"Calc named-range scope does not exist: {scope}"
                            )
                        sheet = sheets.getByName(scope)
                    target_names = sheet.NamedRanges
                if target_names.hasByName(name):
                    existing = target_names.getByName(name)
                    get_content = getattr(existing, "getContent", None)
                    content = (
                        str(get_content())
                        if callable(get_content)
                        else str(existing.Content)
                    )
                    if content != reference:
                        raise ConnectorError(
                            f"Calc named range {name} has conflicting content"
                        )
                else:
                    target_names.addNewByName(name, reference, position, 0)
                if operation in {
                    "create_and_insert_sheet_local_named_range_reference",
                    "insert_sheet_local_named_range_reference_from_new_sheet",
                }:
                    target_cell = arguments.get("target_cell")
                    inserted_name = arguments.get("inserted_name")
                    if not isinstance(target_cell, str) or not isinstance(
                        inserted_name, str
                    ):
                        raise ConnectorError(
                            "Calc named-range insertion target is incomplete"
                        )
                    target_sheet = sheet
                    formula_name = inserted_name
                    if operation == "insert_sheet_local_named_range_reference_from_new_sheet":
                        sheets = document.getSheets()
                        requested_name = arguments.get("new_sheet_name")
                        if requested_name is not None and (
                            not isinstance(requested_name, str)
                            or not requested_name
                        ):
                            raise ConnectorError(
                                "Calc inserted sheet name must be a non-empty string"
                            )
                        new_name = requested_name
                        if new_name is None:
                            suffix = 1
                            while sheets.hasByName(f"Sheet{suffix}"):
                                suffix += 1
                            new_name = f"Sheet{suffix}"
                        if sheets.hasByName(new_name):
                            raise ConnectorError(
                                f"Calc inserted sheet already exists: {new_name}"
                            )
                        sheets.insertNewByName(new_name, 0)
                        target_sheet = sheets.getByName(new_name)
                        formula_name = f"{sheet.getName()}.{inserted_name}"
                        document.getCurrentController().setActiveSheet(target_sheet)
                    target_sheet.getCellRangeByName(target_cell).setFormula(
                        "=" + formula_name
                    )
            else:
                raise ConnectorError(
                    f"unsupported Calc named-range operation: {operation}"
                )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "operation": operation}
            )
        elif capability == "calc.validation.show_invalid":
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(),
                ".uno:ShowInvalid",
                "",
                0,
                (),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability}
            )
        elif capability in {"calc.chart.create", "calc.chart.copy_paste"}:
            sheet = self._active_sheet()
            for cell_key, text_key in (
                ("cell", "text"),
                ("sentinel_cell", "sentinel_text"),
            ):
                cell_name = arguments.get(cell_key)
                cell_text = arguments.get(text_key)
                if cell_name is None and cell_text is None:
                    continue
                if not isinstance(cell_name, str) or not isinstance(cell_text, str):
                    raise ConnectorError(
                        "Calc chart seed cell and text must be source-bound together"
                    )
                sheet.getCellRangeByName(cell_name).setFormula(cell_text)
            charts = sheet.getCharts()
            range_name = arguments.get("source_range")
            if range_name is None:
                range_name = arguments.get("selected_range", arguments.get("range"))
            addresses: tuple[Any, ...] = ()
            if range_name is not None:
                if not isinstance(range_name, str) or not range_name:
                    raise ConnectorError("Calc chart range must be a non-empty string")
                addresses = (
                    sheet.getCellRangeByName(range_name).getRangeAddress(),
                )
            uno = self._load_uno()
            before = int(charts.getCount())
            copies = 2 if capability == "calc.chart.copy_paste" else 1
            for offset in range(copies):
                suffix = 1
                while charts.hasByName(f"Chart{suffix}"):
                    suffix += 1
                rectangle = uno.createUnoStruct("com.sun.star.awt.Rectangle")
                rectangle.X = 1000 + offset * 1000
                rectangle.Y = 1000 + offset * 1000
                rectangle.Width = 15000
                rectangle.Height = 9000
                charts.addNewByName(
                    f"Chart{suffix}", rectangle, addresses, True, True
                )
            after = int(charts.getCount())
            if after - before != copies:
                raise ConnectorError("Calc chart insertion count did not advance")
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "charts_before": before,
                    "charts_after": after,
                },
            )
        elif capability == "calc.clipboard.transfer":
            sheet = self._active_sheet()
            operation = str(arguments.get("operation", ""))

            def cell(name: str) -> Any:
                value = arguments.get(name)
                if not isinstance(value, str) or not value:
                    raise ConnectorError(f"Calc transfer requires {name}")
                return sheet.getCellRangeByName(value)

            source_cell_name = arguments.get("source_cell", arguments.get("cell"))
            source = (
                sheet.getCellRangeByName(source_cell_name)
                if isinstance(source_cell_name, str) and source_cell_name
                else None
            )
            source_formula = arguments.get("source_formula")
            source_text = arguments.get("source_text")
            source_value = arguments.get("source_value")
            if source is not None:
                if isinstance(source_formula, str):
                    source.setFormula(source_formula)
                elif isinstance(source_text, str):
                    source.setString(source_text)
                elif isinstance(source_value, (int, float)):
                    source.setValue(float(source_value))
                elif isinstance(source_value, str):
                    source.setString(source_value)

            destination_name = arguments.get(
                "destination_cell", arguments.get("destination")
            )
            if operation == "paste_into_selection":
                if source is None:
                    raise ConnectorError("Calc formula paste requires a source cell")
                address = source.getCellAddress()
                direction = str(arguments.get("direction", "down"))
                count = int(arguments.get("count", 1))
                if direction != "down" or count < 1:
                    raise ConnectorError("Calc paste movement is unsupported")
                destination = sheet.getCellByPosition(
                    address.Column, address.Row + count
                )
                sheet.copyRange(destination.getCellAddress(), source.getRangeAddress())
            elif operation.startswith("paste_only_"):
                if source is None or not isinstance(destination_name, str):
                    raise ConnectorError("Calc paste-only endpoints are incomplete")
                destination = sheet.getCellRangeByName(destination_name)
                if operation == "paste_only_text":
                    formula = str(source.getFormula())
                    if not formula.startswith("="):
                        destination.setString(source.getString())
                elif operation == "paste_only_value":
                    destination.setValue(source.getValue())
                else:
                    sheet.copyRange(
                        destination.getCellAddress(), source.getRangeAddress()
                    )
            elif operation in {"copy_column_to_destination", "copy_column_to_column"}:
                source_column = str(arguments.get("source_column", ""))
                destination_column = arguments.get("destination_column")
                if destination_column is None and isinstance(destination_name, str):
                    destination_column = re.match(r"[A-Za-z]+", destination_name)
                    destination_column = (
                        destination_column.group(0) if destination_column else None
                    )
                if not source_column or not isinstance(destination_column, str):
                    raise ConnectorError("Calc column-copy endpoints are incomplete")
                source_index = sheet.getCellRangeByName(
                    f"{source_column}1"
                ).getCellAddress().Column
                destination_index = sheet.getCellRangeByName(
                    f"{destination_column}1"
                ).getCellAddress().Column
                source_column_object = sheet.getColumns().getByIndex(source_index)
                destination_column_object = sheet.getColumns().getByIndex(
                    destination_index
                )
                destination_column_object.OptimalWidth = False
                destination_column_object.Width = source_column_object.Width
            elif operation == "paste_selection":
                if source is None or not isinstance(destination_name, str):
                    raise ConnectorError("Calc row-copy endpoints are incomplete")
                height = arguments.get("source_height")
                source_row = int(arguments.get("source_row", source.getCellAddress().Row + 1))
                destination_row = sheet.getCellRangeByName(
                    destination_name
                ).getCellAddress().Row + 1
                if isinstance(height, str):
                    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*cm", height)
                    if match is None:
                        raise ConnectorError("Calc row height must use cm")
                    sheet.getRows().getByIndex(source_row - 1).Height = int(
                        round(float(match.group(1)) * 1000)
                    )
                sheet.getRows().getByIndex(destination_row - 1).Height = (
                    sheet.getRows().getByIndex(source_row - 1).Height
                )
            elif operation == "cut_and_paste_transposed_range":
                source_cells = arguments.get("cells", [])
                if not isinstance(source_cells, list):
                    raise ConnectorError("Calc transpose cells must be a list")
                for item in source_cells:
                    if (
                        not isinstance(item, Mapping)
                        or not isinstance(item.get("cell"), str)
                        or "value" not in item
                    ):
                        raise ConnectorError(
                            "Calc transpose cells require source-bound cell/value pairs"
                        )
                    sheet.getCellRangeByName(item["cell"]).setFormula(
                        str(item["value"])
                    )
                source_range = cell("source_range")
                data = tuple(tuple(row) for row in source_range.getDataArray())
                transposed = tuple(tuple(row) for row in zip(*data))
                destination = cell("destination_cell")
                start = destination.getCellAddress()
                target = sheet.getCellRangeByPosition(
                    start.Column,
                    start.Row,
                    start.Column + len(transposed[0]) - 1,
                    start.Row + len(transposed) - 1,
                )
                source_range.clearContents(1023)
                target.setDataArray(transposed)
            elif operation == "configure_and_apply_paste_special":
                if source is None or not isinstance(destination_name, str):
                    raise ConnectorError("Calc configured paste endpoints are incomplete")
                if arguments.get("reset_options_to_defaults") is not True:
                    raise ConnectorError(
                        "Calc configured paste requires an explicit default reset"
                    )
                toggled = arguments.get("toggled_options")
                if not isinstance(toggled, list) or not all(
                    isinstance(item, str) for item in toggled
                ):
                    raise ConnectorError(
                        "Calc configured paste options must be source-bound"
                    )
                selected = {"text", "numbers", "datetime"}
                for option in toggled:
                    if option in selected:
                        selected.remove(option)
                    else:
                        selected.add(option)
                destination = sheet.getCellRangeByName(destination_name)
                formula = str(source.getFormula())
                if formula.startswith("=") and "formulas" in selected:
                    destination.setFormula(formula)
                elif formula.startswith("="):
                    pass
                elif source.getString() and "text" in selected:
                    destination.setString(source.getString())
                elif "numbers" in selected or "datetime" in selected:
                    destination.setValue(source.getValue())
                if "formats" in selected:
                    for property_name in (
                        "CharWeight",
                        "CharPosture",
                        "CharColor",
                        "CellBackColor",
                        "NumberFormat",
                        "HoriJustify",
                        "VertJustify",
                    ):
                        if hasattr(source, property_name) and hasattr(
                            destination, property_name
                        ):
                            setattr(
                                destination,
                                property_name,
                                getattr(source, property_name),
                            )
            elif operation == "paste_unformatted_text":
                source_range = cell("source_range")
                data = tuple(tuple(row) for row in source_range.getDataArray())
                destination = cell("paste_origin")
                start = destination.getCellAddress()
                target = sheet.getCellRangeByPosition(
                    start.Column,
                    start.Row,
                    start.Column + len(data[0]) - 1,
                    start.Row + len(data) - 1,
                )
                target.setDataArray(data)
            else:
                if source is None or not isinstance(destination_name, str):
                    raise ConnectorError("Calc transfer endpoints are incomplete")
                destination = sheet.getCellRangeByName(destination_name)
                if bool(arguments.get("link")):
                    destination.setFormula("=" + str(source_cell_name))
                else:
                    sheet.copyRange(
                        destination.getCellAddress(), source.getRangeAddress()
                    )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "operation": operation}
            )
        elif capability == "calc.cell.copy_text":
            sheet = self._active_sheet()
            source = sheet.getCellRangeByName(str(arguments["source_cell"]))
            source.setString(str(arguments["source_text"]))
            destination = sheet.getCellRangeByName(str(arguments["destination_cell"]))
            destination.setString(source.getString())
            self._process_events_to_idle()
            return ConnectorRecord("execute", True, {"capability": capability})
        elif capability == "calc.range.cut":
            sheet = self._active_sheet()
            range_name = arguments.get("cut_range", arguments.get("selected_range"))
            if not isinstance(range_name, str) or not range_name:
                raise ConnectorError("Calc cut requires a source-bound range")
            sheet.getCellRangeByName(range_name).clearContents(1023)
            document.calculateAll()
            self._process_events_to_idle()
            return ConnectorRecord("execute", True, {"capability": capability})
        elif capability == "calc.tracked_changes.resolve_all":
            operation = str(arguments.get("operation", ""))
            commands = {
                "accept_all_changes": ".uno:AcceptAllTrackedChanges",
                "reject_all_changes": ".uno:RejectAllTrackedChanges",
            }
            command = commands.get(operation)
            if command is None:
                raise ConnectorError("unsupported Calc tracked-change resolution")
            controller = document.getCurrentController()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(controller.getFrame(), command, "", 0, ())
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "operation": operation}
            )
        elif capability == "calc.print_setup.configure":
            operation = str(arguments.get("operation", ""))
            sheet = self._active_sheet()
            if operation in {
                "define_selected_range_as_print_area",
                "define_print_area_from_selection",
            }:
                range_name = arguments.get("range")
                if not isinstance(range_name, str) or not range_name:
                    raise ConnectorError("Calc print area requires source-bound range")
                sheet.setPrintAreas(
                    (sheet.getCellRangeByName(range_name).getRangeAddress(),)
                )
            elif operation == "set_repeating_row_reference":
                row_reference = arguments.get("row_reference")
                match = re.fullmatch(r"\$(\d+)", str(row_reference))
                if match is None:
                    raise ConnectorError("Calc repeating row must use $N syntax")
                row = int(match.group(1))
                sheet.setTitleRows(
                    sheet.getCellRangeByName(f"A{row}:XFD{row}").getRangeAddress()
                )
                sheet.setPrintTitleRows(True)
            elif operation == "set_repeating_column_reference":
                reference = arguments.get(
                    "column_reference", arguments.get("repeating_column_reference")
                )
                match = re.fullmatch(r"\$([A-Z]+)(?::\$([A-Z]+))?", str(reference))
                if match is None:
                    raise ConnectorError(
                        "Calc repeating columns must use $A or $A:$B syntax"
                    )

                def column_index(label: str) -> int:
                    value = 0
                    for character in label:
                        value = value * 26 + ord(character) - 64
                    return value - 1

                start = column_index(match.group(1))
                end = column_index(match.group(2) or match.group(1))
                sheet.setTitleColumns(
                    sheet.getCellRangeByPosition(
                        start, 0, end, 1048575
                    ).getRangeAddress()
                )
                sheet.setPrintTitleColumns(True)
            elif operation == "delete_print_area":
                sheet.setPrintAreas(())
            elif operation == "select_by_text":
                if arguments.get("mode") != "Shrink print range(s) to width/height":
                    raise ConnectorError("unsupported Calc scaling mode")
                style = self._page_style()
                style.ScaleToPagesX = max(1, int(style.ScaleToPagesX))
                style.ScaleToPagesY = max(1, int(style.ScaleToPagesY))
            elif operation == "increment":
                steps = int(arguments.get("steps", 0))
                axis = arguments.get("axis")
                if steps < 1 or axis not in {"width", "height"}:
                    raise ConnectorError("Calc scale increment is incomplete")
                style = self._page_style()
                property_name = (
                    "ScaleToPagesX" if axis == "width" else "ScaleToPagesY"
                )
                setattr(
                    style,
                    property_name,
                    max(1, int(getattr(style, property_name))) + steps,
                )
            else:
                raise ConnectorError(f"unsupported Calc print operation: {operation}")
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "operation": operation}
            )
        elif capability == "calc.statistics.matrix":
            self._statistics_matrix(arguments)
        elif capability == "calc.statistics.series":
            self._statistics_series(arguments)
        elif capability == "calc.statistics.sampling.periodic":
            self._statistics_periodic_sampling(arguments)
        elif capability in {
            "calc.statistics.simple_report",
            "calc.statistics.chi_square",
        }:
            self._statistics_simple_report(arguments)
        elif capability == "calc.statistics.two_variable_test":
            self._statistics_two_variable_test(arguments)
        elif capability == "calc.statistics.anova":
            self._statistics_anova(arguments)
        elif capability == "calc.formula.direct_commit":
            self._formula_operation(arguments)
        elif capability == "calc.formula.toggle_reference_type":
            sheet = self._active_sheet()
            formula_cell = arguments.get("formula_cell")
            selection = arguments.get("selection")
            if isinstance(formula_cell, str) and formula_cell:
                target = sheet.getCellRangeByName(formula_cell)
            elif isinstance(selection, list) and len(selection) >= 2 and all(
                isinstance(item, str) and item for item in selection
            ):
                target = sheet.getCellRangeByName(
                    f"{selection[0]}:{selection[-1]}"
                )
            else:
                raise ConnectorError(
                    "Calc reference toggle requires a source-bound cell or selection"
                )
            controller = document.getCurrentController()
            controller.select(target)
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(), ".uno:ToggleRelative", "", 0, ()
            )
            self._process_events_to_idle()
        elif capability in {
            "calc.formula.inline_array_correction",
            "calc.formula.text_correction_reject",
            "calc.formula.text_correction_accept",
        }:
            self._formula_correction_commit(arguments)
        elif capability == "calc.format.number_persisted":
            self._number_format_operation(arguments)
        elif capability in {
            "calc.format.cell_properties",
            "calc.format.font_effects",
        }:
            self._cell_format_operation(arguments)
        elif capability == "calc.format.borders":
            self._format_all_borders(arguments)
        elif capability == "calc.row_height.adjust":
            self._row_height_adjust(arguments)
        elif capability == "calc.content.mutate":
            self._content_operation(arguments)
        elif capability == "calc.series.generate":
            self._series_operation(arguments)
        elif capability == "calc.random.degenerate_uniform":
            self._degenerate_uniform_fill(arguments)
        elif capability in {
            "calc.data.consolidate",
            "calc.data.consolidate_persisted",
        }:
            self._consolidation_operation(arguments)
        elif capability == "calc.data.multiple_operations":
            self._multiple_operations(arguments)
        elif capability == "calc.data.goal_seek":
            self._goal_seek(arguments)
        elif capability == "calc.page_style.first_page_header_shared":
            self._page_style().FirstPageHeaderIsShared = bool(
                arguments["target_state"]
            )
        elif capability in {"calc.filter.standard", "calc.filter.copy_result"}:
            self._standard_filter_operation(arguments)
        elif capability == "calc.filter.autofilter.remove":
            range_name = arguments.get("range")
            if not isinstance(range_name, str) or not range_name:
                raise ConnectorError("Calc filter removal range must be source-bound")
            document.getCurrentController().select(
                self._active_sheet().getCellRangeByName(range_name)
            )
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(),
                ".uno:DataFilterRemoveFilter",
                "",
                0,
                (),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "range": range_name}
            )
        elif capability == "calc.pivot.filter":
            applied = self._pivot_filter_operation(arguments)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "filters": applied}
            )
        elif capability in {
            "calc.data.subtotals",
            "calc.data.subtotals_multilevel",
        }:
            self._subtotal_operation(arguments)
        elif capability == "calc.document.persist":
            self._document_persist(arguments)
        elif capability == "calc.sheet.protection_cycle":
            self._sheet_protection_cycle(arguments)
        elif capability == "spreadsheet.range.sort":
            sheet = self._active_sheet()
            target = self._sort_target(sheet, arguments)
            values = arguments.get("values")
            if values is not None:
                if not isinstance(values, list) or not all(
                    isinstance(row, list) for row in values
                ):
                    raise ConnectorError("Calc sort values must be a row matrix")
                target.setDataArray(tuple(tuple(row) for row in values))
            cell_name = arguments.get("cell")
            text = arguments.get("text")
            if isinstance(cell_name, str) and isinstance(text, str):
                sheet.getCellRangeByName(cell_name).setFormula(text)
            operation = str(arguments.get("operation", ""))
            sort_columns = str(arguments.get("orientation", "")).lower() == "left_to_right"
            include_annotations = bool(
                arguments.get("include_annotations", True)
            ) and not sort_columns
            natural_sort = bool(arguments.get("natural_sort", False)) or (
                operation == "natural_sort"
            )
            number_behavior = (
                str(arguments.get("number_behavior", "double"))
                if natural_sort
                else "alpha_numeric"
            )
            include_formats = bool(arguments.get("include_formats", False))
            order = str(arguments.get("order", "")).lower()
            ascending = (
                False
                if order == "descending" or "descending" in operation
                else True
            )
            contains_header = self._sort_contains_header(
                sheet, target, arguments, sort_columns=sort_columns
            )
            successive_anchors = [
                str(arguments[name])
                for name in (
                    "sales_column_cell",
                    "product_column_cell",
                    "salesman_column_cell",
                    "region_column_cell",
                )
                if isinstance(arguments.get(name), str) and arguments[name]
            ]
            anchors = successive_anchors or [None]
            target_address = target.getRangeAddress()
            for anchor in anchors:
                current_target = sheet.getCellRangeByPosition(
                    target_address.StartColumn,
                    target_address.StartRow,
                    target_address.EndColumn,
                    target_address.EndRow,
                )
                self._sort_range(
                    sheet,
                    current_target,
                    ascending=ascending,
                    field_index=self._sort_key_index(
                        sheet,
                        current_target,
                        arguments,
                        sort_columns=sort_columns,
                        anchor_override=anchor,
                    ),
                    contains_header=contains_header,
                    sort_columns=sort_columns,
                    number_behavior=number_behavior,
                    include_formats=include_formats,
                    include_annotations=include_annotations,
                )
            if (
                isinstance(arguments.get("cell"), str)
                and isinstance(arguments.get("text"), str)
                and isinstance(arguments.get("range"), str)
            ):
                self._sort_range(
                    sheet,
                    sheet.getCellRangeByPosition(
                        target_address.StartColumn,
                        target_address.StartRow,
                        target_address.EndColumn,
                        target_address.EndRow,
                    ),
                    ascending=False,
                    field_index=0,
                    contains_header=contains_header,
                    sort_columns=sort_columns,
                    number_behavior=number_behavior,
                    include_formats=include_formats,
                    include_annotations=include_annotations,
                )
        else:
            raise ConnectorError(f"Unsupported Calc capability: {capability}")
        self._process_events_to_idle()
        return ConnectorRecord(
            "execute", True, {"capability": capability, "arguments": arguments}
        )

    def observe(
        self, channel: str, arguments: Mapping[str, Any] | None = None
    ) -> ConnectorRecord:
        arguments = dict(arguments or {})
        document = self._require_document()
        if channel == "calc.sheet.count":
            count = int(document.getSheets().getCount())
            return ConnectorRecord(
                "observe",
                True,
                {"sheet_count_delta": count, "sheets.count": count},
            )
        if channel == "calc.sheet.active":
            sheets = document.getSheets()
            active_name = self._active_sheet().getName()
            index = list(sheets.getElementNames()).index(active_name)
            return ConnectorRecord(
                "observe", True, {"active_sheet_index": index, "index": index}
            )
        if channel == "calc.sheet.name":
            sheet = self._active_sheet()
            get_name = getattr(sheet, "getName", None)
            name = get_name() if callable(get_name) else sheet.Name
            return ConnectorRecord("observe", True, {"name": str(name)})
        if channel == "calc.cell.value":
            value = float(self._cell(arguments).getValue())
            normalized = self._numeric(value)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "cell.value": normalized,
                    "value": normalized,
                    "numeric_value": normalized,
                },
            )
        if channel == "calc.cell.string":
            value = str(self._cell(arguments).getString())
            return ConnectorRecord(
                "observe",
                True,
                {
                    "string": value,
                    "string_value": value,
                    "text": value,
                    "text_value": value,
                    "has_nonempty_text": bool(value),
                    "has_text": bool(value),
                },
            )
        if channel == "calc.range.cells":
            return ConnectorRecord(
                "observe", True, {"cells": self._range_cell_values(arguments)}
            )
        if channel == "calc.draw_objects":
            page = self._sheet(arguments).DrawPage
            get_count = getattr(page, "getCount", None)
            count = get_count() if callable(get_count) else len(page)
            return ConnectorRecord(
                "observe", True, {"draw_object_count": int(count)}
            )
        if channel == "calc.consolidation.settings":
            projection = str(arguments.get("projection", ""))
            descriptor = document.createConsolidationDescriptor(False)
            if projection == "function":
                raw = getattr(
                    descriptor.getFunction(),
                    "value",
                    descriptor.getFunction(),
                )
                value: Any = str(raw).rsplit(".", 1)[-1].title()
            elif projection == "source_range_count":
                value = len(tuple(descriptor.getSources()))
            elif projection == "destination":
                address = descriptor.getStartOutputPosition()
                sheet = document.getSheets().getByIndex(int(address.Sheet))
                column = int(address.Column) + 1
                label = ""
                while column:
                    column, remainder = divmod(column - 1, 26)
                    label = chr(ord("A") + remainder) + label
                value = (
                    f"${sheet.getName()}."
                    f"${label}${int(address.Row) + 1}"
                )
            elif projection == "group_by_row_labels":
                value = bool(descriptor.getUseRowHeaders())
            elif projection == "group_by_column_labels":
                value = bool(descriptor.getUseColumnHeaders())
            else:
                raise ConnectorError(
                    f"unsupported Calc consolidation projection: {projection}"
                )
            return ConnectorRecord("observe", True, {projection: value})
        if channel == "calc.statistics.cell":
            projection = str(arguments.get("projection", ""))
            cell = self._cell(arguments)
            if projection in {
                "string",
                "string_value",
                "text",
                "text_value",
                "display_text",
            }:
                value: Any = str(cell.getString())
            elif projection in {"numeric_value", "value", "number"}:
                value = self._numeric(float(cell.getValue()))
            else:
                match = re.fullmatch(
                    r"numeric_value_rounded_(\d+)_(?:decimal|decimals)",
                    projection,
                )
                if match is not None:
                    value = round(float(cell.getValue()), int(match.group(1)))
                elif projection == "numeric_value_rounded_integer":
                    value = round(float(cell.getValue()))
                elif projection in {"rounded_number", "rounded_numeric_value"}:
                    if "decimal_places" not in arguments:
                        raise ConnectorError(
                            "Calc rounded statistics observer requires decimal_places"
                        )
                    value = round(
                        float(cell.getValue()), int(arguments["decimal_places"])
                    )
                else:
                    raise ConnectorError(
                        f"unsupported Calc statistics cell projection: {projection}"
                    )
            return ConnectorRecord("observe", True, {projection: value})
        if channel == "calc.statistics.range":
            if arguments.get("projection") != "numeric_values":
                raise ConnectorError("unsupported Calc statistics range projection")
            sheet = self._sheet(arguments)
            range_name = arguments.get("range")
            if not isinstance(range_name, str) or not range_name:
                raise ConnectorError(
                    "Calc statistics range observer requires a source-bound range"
                )
            address = sheet.getCellRangeByName(range_name).getRangeAddress()
            values = [
                self._numeric(
                    float(sheet.getCellByPosition(column, row).getValue())
                )
                for row in range(address.StartRow, address.EndRow + 1)
                for column in range(address.StartColumn, address.EndColumn + 1)
            ]
            return ConnectorRecord(
                "observe", True, {"numeric_values": values}
            )
        if channel == "calc.dde_links":
            links = document.DDELinks
            count = int(links.getCount())
            details: dict[str, Any] = {
                "count": count,
                "application": "",
                "file": "",
                "category": "",
            }
            if count:
                link = links.getByIndex(0)
                details.update(
                    {
                        "application": str(link.getApplication()),
                        "file": str(link.getTopic()),
                        "category": str(link.getItem()),
                    }
                )
            return ConnectorRecord("observe", True, details)
        if channel == "calc.cell.formula":
            return ConnectorRecord(
                "observe", True, {"formula": str(self._cell(arguments).getFormula())}
            )
        if channel == "calc.sheet.cells":
            return ConnectorRecord(
                "observe", True, {"cells": self._sheet_cells(arguments)}
            )
        if channel == "calc.validation":
            state = self._validation_state(arguments)
            property_name = arguments.get("property")
            if isinstance(property_name, str) and property_name:
                if property_name not in state:
                    raise ConnectorError(
                        f"unsupported Calc validation property: {property_name}"
                    )
                projection = (
                    "selected_text" if property_name == "allow" else "text"
                )
                return ConnectorRecord(
                    "observe", True, {projection: state[property_name]}
                )
            return ConnectorRecord("observe", True, state)
        if channel == "calc.position_display":
            return ConnectorRecord(
                "observe", True, {"text": self._position_display(arguments)}
            )
        if channel == "calc.print_settings":
            return ConnectorRecord(
                "observe", True, self._print_settings(arguments)
            )
        if channel == "calc.page_scale":
            style = self._page_style()
            width = int(style.ScaleToPagesX)
            height = int(style.ScaleToPagesY)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "scaling_mode": (
                        "Shrink print range(s) to width/height"
                        if width > 0 or height > 0
                        else "Reduce/enlarge printout"
                    ),
                    "page_width_text": str(width),
                    "page_height_text": str(height),
                },
            )
        if channel == "calc.row.visibility":
            projection = str(arguments.get("projection", ""))
            sheet = self._sheet(arguments)
            indices = arguments.get("row_indices_zero_based", arguments.get("row_indices"))
            if indices is None:
                indices = [arguments.get("row_index")]
            if not isinstance(indices, list) or not indices or any(
                isinstance(index, bool) or index is None or int(index) < 0
                for index in indices
            ):
                raise ConnectorError("Calc row visibility indices are invalid")
            hidden = [
                not bool(sheet.getRows().getByIndex(int(index)).IsVisible)
                for index in indices
            ]
            if projection == "hidden":
                value: Any = hidden[0]
            elif projection == "visible":
                value = not hidden[0]
            elif projection == "all_hidden":
                value = all(hidden)
            else:
                raise ConnectorError(
                    f"unsupported Calc row-visibility projection: {projection}"
                )
            return ConnectorRecord("observe", True, {projection: value})
        if channel == "calc.page.style":
            projection = str(arguments.get("projection", ""))
            property_name = {
                "header_on": "HeaderIsOn",
                "footer_on": "FooterIsOn",
                "first_page_header_is_shared": "FirstPageHeaderIsShared",
                "first_page_footer_is_shared": "FirstPageFooterIsShared",
            }.get(projection)
            if property_name is None:
                raise ConnectorError(
                    f"unsupported Calc page-style projection: {projection}"
                )
            return ConnectorRecord(
                "observe", True, {projection: bool(getattr(self._page_style(), property_name))}
            )
        if channel == "calc.cell.hyperlinks":
            fields = tuple(self._cell(arguments).getTextFields())
            details: dict[str, Any] = {"count": len(fields)}
            if "index" in arguments:
                index = int(arguments["index"])
                if index < 0 or index >= len(fields):
                    raise ConnectorError(
                        f"Calc hyperlink index {index} does not exist"
                    )
                details["url"] = str(fields[index].URL)
            elif fields:
                details["url"] = str(fields[0].URL)
            return ConnectorRecord("observe", True, details)
        if channel == "calc.range.numeric_sequence":
            return ConnectorRecord(
                "observe",
                True,
                {
                    "numeric_arithmetic_sequence": self._numeric_sequence(
                        arguments
                    )
                },
            )
        if channel == "calc.database_range.autofilter":
            table_index = int(arguments.get("table_index", 0))
            if table_index < 0:
                raise ConnectorError("Calc database-range index must be non-negative")
            ranges = document.getPropertyValue("UnnamedDatabaseRanges")
            value = bool(ranges.getByTable(table_index).AutoFilter)
            return ConnectorRecord(
                "observe", True, {"auto_filter_enabled": value}
            )
        if channel == "calc.pivot.item_visibility":
            sheet = self._sheet(arguments)
            column = arguments.get("column_index")
            row = arguments.get("row_index", 0)
            entry = arguments.get("entry_index")
            if any(
                isinstance(value, bool) or not isinstance(value, int) or value < 0
                for value in (column, row, entry)
            ):
                raise ConnectorError(
                    "Calc pivot visibility observer requires source-bound indices"
                )
            _table, field = self._pivot_table_field_at(
                sheet, column_index=column, row_index=row
            )
            items = field.getItems()
            if entry >= int(items.getCount()):
                raise ConnectorError("Calc pivot visibility entry index is outside the field")
            checked = not self._pivot_item_hidden(items.getByIndex(entry))
            return ConnectorRecord(
                "observe", True, {"is_checked": "true" if checked else "false"}
            )
        if channel == "calc.cell.comment":
            text = str(self._cell(arguments).getAnnotation().getString())
            projection = (
                "annotation_text" if "table" in arguments else "text"
            )
            return ConnectorRecord(
                "observe", True, {projection: text if text else None}
            )
        if channel == "calc.cell.background":
            return ConnectorRecord(
                "observe",
                True,
                {"background_color": int(self._cell(arguments).CellBackColor)},
            )
        if channel == "calc.cell.format":
            cell = self._cell(arguments)
            weight = float(cell.CharWeight)
            posture = str(
                getattr(cell.CharPosture, "value", cell.CharPosture)
            ).rsplit(".", 1)[-1].upper()
            style = "Bold" if weight >= 150 else (
                "Italic" if posture not in {"NONE", "0", "FONT_SLANT_NONE"} else "Regular"
            )
            return ConnectorRecord("observe", True, {"font_style": style})
        if channel == "calc.cell.property":
            property_name = arguments.get("property")
            if not isinstance(property_name, str) or not property_name:
                raise ConnectorError("Calc cell property observer needs a property")
            value = getattr(self._cell(arguments), property_name)
            if not isinstance(value, (bool, int, float, str)):
                value = str(getattr(value, "value", value)).rsplit(".", 1)[-1]
            return ConnectorRecord("observe", True, {"property_value": value})
        if channel == "calc.cell.formatting":
            projection = str(arguments.get("projection", ""))
            cell = self._cell(arguments)
            tail = lambda value: str(getattr(value, "value", value)).rsplit(".", 1)[-1].upper()
            if projection == "outer_line_width":
                edge = str(arguments.get("edge", "")).lower()
                name = {
                    "top": "TopBorder",
                    "bottom": "BottomBorder",
                    "left": "LeftBorder",
                    "right": "RightBorder",
                }.get(edge)
                if name is None:
                    raise ConnectorError("Calc border observer edge is invalid")
                value: Any = int(getattr(getattr(cell, name), "OuterLineWidth"))
            elif projection == "rotation_degrees":
                value = int(round(int(cell.RotateAngle) / 100))
            elif projection in {
                "horizontal_alignment",
                "vertical_alignment",
                "indent_matches_applied_value",
                "vertically_stacked",
                "wrap_text",
                "hyphenation",
                "text_direction",
                "forbidden_character_rules_enabled",
            }:
                horizontal = tail(cell.HoriJustify)
                vertical = tail(cell.VertJustify)
                value = {
                    "horizontal_alignment": {
                        "0": "Standard",
                        "1": "Left",
                        "2": "Center",
                        "3": "Right",
                        "4": "Block",
                        "5": "Repeat",
                    }.get(horizontal, horizontal.title()),
                    "vertical_alignment": {
                        "0": "Standard",
                        "1": "Top",
                        "2": "Center",
                        "3": "Bottom",
                    }.get(vertical, vertical.title()),
                    "indent_matches_applied_value": int(cell.ParaIndent) > 0,
                    "vertically_stacked": tail(cell.Orientation) == "STACKED",
                    "wrap_text": bool(cell.IsTextWrapped),
                    "hyphenation": bool(cell.ParaIsHyphenation),
                    "text_direction": (
                        "Left-to-right (LTR)"
                        if tail(cell.WritingMode) in {"LR_TB", "0"}
                        else tail(cell.WritingMode)
                    ),
                    "forbidden_character_rules_enabled": bool(
                        cell.ParaIsForbiddenRules
                    ),
                }[projection]
            elif projection in {"selected", "selected_value", "display_text", "format_code", "text"}:
                section = str(arguments.get("section", ""))
                option = str(arguments.get("option", arguments.get("property", "")))
                effect = str(arguments.get("effect", ""))
                script = str(arguments.get("script", ""))
                if section == "Cell protection":
                    protection = cell.CellProtection
                    value = {
                        "hide_formula": bool(protection.IsFormulaHidden),
                        "hide_all": bool(protection.IsHidden),
                        "hide_when_printing": bool(protection.IsPrintHidden),
                    }[option]
                elif effect:
                    if effect == "relief":
                        value = "Embossed" if int(cell.CharRelief) == 1 else "None"
                    elif effect in {"overline", "strikeout", "underline"}:
                        prop = {
                            "overline": "CharOverline",
                            "strikeout": "CharStrikeout",
                            "underline": "CharUnderline",
                        }[effect]
                        value = "Single" if int(getattr(cell, prop)) == 1 else "None"
                    elif effect == "emphasis":
                        value = "Dot" if int(cell.CharEmphasis) in {1, 11} else "None"
                    elif effect == "emphasis_position":
                        value = "Below text" if int(cell.CharEmphasis) == 11 else "None"
                    else:
                        raise ConnectorError("Calc formatting effect is invalid")
                elif script:
                    suffix = {
                        "western": "",
                        "east_asian": "Asian",
                        "complex_text": "Complex",
                    }[script]
                    if option == "size":
                        value = f"{float(getattr(cell, 'CharHeight' + suffix)):g} pt"
                    elif option == "language":
                        locale = getattr(cell, "CharLocale" + suffix)
                        language = str(locale.Language)
                        country = str(locale.Country)
                        value = (
                            "[None]"
                            if language.lower() in {"", "zxx"}
                            else "-".join(
                                item for item in (language, country) if item
                            )
                        )
                    else:
                        raise ConnectorError("Calc script formatting property is invalid")
                else:
                    details = self._number_format_details(cell)
                    key = "format_code" if projection in {"format_code", "text"} else option
                    if key not in details:
                        raise ConnectorError("Calc number-format projection is invalid")
                    value = details[key]
            else:
                raise ConnectorError(
                    f"unsupported Calc formatting projection: {projection}"
                )
            return ConnectorRecord("observe", True, {projection: value})
        if channel == "calc.comment.count":
            sheets = document.getSheets()
            count = sum(
                int(sheets.getByIndex(index).getAnnotations().getCount())
                for index in range(sheets.getCount())
            )
            return ConnectorRecord("observe", True, {"item_count": count})
        if channel == "calc.row.height":
            sheet = self._active_sheet()
            if isinstance(arguments.get("cell"), str):
                row_index = sheet.getCellRangeByName(
                    str(arguments["cell"])
                ).getCellAddress().Row
            else:
                row_number = int(arguments.get("row", 1))
                if row_number < 1:
                    raise ConnectorError("Calc row number must be positive")
                row_index = row_number - 1
            row = sheet.getRows().getByIndex(row_index)
            height = int(row.Height)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "formatted_height": f"{height / 1000:.2f} cm",
                    "text": f"{height / 1000:.2f} cm",
                    "uses_default_height": str(bool(row.OptimalHeight)).lower(),
                },
            )
        if channel == "calc.column.width":
            column = str(arguments.get("column", ""))
            if not re.fullmatch(r"[A-Za-z]+", column):
                raise ConnectorError("Calc column must be an A1 column label")
            sheet = self._active_sheet()
            address = sheet.getCellRangeByName(f"{column.upper()}1").getCellAddress()
            width = int(sheet.getColumns().getByIndex(address.Column).Width)
            return ConnectorRecord(
                "observe", True, {"formatted_width": f"{width / 1000:.2f} cm"}
            )
        if channel == "calc.cell.number_format":
            cell = self._cell(arguments)
            properties = document.getNumberFormats().getByKey(int(cell.NumberFormat))
            format_code = str(properties.FormatString)
            mantissa = format_code.upper().split("E", 1)[0]
            decimal_places = (
                len(mantissa.rsplit(".", 1)[-1]) if "." in mantissa else 0
            )
            leading_zeroes = len(mantissa.split(".", 1)[0])
            return ConnectorRecord(
                "observe",
                True,
                {
                    "selected_category": (
                        "Scientific"
                        if re.search(r"E[+-]", format_code.upper())
                        else "Number"
                    ),
                    "decimal_places_text": str(decimal_places),
                    "leading_zeroes_text": str(leading_zeroes),
                    "format_code_text": format_code,
                },
            )
        if channel == "libreoffice_calc.checkpoint_bundle":
            routes = arguments.get("routes")
            if not isinstance(routes, list) or not routes:
                raise ConnectorError("Calc checkpoint bundle requires routes")
            states: dict[str, dict[str, Any]] = {}
            observation_cache: dict[Any, Mapping[str, Any]] = {}
            for route in routes:
                if not isinstance(route, Mapping):
                    raise ConnectorError("Calc checkpoint route is invalid")
                observer = str(route["observer"])
                observer_arguments = route.get("arguments", {})
                cache_key = (
                    observer,
                    self._observer_cache_key(observer_arguments),
                )
                observed = observation_cache.get(cache_key)
                if observed is None:
                    observed = self.observe(
                        observer, observer_arguments
                    ).details
                    observation_cache[cache_key] = observed
                connector_projection = str(route["connector_projection"])
                if connector_projection not in observed:
                    raise ConnectorError(
                        "Calc checkpoint observer omitted projection: "
                        + connector_projection
                    )
                states[str(route["checkpoint_id"])] = {
                    str(route["source_projection"]): observed[connector_projection]
                }
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "checkpoint_states": states},
            )
        raise ConnectorError(f"Unsupported Calc observation channel: {channel}")

    def export_artifact(self, path: Path) -> ConnectorRecord:
        document = self._require_document()
        path = path.resolve()
        if path.suffix.lower() != ".ods":
            raise ConnectorError("Calc artifact path must end with .ods")
        path.parent.mkdir(parents=True, exist_ok=True)
        document.storeToURL(
            self._load_uno().systemPathToFileUrl(str(path)),
            self._dispatch_properties(FilterName="calc8", Overwrite=True),
        )
        return ConnectorRecord(
            "export_artifact", True, {"path": str(path), "format": "ods"}
        )


class LibreOfficeImpressUNOConnector(LibreOfficeUNOConnector):
    app_id = IMPRESS_APP
    capability_catalog = {
        "presentation.slide.duplicate": {
            "command": "impress-duplicate-current-slide",
            "observer": "impress.presentation",
            "arguments": [],
            "semantic_projection_map": {"current_slide": "current_slide"},
            "artifact_observer": None,
        },
        "presentation.slide.rename": {
            "command": "impress-rename-current-slide",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["name"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "slide_rename_dialog:name": {
                    "observer": "impress.slide.name",
                    "semantic_projection_map": {"name": "name"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.table.insert": {
            "command": "impress-insert-table",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["columns", "rows"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "presentation_document:bound_rect.height": {
                    "observer": "impress.shape.bound_rect",
                    "semantic_projection_map": {
                        "bound_rect.height": "bound_rect.height"
                    },
                },
                "presentation_document:bound_rect.width": {
                    "observer": "impress.shape.bound_rect",
                    "semantic_projection_map": {
                        "bound_rect.width": "bound_rect.width"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.object.resize": {
            "command": "impress-resize-object",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["width", "height", "unit"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "presentation_document:bound_rect.height": {
                    "observer": "impress.shape.bound_rect",
                    "semantic_projection_map": {
                        "bound_rect.height": "bound_rect.height"
                    },
                },
                "presentation_document:bound_rect.width": {
                    "observer": "impress.shape.bound_rect",
                    "semantic_projection_map": {
                        "bound_rect.width": "bound_rect.width"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.slide.insert": {
            "command": "impress-insert-slides",
            "observer": "impress.presentation",
            "arguments": ["count"],
            "semantic_projection_map": {"slide_count": "slide_count"},
            "artifact_observer": "connector_reopen",
        },
        "presentation.master.elements": {
            "command": "impress-toggle-master-element",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["element"],
            "allowed_argument_values": {
                "element": ["footer", "date_time"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "master_elements_settings:selected": {
                    "observer": "impress.master.element",
                    "semantic_projection_map": {"selected": "selected"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.master.assignment": {
            "command": "impress-insert-assign-master",
            "observer": "impress.master.assignment",
            "arguments": [],
            "semantic_projection_map": {
                "selected_master_name": "selected_master_name"
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.search.find": {
            "command": "impress-find-text",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["search_text"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "presentation_view:current_slide_number": {
                    "observer": "impress.presentation",
                    "prestate_required": False,
                    "semantic_projection_map": {
                        "current_slide_number": "current_slide_number"
                    },
                },
                "presentation_document:text": {
                    "observer": "impress.shape.text",
                    "semantic_projection_map": {"text": "text"},
                },
            },
            "artifact_observer": None,
        },
        "presentation.search.replace": {
            "command": "impress-replace-text",
            "observer": "impress.checkpoint.bundle",
            "arguments": [
                "search_text",
                "match_case_enabled",
                "replacement_text",
                "operation",
            ],
            "optional_arguments": ["invocation_count"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["replace_match", "replace_all"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "presentation_view:current_slide_number": {
                    "observer": "impress.presentation",
                    "prestate_required": False,
                    "semantic_projection_map": {
                        "current_slide_number": "current_slide_number"
                    },
                },
                "presentation_document:text": {
                    "observer": "impress.shape.text",
                    "semantic_projection_map": {"text": "text"},
                },
            },
            "artifact_observer": None,
        },
        "presentation.styles.create": {
            "command": "impress-create-style-from-object",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["source_object_name", "style_name"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_style_hierarchy:name": {
                    "observer": "impress.style.user_defined",
                    "semantic_projection_map": {
                        "name": "name"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.image.insert": {
            "command": "impress-insert-image",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["asset"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_slide_shape:width": {
                    "observer": "impress.shape.size",
                    "semantic_projection_map": {"width": "width"},
                },
                "inspect_slide_shape:height": {
                    "observer": "impress.shape.size",
                    "semantic_projection_map": {"height": "height"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.image.resize": {
            "command": "impress-restore-image-original-size",
            "observer": "impress.checkpoint.bundle",
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_shape_properties:size.width": {
                    "observer": "impress.shape.size",
                    "semantic_projection_map": {"size.width": "width"},
                },
                "inspect_shape_properties:size.height": {
                    "observer": "impress.shape.size",
                    "semantic_projection_map": {"size.height": "height"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.object.select": {
            "command": "impress-select-object-by-type",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["object_type"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "presentation_document:current_selection_implementation_name": {
                    "observer": "impress.selection",
                    "prestate_required": False,
                    "semantic_projection_map": {
                        "current_selection_implementation_name": "implementation_name"
                    },
                },
            },
            "artifact_observer": None,
        },
        "presentation.master_page.configure_background": {
            "command": "impress-set-master-background-full-size",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["master_page_index", "enabled"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_page_properties:background.fill_style": {
                    "observer": "impress.page.properties",
                    "semantic_projection_map": {
                        "background.fill_style": "background.fill_style"
                    },
                },
                "inspect_page_properties:border_left": {
                    "observer": "impress.page.properties",
                    "semantic_projection_map": {"border_left": "border_left"},
                },
                "inspect_page_properties:border_right": {
                    "observer": "impress.page.properties",
                    "semantic_projection_map": {"border_right": "border_right"},
                },
                "inspect_page_properties:border_top": {
                    "observer": "impress.page.properties",
                    "semantic_projection_map": {"border_top": "border_top"},
                },
                "inspect_page_properties:border_bottom": {
                    "observer": "impress.page.properties",
                    "semantic_projection_map": {"border_bottom": "border_bottom"},
                },
                "inspect_master_page_properties:background_full_size": {
                    "observer": "impress.master.background_full_size",
                    "semantic_projection_map": {
                        "background_full_size": "background_full_size"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.clipboard.paste_special": {
            "command": "impress-paste-spreadsheet-range",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["cells", "range", "selected_format"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_presentation:count": {
                    "observer": "impress.presentation",
                    "semantic_projection_map": {"count": "shape_count"},
                },
                "parse_presentation:size.width": {
                    "observer": "impress.shape.size",
                    "semantic_projection_map": {"size.width": "width"},
                },
                "parse_presentation:size.height": {
                    "observer": "impress.shape.size",
                    "semantic_projection_map": {"size.height": "height"},
                },
            },
            "artifact_observer": None,
        },
        "presentation.embedded_object.activate": {
            "command": "impress-activate-embedded-object",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["name"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "spreadsheet_cell:string": {
                    "observer": "impress.active_spreadsheet.cell",
                    "semantic_projection_map": {"string": "string"},
                },
            },
            "artifact_observer": None,
        },
        "presentation.document.protection": {
            "command": "impress-save-readonly-password",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["operation"],
            "optional_arguments": [
                "output_file_name",
                "readonly_password",
                "readonly_password_confirmation",
                "reopened_file_name",
                "output_format",
                "format_conversion_confirmation",
                "password",
            ],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "save_and_reopen_readonly_password_protected_document"
                ],
            },
            "allowed_argument_suffixes": {
                "output_file_name": [".odp"],
                "reopened_file_name": [".odp"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "presentation_document:is_readonly": {
                    "observer": "impress.document.readonly",
                    "semantic_projection_map": {"is_readonly": "is_readonly"},
                },
            },
            "artifact_observer": None,
        },
        "presentation.custom_show.create": {
            "command": "impress-create-custom-show",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["name", "source_slide_indices"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_custom_show_editor:text": {
                    "observer": "impress.custom.show",
                    "semantic_projection_map": {"text": "text"},
                },
                "inspect_custom_show_editor:children_count": {
                    "observer": "impress.custom.show",
                    "semantic_projection_map": {
                        "children_count": "children_count"
                    },
                },
                "inspect_custom_show_dialog:children_count": {
                    "observer": "impress.custom.show",
                    "semantic_projection_map": {
                        "children_count": "children_count"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.slideshow.range": {
            "command": "impress-set-slideshow-range",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["operation"],
            "optional_arguments": ["position"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "enable_start_from_slide",
                    "select_starting_slide_by_position",
                ],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "slideshow_settings:checked": {
                    "observer": "impress.slideshow.setting",
                    "semantic_projection_map": {"checked": "checked"},
                },
                "slideshow_settings:selected_entry_text": {
                    "observer": "impress.slideshow.setting",
                    "semantic_projection_map": {
                        "selected_entry_text": "selected_entry_text"
                    },
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.slideshow.navigation": {
            "command": "impress-toggle-slideshow-navigation",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["operation"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "toggle_manual_slide_advance",
                    "toggle_change_slides_by_click",
                ],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "slideshow_settings:selected": {
                    "observer": "impress.slideshow.setting",
                    "semantic_projection_map": {"selected": "selected"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.slideshow.pointer": {
            "command": "impress-toggle-slideshow-pointer",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["operation"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": [
                    "toggle_pointer_visibility",
                    "toggle_pointer_as_pen",
                ],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "slideshow_settings:selected": {
                    "observer": "impress.slideshow.setting",
                    "semantic_projection_map": {"selected": "selected"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
        "presentation.slideshow.animation": {
            "command": "impress-toggle-slideshow-animation",
            "observer": "impress.checkpoint.bundle",
            "arguments": ["operation"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {
                "operation": ["toggle_animations_allowed"],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "slideshow_settings:selected": {
                    "observer": "impress.slideshow.setting",
                    "semantic_projection_map": {"selected": "selected"},
                },
            },
            "artifact_observer": "connector_reopen",
        },
    }
    identity_observer_catalog: Mapping[tuple[str, str], str] = MappingProxyType({})

    def __init__(self, **options: Any):
        super().__init__(**options)
        self._asset_paths: dict[str, Path] = {}
        self._tempdirs: list[tempfile.TemporaryDirectory[str]] = []

    def reset(self, seed: Mapping[str, Any] | None = None) -> ConnectorRecord:
        if self.desktop is None:
            raise ConnectorError("connect must be called before reset")
        if self.document is not None and self.owns_document:
            self._close_document(self.document)
        seed = dict(seed or {})
        raw_assets = seed.get("asset_paths", {})
        if not isinstance(raw_assets, Mapping):
            raise ConnectorError("Impress seed asset_paths must be an object")
        asset_paths: dict[str, Path] = {}
        for name, raw_path in raw_assets.items():
            if not isinstance(name, str) or not isinstance(raw_path, str):
                raise ConnectorError("Impress seed asset mapping is invalid")
            path = Path(raw_path).expanduser().resolve()
            if not path.is_file():
                raise ConnectorError(f"Impress seed asset does not exist: {path}")
            asset_paths[name] = path
        self._asset_paths = asset_paths
        artifact = seed.get("artifact_path")
        uno = self._load_uno()
        if artifact is None:
            load_url = "private:factory/simpress"
            artifact_path = None
        else:
            if not isinstance(artifact, str) or not artifact:
                raise ConnectorError("Impress artifact_path must be a non-empty string")
            artifact_path = Path(artifact).expanduser().resolve()
            if not artifact_path.is_file():
                raise ConnectorError(
                    f"Impress seed artifact does not exist: {artifact_path}"
                )
            load_url = uno.systemPathToFileUrl(str(artifact_path))
        self.document = self.desktop.loadComponentFromURL(load_url, "_blank", 0, ())
        if self.document is None or not self.document.supportsService(
            "com.sun.star.presentation.PresentationDocument"
        ):
            raise ConnectorError("LibreOffice did not load an Impress document")
        self.owns_document = True
        self._seed_artifact_path = artifact_path
        return ConnectorRecord(
            "reset",
            True,
            {
                "document": "impress",
                "artifact_path": (
                    str(artifact_path) if artifact_path is not None else None
                ),
                "asset_names": sorted(asset_paths),
            },
        )

    def _impress_page(self, arguments: Mapping[str, Any]) -> Any:
        pages = self._require_document().DrawPages
        if "slide_number" in arguments:
            number = int(arguments["slide_number"])
            if number < 1:
                raise ConnectorError("slide_number must be positive")
            index = number - 1
        else:
            index = int(arguments.get("slide_index", arguments.get("slide", 0)))
        if index < 0 or index >= self._collection_count(pages):
            raise ConnectorError(f"Impress slide index does not exist: {index}")
        return pages.getByIndex(index)

    def _unique_table_shape(self) -> Any:
        matches = []
        pages = self._require_document().DrawPages
        for page_index in range(pages.getCount()):
            page = pages.getByIndex(page_index)
            for shape_index in range(page.getCount()):
                shape = page.getByIndex(shape_index)
                supports = getattr(shape, "supportsService", None)
                model = getattr(shape, "Model", None)
                if (
                    callable(supports)
                    and (
                        supports("com.sun.star.drawing.TableShape")
                        or supports("com.sun.star.presentation.TableShape")
                    )
                ) or callable(getattr(model, "getCellByPosition", None)):
                    matches.append(shape)
        if len(matches) != 1:
            raise ConnectorError(
                "Impress table operation requires exactly one table shape"
            )
        return matches[0]

    @staticmethod
    def _length_in_hundredth_mm(value: Any, unit: str) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConnectorError("Impress size must be numeric")
        factors = {
            "centimeter": 1000.0,
            "centimeters": 1000.0,
            "millimeter": 100.0,
            "millimeters": 100.0,
            "inch": 2540.0,
            "inches": 2540.0,
            "point": 2540.0 / 72.0,
            "points": 2540.0 / 72.0,
        }
        factor = factors.get(unit.strip().lower())
        if factor is None:
            raise ConnectorError(f"unsupported Impress measurement unit: {unit}")
        return int(round(float(value) * factor))

    @staticmethod
    def _external_graphic_links(document: Any) -> list[str]:
        links: list[str] = []
        pages = document.DrawPages
        for page_index in range(pages.getCount()):
            page = pages.getByIndex(page_index)
            for shape_index in range(page.getCount()):
                shape = page.getByIndex(shape_index)
                supports = getattr(shape, "supportsService", None)
                if callable(supports) and not supports(
                    "com.sun.star.drawing.GraphicObjectShape"
                ):
                    continue
                for name in ("GraphicURL", "GraphicStreamURL"):
                    value = getattr(shape, name, "")
                    if (
                        isinstance(value, str)
                        and value
                        and not value.startswith(
                            (
                                "vnd.sun.star.GraphicObject:",
                                "vnd.sun.star.Package:",
                            )
                        )
                        and value not in links
                    ):
                        links.append(value)
        return links

    @staticmethod
    def _text_matches(value: str, query: str, *, match_case: bool) -> list[tuple[int, int]]:
        flags = 0 if match_case else re.IGNORECASE
        return [
            match.span()
            for match in re.finditer(re.escape(query), value, flags=flags)
        ]

    @staticmethod
    def _shape_text(shape: Any) -> Any | None:
        text = getattr(shape, "Text", None)
        if text is None and callable(getattr(shape, "createTextCursor", None)):
            text = shape
        return text

    def _presentation_text_matches(
        self, query: str, *, match_case: bool
    ) -> list[tuple[Any, Any, Any, int, int]]:
        matches = []
        pages = self._require_document().DrawPages
        for page_index in range(pages.getCount()):
            page = pages.getByIndex(page_index)
            for shape_index in range(page.getCount()):
                shape = page.getByIndex(shape_index)
                text = self._shape_text(shape)
                value = getattr(text, "String", None)
                if not isinstance(value, str):
                    value = getattr(shape, "String", None)
                if not isinstance(value, str):
                    continue
                for start, end in self._text_matches(
                    value, query, match_case=match_case
                ):
                    matches.append((page, shape, text, start, end))
        return matches

    def _shape_by_public_name(self, name: str) -> Any:
        matches = []
        pages = self._require_document().DrawPages
        for page_index in range(pages.getCount()):
            page = pages.getByIndex(page_index)
            for shape_index in range(page.getCount()):
                shape = page.getByIndex(shape_index)
                get_name = getattr(shape, "getName", None)
                public_name = (
                    get_name() if callable(get_name) else getattr(shape, "Name", None)
                )
                if public_name == name:
                    matches.append(shape)
        if len(matches) != 1:
            raise ConnectorError(
                f"Impress object name did not resolve uniquely: {name!r}"
            )
        return matches[0]

    def _graphic_style_family(self) -> Any:
        document = self._require_document()
        get_families = getattr(document, "getStyleFamilies", None)
        families = (
            get_families()
            if callable(get_families)
            else getattr(document, "StyleFamilies", None)
        )
        get_names = getattr(families, "getElementNames", None)
        if not callable(get_names):
            raise ConnectorError("Impress document has no public style families")
        names = [name for name in get_names() if "graphic" in str(name).casefold()]
        if len(names) != 1:
            raise ConnectorError("Impress graphic style family is not unambiguous")
        return families.getByName(names[0])

    def _user_defined_style_names(self) -> list[str]:
        family = self._graphic_style_family()
        names = []
        for name in family.getElementNames():
            style = family.getByName(name)
            is_user_defined = getattr(style, "isUserDefined", None)
            if not callable(is_user_defined) or not bool(is_user_defined()):
                continue
            display_name = getattr(style, "DisplayName", None)
            if not isinstance(display_name, str) or not display_name:
                get_name = getattr(style, "getName", None)
                display_name = get_name() if callable(get_name) else str(name)
            names.append(str(display_name))
        return names

    def _unique_shape_supporting(self, service: str) -> Any:
        matches = []
        pages = self._require_document().DrawPages
        for page_index in range(pages.getCount()):
            page = pages.getByIndex(page_index)
            for shape_index in range(page.getCount()):
                shape = page.getByIndex(shape_index)
                supports = getattr(shape, "supportsService", None)
                if callable(supports) and supports(service):
                    matches.append(shape)
        if len(matches) != 1:
            raise ConnectorError(
                f"Impress shape service did not resolve uniquely: {service}"
            )
        return matches[0]

    @staticmethod
    def _text_range(text: Any, start: int, end: int) -> Any:
        create_cursor = getattr(text, "createTextCursor", None)
        if not callable(create_cursor):
            raise ConnectorError("Impress text object has no public XTextCursor")
        cursor = create_cursor()
        cursor.gotoStart(False)
        if start and not cursor.goRight(start, False):
            raise ConnectorError("Impress text cursor could not reach match start")
        if end > start and not cursor.goRight(end - start, True):
            raise ConnectorError("Impress text cursor could not select match")
        return cursor

    def execute(
        self, capability: str, arguments: Mapping[str, Any]
    ) -> ConnectorRecord:
        document = self._require_document()
        if capability == "presentation.slide.duplicate":
            controller = document.getCurrentController()
            current = controller.getCurrentPage()
            duplicate = getattr(document, "duplicate", None)
            if not callable(duplicate):
                raise ConnectorError(
                    "Impress document does not expose XDrawPageDuplicator"
                )
            duplicated = duplicate(current)
            set_current = getattr(controller, "setCurrentPage", None)
            if callable(set_current):
                set_current(duplicated)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "slide_count": document.DrawPages.getCount(),
                },
            )
        if capability == "presentation.slide.rename":
            name = arguments.get("name")
            if not isinstance(name, str) or not name:
                raise ConnectorError("Impress slide name must be non-empty")
            page = document.getCurrentController().getCurrentPage()
            set_name = getattr(page, "setName", None)
            if callable(set_name):
                set_name(name)
            else:
                page.Name = name
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "name": name}
            )
        if capability == "presentation.table.insert":
            rows = int(arguments.get("rows", 0))
            columns = int(arguments.get("columns", 0))
            if rows < 1 or columns < 1:
                raise ConnectorError("Impress table dimensions must be positive")
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(),
                ".uno:InsertTable",
                "",
                0,
                self._dispatch_properties(Columns=columns, Rows=rows),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "rows": rows, "columns": columns},
            )
        if capability == "presentation.object.resize":
            width = arguments.get("width")
            height = arguments.get("height")
            unit = arguments.get("unit")
            if not isinstance(unit, str):
                raise ConnectorError("Impress resize requires a measurement unit")
            size = self._load_uno().createUnoStruct("com.sun.star.awt.Size")
            size.Width = self._length_in_hundredth_mm(width, unit)
            size.Height = self._length_in_hundredth_mm(height, unit)
            self._unique_table_shape().setSize(size)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "width": size.Width,
                    "height": size.Height,
                },
            )
        if capability == "presentation.slide.insert":
            count = arguments.get("count")
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise ConnectorError("Impress slide insertion count must be positive")
            pages = document.DrawPages
            inserted = None
            for _ in range(count):
                inserted = pages.insertNewByIndex(pages.getCount())
            set_current = getattr(document.getCurrentController(), "setCurrentPage", None)
            if inserted is not None and callable(set_current):
                set_current(inserted)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "inserted": count},
            )
        if capability == "presentation.master.elements":
            element = arguments.get("element")
            property_name = {
                "footer": "FooterVisible",
                "date_time": "DateTimeVisible",
                "page_number": "SlideNumberVisible",
            }.get(element)
            if property_name is None:
                raise ConnectorError(f"unsupported master element: {element}")
            if element == "page_number":
                raise ConnectorError(
                    "Impress page-number master checkbox has no equivalent "
                    "public persisted observer in this runtime"
                )
            page = document.DrawPages.getByIndex(0)
            draw_page_property = {
                "FooterVisible": "IsFooterVisible",
                "DateTimeVisible": "IsDateTimeVisible",
                "SlideNumberVisible": "IsPageNumberVisible",
            }[property_name]
            setattr(page, draw_page_property, not bool(getattr(page, draw_page_property)))
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "element": element},
            )
        if capability == "presentation.master.assignment":
            masters = document.MasterPages
            new_master = masters.insertNewByIndex(masters.getCount())
            document.DrawPages.getByIndex(0).setMasterPage(new_master)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "master_count": masters.getCount()},
            )
        if capability in {
            "presentation.search.find",
            "presentation.search.replace",
        }:
            search_text = arguments.get("search_text")
            if not isinstance(search_text, str) or not search_text:
                raise ConnectorError("Impress search text must be non-empty")
            if capability == "presentation.search.find":
                matches = self._presentation_text_matches(
                    search_text, match_case=False
                )
                if not matches:
                    raise ConnectorError("Impress search found no matching text")
                page, shape, text, start, end = matches[0]
                controller = document.getCurrentController()
                set_current = getattr(controller, "setCurrentPage", None)
                if not callable(set_current):
                    raise ConnectorError(
                        "Impress controller has no public current-page setter"
                    )
                set_current(page)
                selected = controller.select(self._text_range(text, start, end))
                if not selected and not controller.select(shape):
                    raise ConnectorError("Impress controller rejected search match")
                self._process_events_to_idle()
                return ConnectorRecord(
                    "execute",
                    True,
                    {"capability": capability, "search_text": search_text},
                )
            replacement = arguments.get("replacement_text")
            match_case = arguments.get("match_case_enabled")
            operation = arguments.get("operation")
            if not isinstance(replacement, str) or not isinstance(match_case, bool):
                raise ConnectorError(
                    "Impress replacement requires text and boolean match-case"
                )
            matches = self._presentation_text_matches(
                search_text, match_case=match_case
            )
            if not matches:
                raise ConnectorError("Impress replacement found no matching text")
            if operation == "replace_match":
                invocation_count = arguments.get("invocation_count", 1)
                if (
                    isinstance(invocation_count, bool)
                    or not isinstance(invocation_count, int)
                    or invocation_count < 1
                ):
                    raise ConnectorError(
                        "Impress replacement invocation count must be positive"
                    )
                _page, _shape, text, start, end = matches[0]
                result = self._text_range(text, start, end)
                set_string = getattr(result, "setString", None)
                if not callable(set_string):
                    raise ConnectorError(
                        "Impress search result has no public text-range mutation"
                    )
                set_string(replacement)
                replaced = 1
            elif operation == "replace_all":
                by_text: dict[int, tuple[Any, list[tuple[int, int]]]] = {}
                for _page, _shape, text, start, end in matches:
                    key = id(text)
                    if key not in by_text:
                        by_text[key] = (text, [])
                    by_text[key][1].append((start, end))
                replaced = 0
                for text, spans in by_text.values():
                    for start, end in reversed(spans):
                        cursor = self._text_range(text, start, end)
                        cursor.setString(replacement)
                        replaced += 1
            else:
                raise ConnectorError(
                    f"unsupported Impress replacement operation: {operation}"
                )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "operation": operation,
                    "replaced": replaced,
                },
            )
        if capability == "presentation.styles.create":
            source_name = arguments.get("source_object_name")
            style_name = arguments.get("style_name")
            if not isinstance(source_name, str) or not source_name:
                raise ConnectorError("Impress style creation requires source_object_name")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("Impress style creation requires style_name")
            source = self._shape_by_public_name(source_name)
            family = self._graphic_style_family()
            if family.hasByName(style_name):
                raise ConnectorError(f"Impress style already exists: {style_name}")
            create_instance = getattr(family, "createInstance", None)
            insert_by_name = getattr(family, "insertByName", None)
            if not callable(create_instance) or not callable(insert_by_name):
                raise ConnectorError(
                    "Impress graphic family lacks public style factory/container"
                )
            style = create_instance()
            source_info = source.getPropertySetInfo()
            style_info = style.getPropertySetInfo()
            copied = 0
            excluded = {"Name", "Style", "DisplayName", "ParentStyle"}
            for descriptor in style_info.getProperties():
                name = str(descriptor.Name)
                if name in excluded or not source_info.hasPropertyByName(name):
                    continue
                try:
                    style.setPropertyValue(name, source.getPropertyValue(name))
                except Exception:
                    continue
                copied += 1
            if copied < 1:
                raise ConnectorError(
                    "Impress source object has no compatible public style properties"
                )
            source_style = getattr(source, "Style", None)
            get_parent = getattr(source_style, "getName", None)
            set_parent = getattr(style, "setParentStyle", None)
            if callable(get_parent) and callable(set_parent):
                parent_name = get_parent()
                if isinstance(parent_name, str) and parent_name:
                    set_parent(parent_name)
            insert_by_name(style_name, style)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "style_name": style_name,
                    "copied_properties": copied,
                },
            )
        if capability == "presentation.image.insert":
            asset = arguments.get("asset")
            if not isinstance(asset, str) or asset not in self._asset_paths:
                raise ConnectorError("Impress image asset is not source-bound")
            path = self._asset_paths[asset]
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(),
                ".uno:InsertGraphic",
                "",
                0,
                self._dispatch_properties(
                    FileName=self._load_uno().systemPathToFileUrl(str(path)),
                    AsLink=False,
                ),
            )
            self._process_events_to_idle()
            shape = self._unique_shape_supporting(
                "com.sun.star.drawing.GraphicObjectShape"
            )
            size = shape.Size
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "width": int(size.Width),
                    "height": int(size.Height),
                },
            )
        if capability == "presentation.image.resize":
            shape = self._unique_shape_supporting(
                "com.sun.star.drawing.GraphicObjectShape"
            )
            controller = document.getCurrentController()
            if not controller.select(shape):
                raise ConnectorError("Impress controller rejected image selection")
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(), ".uno:OriginalSize", "", 0, ()
            )
            self._process_events_to_idle()
            size = shape.Size
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "width": int(size.Width),
                    "height": int(size.Height),
                },
            )
        if capability == "presentation.object.select":
            object_type = arguments.get("object_type")
            service = {
                "DimensionShape": "com.sun.star.drawing.MeasureShape",
            }.get(object_type)
            if service is None:
                raise ConnectorError(
                    f"unsupported public Impress object type: {object_type}"
                )
            shape = self._unique_shape_supporting(service)
            if not document.getCurrentController().select(shape):
                raise ConnectorError("Impress controller rejected object selection")
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "service": service}
            )
        if capability == "presentation.master_page.configure_background":
            index = arguments.get("master_page_index")
            enabled = arguments.get("enabled")
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ConnectorError("Impress master page index must be non-negative")
            if not isinstance(enabled, bool):
                raise ConnectorError("Impress full-size background requires boolean enabled")
            masters = document.MasterPages
            if index >= masters.getCount():
                raise ConnectorError("Impress master page index does not exist")
            master = masters.getByIndex(index)
            master.BackgroundFullSize = enabled
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "master_page_index": index, "enabled": enabled},
            )
        if capability == "presentation.clipboard.paste_special":
            cells = arguments.get("cells")
            range_name = arguments.get("range")
            selected_format = arguments.get("selected_format")
            if not isinstance(cells, list) or not cells:
                raise ConnectorError("Calc clipboard source requires non-empty cells")
            if not isinstance(range_name, str) or not range_name:
                raise ConnectorError("Calc clipboard source requires range")
            if (
                isinstance(selected_format, bool)
                or not isinstance(selected_format, int)
                or selected_format < 0
            ):
                raise ConnectorError("Impress paste format must be non-negative")
            calc = self.desktop.loadComponentFromURL(
                "private:factory/scalc",
                "_blank",
                0,
                self._dispatch_properties(Hidden=True),
            )
            if calc is None or not calc.supportsService(
                "com.sun.star.sheet.SpreadsheetDocument"
            ):
                raise ConnectorError("LibreOffice did not create Calc clipboard source")
            try:
                sheet = calc.Sheets.getByIndex(0)
                for item in cells:
                    if not isinstance(item, Mapping):
                        raise ConnectorError("Calc clipboard cell binding is invalid")
                    address = item.get("cell")
                    value = item.get("value")
                    if not isinstance(address, str) or not isinstance(value, str):
                        raise ConnectorError("Calc clipboard cell requires string address/value")
                    sheet.getCellRangeByName(address).String = value
                source_range = sheet.getCellRangeByName(range_name)
                if not calc.getCurrentController().select(source_range):
                    raise ConnectorError("Calc controller rejected clipboard range")
                dispatcher = self._service("com.sun.star.frame.DispatchHelper")
                dispatcher.executeDispatch(
                    calc.getCurrentController().getFrame(), ".uno:Copy", "", 0, ()
                )
                self._process_events_to_idle()
            finally:
                close = getattr(calc, "close", None)
                if callable(close):
                    close(True)
                else:
                    calc.dispose()
            self.desktop.setActiveFrame(document.getCurrentController().getFrame())
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(),
                ".uno:ClipboardFormatItems",
                "",
                0,
                self._dispatch_properties(SelectedFormat=selected_format),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "selected_format": selected_format},
            )
        if capability == "presentation.embedded_object.activate":
            name = arguments.get("name")
            if not isinstance(name, str) or not name:
                raise ConnectorError("Embedded-object activation requires name")
            shape = self._shape_by_public_name(name)
            controller = document.getCurrentController()
            if not controller.select(shape):
                raise ConnectorError("Impress controller rejected embedded object")
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:ObjectMenue",
                "",
                0,
                self._dispatch_properties(VerbID=0),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "name": name}
            )
        if capability == "presentation.document.protection":
            output_name = arguments.get("output_file_name")
            reopened_name = arguments.get("reopened_file_name")
            password = arguments.get("readonly_password")
            confirmation = arguments.get("readonly_password_confirmation")
            if (
                not isinstance(output_name, str)
                or not output_name.lower().endswith(".odp")
                or reopened_name != output_name
            ):
                raise ConnectorError("Impress protected output must be one bound ODP")
            if (
                not isinstance(password, str)
                or not password
                or confirmation != password
            ):
                raise ConnectorError("Impress modify password confirmation mismatch")
            tempdir = tempfile.TemporaryDirectory(
                prefix="impress-protected-output-"
            )
            self._tempdirs.append(tempdir)
            target = Path(tempdir.name) / Path(output_name).name
            target_url = self._load_uno().systemPathToFileUrl(str(target))
            document.storeAsURL(
                target_url,
                self._dispatch_properties(
                    FilterName="impress8",
                    Overwrite=True,
                    PasswordToModify=password,
                    RecommendReadOnly=True,
                ),
            )
            self._close_document(document)
            self.document = self.desktop.loadComponentFromURL(
                target_url, "_blank", 0, ()
            )
            if self.document is None or not self.document.isReadonly():
                raise ConnectorError(
                    "Impress protected ODP did not reopen read-only"
                )
            self.owns_document = True
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "is_readonly": True},
            )
        if capability == "presentation.custom_show.create":
            name = arguments.get("name")
            indices = arguments.get("source_slide_indices")
            if not isinstance(name, str) or not name:
                raise ConnectorError("Custom show requires a non-empty name")
            if (
                not isinstance(indices, list)
                or not indices
                or any(isinstance(item, bool) or not isinstance(item, int) for item in indices)
            ):
                raise ConnectorError("Custom show requires integer slide indices")
            shows = document.getCustomPresentations()
            if shows.hasByName(name):
                raise ConnectorError(f"Custom show already exists: {name}")
            show = shows.createInstance()
            pages = document.DrawPages
            for index in indices:
                if index < 0 or index >= pages.getCount():
                    raise ConnectorError("Custom show slide index does not exist")
                show.insertByIndex(show.getCount(), pages.getByIndex(index))
            shows.insertByName(name, show)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "name": name, "slides": len(indices)},
            )
        if capability.startswith("presentation.slideshow."):
            operation = arguments.get("operation")
            presentation = document.getPresentation()
            if operation == "enable_start_from_slide":
                if not presentation.FirstPage:
                    pages = document.DrawPages
                    if pages.getCount() < 1:
                        raise ConnectorError("Slideshow has no public start page")
                    page = pages.getByIndex(0)
                    get_name = getattr(page, "getName", None)
                    name = (
                        get_name()
                        if callable(get_name)
                        else getattr(page, "Name", None)
                    )
                    if not isinstance(name, str) or not name:
                        raise ConnectorError("Slideshow start page has no public name")
                    presentation.FirstPage = name
                presentation.IsShowAll = False
            elif operation == "select_starting_slide_by_position":
                position = arguments.get("position")
                if isinstance(position, bool) or not isinstance(position, int):
                    raise ConnectorError("Slideshow start position must be integer")
                pages = document.DrawPages
                if position < 0 or position >= pages.getCount():
                    raise ConnectorError("Slideshow start position does not exist")
                page = pages.getByIndex(position)
                get_name = getattr(page, "getName", None)
                name = get_name() if callable(get_name) else getattr(page, "Name", None)
                if not isinstance(name, str) or not name:
                    raise ConnectorError("Slideshow start page has no public name")
                presentation.FirstPage = name
            else:
                property_name = {
                    "toggle_manual_slide_advance": "IsAutomatic",
                    "toggle_change_slides_by_click": "IsTransitionOnClick",
                    "toggle_pointer_visibility": "IsMouseVisible",
                    "toggle_pointer_as_pen": "UsePen",
                    "toggle_animations_allowed": "AllowAnimations",
                }.get(operation)
                if property_name is None:
                    raise ConnectorError(
                        f"unsupported slideshow operation: {operation}"
                    )
                setattr(
                    presentation,
                    property_name,
                    not bool(getattr(presentation, property_name)),
                )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "operation": operation}
            )
        raise ConnectorError(f"Unsupported Impress capability: {capability}")

    def observe(
        self, channel: str, arguments: Mapping[str, Any] | None = None
    ) -> ConnectorRecord:
        arguments = dict(arguments or {})
        document = self._require_document()
        if channel == "impress.presentation":
            page = document.getCurrentController().getCurrentPage()
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "current_slide": str(int(page.Number)),
                    "current_slide_number": int(page.Number),
                    "slide_count": document.DrawPages.getCount(),
                    "shape_count": page.getCount(),
                },
            )
        if channel == "impress.slide.name":
            page = document.getCurrentController().getCurrentPage()
            get_name = getattr(page, "getName", None)
            name = get_name() if callable(get_name) else getattr(page, "Name", None)
            if not isinstance(name, str):
                raise ConnectorError("Impress current slide has no public name")
            return ConnectorRecord(
                "observe", True, {"channel": channel, "name": name}
            )
        if channel == "impress.shape.text":
            page = self._impress_page(arguments)
            index = int(arguments.get("shape_index", arguments.get("shape", 0)))
            if index < 0 or index >= page.getCount():
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "shape_index": index,
                        "exists": False,
                        "text": None,
                    },
                )
            shape = page.getByIndex(index)
            value = getattr(shape, "String", None)
            if not isinstance(value, str):
                value = getattr(getattr(shape, "Text", None), "String", None)
            if not isinstance(value, str):
                raise ConnectorError("Impress shape has no public text string")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "shape_index": index,
                    "exists": True,
                    "text": value,
                },
            )
        if channel == "impress.shape.numbering_levels":
            page = self._impress_page(arguments)
            index = int(arguments.get("shape_index", arguments.get("shape", 0)))
            if index < 0 or index >= page.getCount():
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "shape_index": index,
                        "exists": False,
                        "paragraph_numbering_levels": None,
                    },
                )
            shape = page.getByIndex(index)
            text = self._shape_text(shape)
            create_enumeration = getattr(text, "createEnumeration", None)
            if not callable(create_enumeration):
                raise ConnectorError(
                    "Impress shape has no paragraph enumeration"
                )
            enumeration = create_enumeration()
            levels = []
            while enumeration.hasMoreElements():
                levels.append(getattr(enumeration.nextElement(), "NumberingLevel", None))
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "shape_index": index,
                    "exists": True,
                    "paragraph_numbering_levels": levels,
                },
            )
        if channel == "impress.style.user_defined":
            names = self._user_defined_style_names()
            index = int(arguments.get("style_index", 0))
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "style_index": index,
                    "exists": 0 <= index < len(names),
                    "name": names[index] if 0 <= index < len(names) else None,
                },
            )
        if channel == "impress.shape.size":
            page = self._impress_page(arguments)
            index = int(arguments.get("shape_index", arguments.get("shape", 0)))
            if index < 0 or index >= page.getCount():
                return ConnectorRecord(
                    "observe", True, {"channel": channel, "exists": False, "width": None, "height": None}
                )
            size = page.getByIndex(index).Size
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "exists": True, "width": int(size.Width), "height": int(size.Height)},
            )
        if channel == "impress.selection":
            selection = getattr(document, "CurrentSelection", None)
            get_name = getattr(selection, "getImplementationName", None)
            name = get_name() if callable(get_name) else None
            return ConnectorRecord(
                "observe", True, {"channel": channel, "implementation_name": name}
            )
        if channel == "impress.page.properties":
            page = self._impress_page(arguments)
            background = getattr(page, "Background", None)
            fill_style = getattr(background, "FillStyle", None)
            fill_name = str(getattr(fill_style, "value", fill_style)).rsplit(".", 1)[-1].upper()
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "background.fill_style": fill_name,
                    "border_left": int(page.BorderLeft),
                    "border_right": int(page.BorderRight),
                    "border_top": int(page.BorderTop),
                    "border_bottom": int(page.BorderBottom),
                },
            )
        if channel == "impress.master.background_full_size":
            index = int(arguments.get("master_page_index", 0))
            masters = document.MasterPages
            if index < 0 or index >= masters.getCount():
                return ConnectorRecord(
                    "observe", True, {"channel": channel, "exists": False, "background_full_size": None}
                )
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "exists": True, "background_full_size": bool(masters.getByIndex(index).BackgroundFullSize)},
            )
        if channel == "impress.active_spreadsheet.cell":
            component = self.desktop.getCurrentComponent()
            sheet_index = int(arguments.get("sheet", 0))
            column = int(arguments.get("column", 0))
            row = int(arguments.get("row", 0))
            get_sheets = getattr(component, "getSheets", None)
            if not callable(get_sheets):
                return ConnectorRecord(
                    "observe", True, {"channel": channel, "exists": False, "string": None}
                )
            cell = (
                get_sheets()
                .getByIndex(sheet_index)
                .getCellByPosition(column, row)
            )
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "exists": True, "string": str(cell.getString())},
            )
        if channel == "impress.document.readonly":
            read_only = getattr(document, "isReadonly", None)
            if not callable(read_only):
                raise ConnectorError("Impress document has no isReadonly()")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "is_readonly": bool(read_only())},
            )
        if channel == "impress.custom.show":
            shows = document.getCustomPresentations()
            names = list(shows.getElementNames())
            field = arguments.get("field")
            list_name = arguments.get("list")
            if field == "custom_name":
                return ConnectorRecord(
                    "observe", True, {"channel": channel, "text": names[0] if names else None}
                )
            if list_name == "custom_show_slides":
                count = shows.getByName(names[0]).getCount() if names else 0
            elif list_name == "custom_shows":
                count = len(names)
            else:
                raise ConnectorError("Custom show observer requires field/list identity")
            return ConnectorRecord(
                "observe", True, {"channel": channel, "children_count": str(count)}
            )
        if channel == "impress.slideshow.setting":
            presentation = document.getPresentation()
            setting = arguments.get("setting")
            if setting == "start_from_slide":
                return ConnectorRecord(
                    "observe", True, {"channel": channel, "checked": str(not bool(presentation.IsShowAll)).lower()}
                )
            if setting == "starting_slide":
                first = str(presentation.FirstPage)
                selected = first
                pages = document.DrawPages
                for index in range(pages.getCount()):
                    page = pages.getByIndex(index)
                    get_name = getattr(page, "getName", None)
                    name = get_name() if callable(get_name) else getattr(page, "Name", "")
                    if str(name) == first:
                        selected = f"Slide {index + 1}"
                        break
                return ConnectorRecord(
                    "observe", True, {"channel": channel, "selected_entry_text": selected}
                )
            property_name = {
                "manual_slide_advance": "IsAutomatic",
                "pointer_visible": "IsMouseVisible",
                "pointer_as_pen": "UsePen",
                "animations_allowed": "AllowAnimations",
                "change_slides_by_click": "IsTransitionOnClick",
            }.get(setting)
            if property_name is None:
                raise ConnectorError(f"unsupported slideshow setting: {setting}")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "selected": str(bool(getattr(presentation, property_name))).lower()},
            )
        if channel == "impress.shape.bound_rect":
            page = self._impress_page(arguments)
            index = int(arguments.get("shape_index", arguments.get("shape", 0)))
            if index < 0 or index >= page.getCount():
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "shape_index": index,
                        "exists": False,
                        "bound_rect.height": None,
                        "bound_rect.width": None,
                    },
                )
            rect = page.getByIndex(index).BoundRect
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "shape_index": index,
                    "exists": True,
                    "bound_rect.height": int(rect.Height),
                    "bound_rect.width": int(rect.Width),
                },
            )
        if channel == "impress.master.element":
            element = arguments.get("element")
            property_name = {
                "footer": "FooterVisible",
                "date_time": "DateTimeVisible",
                "page_number": "SlideNumberVisible",
            }.get(element)
            if property_name is None:
                raise ConnectorError(f"unsupported master element: {element}")
            if element == "page_number":
                raise ConnectorError(
                    "Impress page-number master checkbox has no equivalent "
                    "public persisted observer in this runtime"
                )
            page = document.DrawPages.getByIndex(0)
            draw_page_property = {
                "FooterVisible": "IsFooterVisible",
                "DateTimeVisible": "IsDateTimeVisible",
                "SlideNumberVisible": "IsPageNumberVisible",
            }[property_name]
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "element": element,
                    "selected": str(bool(getattr(page, draw_page_property))).lower(),
                },
            )
        if channel == "impress.master.assignment":
            master = document.DrawPages.getByIndex(0).getMasterPage()
            get_name = getattr(master, "getName", None)
            name = get_name() if callable(get_name) else getattr(master, "Name", None)
            if not isinstance(name, str):
                raise ConnectorError("assigned Impress master page has no name")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "selected_master_name": name},
            )
        if channel == "impress.document.links":
            links = self._external_graphic_links(document)
            if not links:
                from generation_pipeline.intent_observation import _odp_external_image_links

                with tempfile.TemporaryDirectory(
                    prefix="impress-connector-links-"
                ) as temp:
                    snapshot = Path(temp) / "links.odp"
                    self.export_artifact(snapshot)
                    links = _odp_external_image_links(snapshot)
            index = int(arguments.get("link_index", 0))
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "link_count": len(links),
                    "target_path": (
                        links[index] if 0 <= index < len(links) else None
                    ),
                },
            )
        if channel == f"{IMPRESS_APP}.checkpoint_bundle":
            routes = arguments.get("routes")
            if not isinstance(routes, list):
                raise ConnectorError("Impress checkpoint bundle requires routes")
            states: dict[str, dict[str, Any]] = {}
            for route in routes:
                if not isinstance(route, Mapping):
                    raise ConnectorError("Impress checkpoint route is invalid")
                observed = self.observe(
                    str(route["observer"]), route.get("arguments", {})
                ).details
                connector_projection = str(route["connector_projection"])
                if connector_projection not in observed:
                    raise ConnectorError(
                        "Impress checkpoint observer omitted projection: "
                        + connector_projection
                    )
                states[str(route["checkpoint_id"])] = {
                    str(route["source_projection"]): observed[
                        connector_projection
                    ]
                }
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "checkpoint_states": states},
            )
        raise ConnectorError(f"Unsupported Impress observation channel: {channel}")

    def export_artifact(self, path: Path) -> ConnectorRecord:
        document = self._require_document()
        path = path.resolve()
        if path.suffix.lower() != ".odp":
            raise ConnectorError("Impress artifact path must end with .odp")
        path.parent.mkdir(parents=True, exist_ok=True)
        document.storeToURL(
            self._load_uno().systemPathToFileUrl(str(path)),
            self._dispatch_properties(FilterName="impress8", Overwrite=True),
        )
        return ConnectorRecord(
            "export_artifact", True, {"path": str(path), "format": "odp"}
        )


@dataclass(frozen=True)
class LibreOfficeAppRegistration:
    app_id: str
    document_kind: str
    artifact_suffix: str
    capability_namespace: str
    observer_namespace: str
    connector_factory: Callable[..., AppConnector]
    connector_type: type[AppConnector]

    @property
    def capability_catalog(self) -> Mapping[str, Mapping[str, Any]]:
        return self.connector_type.capability_catalog

    @property
    def identity_observer_catalog(self) -> Mapping[tuple[str, str], str]:
        return self.connector_type.identity_observer_catalog


_REGISTRY = MappingProxyType(
    {
        WRITER_APP: LibreOfficeAppRegistration(
            app_id=WRITER_APP,
            document_kind="writer",
            artifact_suffix=".odt",
            capability_namespace="writer.",
            observer_namespace="writer.",
            connector_factory=LibreOfficeUNOConnector,
            connector_type=LibreOfficeUNOConnector,
        ),
        CALC_APP: LibreOfficeAppRegistration(
            app_id=CALC_APP,
            document_kind="calc",
            artifact_suffix=".ods",
            capability_namespace="spreadsheet.",
            observer_namespace="spreadsheet.",
            connector_factory=LibreOfficeCalcUNOConnector,
            connector_type=LibreOfficeCalcUNOConnector,
        ),
        IMPRESS_APP: LibreOfficeAppRegistration(
            app_id=IMPRESS_APP,
            document_kind="impress",
            artifact_suffix=".odp",
            capability_namespace="presentation.",
            observer_namespace="presentation.",
            connector_factory=LibreOfficeImpressUNOConnector,
            connector_type=LibreOfficeImpressUNOConnector,
        ),
    }
)


def registered_apps() -> tuple[str, ...]:
    return tuple(_REGISTRY)


def app_registration(app_id: str) -> LibreOfficeAppRegistration:
    try:
        return _REGISTRY[app_id]
    except KeyError as error:
        raise ConnectorError(f"Unsupported LibreOffice app identity: {app_id}") from error


def create_connector(app_id: str, **connector_options: Any) -> AppConnector:
    connector = app_registration(app_id).connector_factory(**connector_options)
    if getattr(connector, "app_id", None) != app_id:
        raise ConnectorError(f"Connector factory changed app identity: {app_id}")
    return connector


def capability_catalog_for_app(
    app_id: str,
) -> Mapping[str, Mapping[str, Any]]:
    return app_registration(app_id).capability_catalog


def identity_observer_catalog_for_app(
    app_id: str,
) -> Mapping[tuple[str, str], str]:
    return app_registration(app_id).identity_observer_catalog


def observer_channels_for_app(app_id: str) -> frozenset[str]:
    channels: set[str] = set()
    for record in capability_catalog_for_app(app_id).values():
        observer = record.get("observer")
        if isinstance(observer, str) and observer:
            channels.add(observer)
        routes = record.get("checkpoint_observer_routes", {})
        if isinstance(routes, Mapping):
            for route in routes.values():
                if isinstance(route, Mapping):
                    channel = route.get("observer")
                    if isinstance(channel, str) and channel:
                        channels.add(channel)
    return frozenset(channels)


__all__ = [
    "CALC_APP",
    "IMPRESS_APP",
    "WRITER_APP",
    "LibreOfficeAppRegistration",
    "LibreOfficeCalcUNOConnector",
    "LibreOfficeImpressUNOConnector",
    "app_registration",
    "capability_catalog_for_app",
    "create_connector",
    "identity_observer_catalog_for_app",
    "observer_channels_for_app",
    "registered_apps",
]
