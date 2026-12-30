from __future__ import annotations

from copy import deepcopy
import re
from typing import Any


class GuiObserverContractError(ValueError):
    pass


_TEXT_RANGE = re.compile(r"^character_range\[(\d+):(\d+)\]$")

TRANSIENT_UI_OBSERVERS = frozenset(
    {
        "auto_redaction_target_editor",
        "auto_redaction_targets",
        "chapter_numbering_dialog",
        "inspect_chart_data",
        "inspect_content_control_properties_dialog",
        "inspect_field_dialog",
        "inspect_input_field_dialog",
        "inspect_page_numbering_settings",
        "inspect_tracked_changes_dialog",
        "inspect_word_count_dialog",
        "parse_auto_redaction_targets",
    }
)

TRANSIENT_UI_CHANNELS = frozenset(
    {
        ("document_properties", "is_modified"),
        ("document_selection", "implementation_name"),
        ("document_selection", "text"),
        ("inspect_document", "is_modified"),
        ("writer_document_state", "current_page"),
    }
)


def observer_requires_transient_ui(observer: str) -> bool:
    return observer in TRANSIENT_UI_OBSERVERS


def observer_channel_requires_transient_ui(
    observer: str, projection: str
) -> bool:
    return observer_requires_transient_ui(observer) or (
        observer,
        projection,
    ) in TRANSIENT_UI_CHANNELS

_SUPPORTED_PROJECTIONS: dict[str, frozenset[str]] = {
    "auto_redaction_target_editor": frozenset({"selected_entry_position"}),
    "auto_redaction_targets": frozenset({"count", "name", "content"}),
    "chapter_numbering_dialog": frozenset({"selected_entry_text"}),
    "compare_shape_text_frame_geometry": frozenset(
        {"text_frame_horizontal_position_minus_shape_left_margin"}
    ),
    "document_endnotes": frozenset({"count"}),
    "document_footnotes": frozenset({"count", "has_elements", "text", "string"}),
    "document_index_end_paragraph_text": frozenset({"contains_text"}),
    "document_layout": frozenset({"page_count"}),
    "document_model": frozenset({"count"}),
    "document_paragraphs": frozenset({"page_style", "text"}),
    "document_properties": frozenset({"page_count"}),
    "document_selection": frozenset({"implementation_name", "text"}),
    "document_style_properties": frozenset({"hex_value", "value"}),
    "document_statistics": frozenset(
        {
            "selection.word_count",
            "document.word_count",
            "selection.character_count_including_spaces",
            "document.character_count_including_spaces",
            "selection.character_count_excluding_spaces",
            "document.character_count_excluding_spaces",
            "selection.cjk_character_count",
            "document.cjk_character_count",
        }
    ),
    "document_text": frozenset({"substring"}),
    "get_command_status": frozenset({"status"}),
    "get_state_as_dict": frozenset({"Selected", "Text"}),
    "get_document_text": frozenset({"full_text", "text"}),
    "inspect_chart_data": frozenset({"text"}),
    "inspect_chart_model": frozenset({"data_sequence_count"}),
    "inspect_content_control": frozenset(
        {"alias", "list_items.count", "name", "tab_index", "tag", "value"}
    ),
    "inspect_content_control_properties_dialog": frozenset({"text"}),
    "inspect_current_selection": frozenset(
        {
            "character.font_size_display",
            "character.font_style",
            "paragraph.bottom_margin",
            "paragraph.first_line_indent",
            "paragraph.left_margin",
            "paragraph.right_margin",
            "paragraph.top_margin",
            "paragraph.bottom_margin_display",
            "paragraph.automatic_first_line_indent",
            "paragraph.contextual_spacing",
            "paragraph.first_line_indent_display",
            "paragraph.left_margin_display",
            "paragraph.line_spacing_display",
            "paragraph.register_alignment",
            "paragraph.right_margin_display",
            "paragraph.top_margin_display",
            "text",
        }
    ),
    "inspect_current_paragraph_style": frozenset({"style_name"}),
    "inspect_document": frozenset({"is_modified", "is_read_only", "page_count"}),
    "inspect_document_embedded_objects": frozenset({"count"}),
    "inspect_document_indexes": frozenset({"count"}),
    "inspect_document_layout": frozenset({"page_count"}),
    "inspect_document_model": frozenset({"value"}),
    "inspect_document_objects": frozenset({"count"}),
    "inspect_document_outline": frozenset({"child_count", "label"}),
    "inspect_document_qr_code": frozenset(
        {"border", "error_correction", "payload"}
    ),
    "inspect_document_redlines": frozenset({"count"}),
    "inspect_document_shape": frozenset({"size.height", "size.width"}),
    "inspect_document_style_properties": frozenset({"IsLandscape"}),
    "inspect_dialog_control": frozenset({"children_count", "text"}),
    "inspect_draw_page": frozenset(
        {"anchor_type", "graphic_objects.count", "object_count", "text", "text_frames.count", "text_frames[0].text.string"}
    ),
    "inspect_draw_page_shape": frozenset({"line_width", "size.height", "size.width"}),
    "inspect_drawing_shape": frozenset({"left_margin"}),
    "inspect_field_dialog": frozenset(
        {
            "field_name",
            "field_value",
            "selected_field_type",
            "selected_number_format",
            "selected_reference",
            "selected_text",
        }
    ),
    "inspect_input_field_dialog": frozenset({"input_text", "name_text"}),
    "observe_dropdown_items": frozenset({"count", "text"}),
    "inspect_form_field_properties_dialog": frozenset(
        {"item_count", "item_text"}
    ),
    "inspect_choice_list": frozenset({"item_count"}),
    "inspect_choice_list_item": frozenset({"text"}),
    "inspect_character_format": frozenset(
        {
            "font_size_display",
            "language_display",
            "effects.case_mapping",
            "effects.relief",
            "effects.hidden",
            "effects.overline",
            "effects.strikeout",
            "effects.underline",
            "effects.emphasis_mark",
            "effects.emphasis_position",
            "position.superscript",
            "position.rotation_90_degrees",
            "position.scale_width_display",
            "position.kerning_display",
            "position.pair_kerning",
            "position.fit_to_line",
            "position.no_hyphenation",
        }
    ),
    "inspect_page_numbering_settings": frozenset({"selected_format"}),
    "inspect_page_style": frozenset({"text", "text_object", "value"}),
    "inspect_page_style_field_content": frozenset({"first_element.text"}),
    "inspect_paragraph_style_properties": frozenset(
        {
            "parent_style",
            "outline_level",
            "list_style",
            "restart_line_numbering_at_paragraph",
            "line_numbering_restart_start",
        }
    ),
    "inspect_paragraph_asian_typography_setting": frozenset({"selected"}),
    "inspect_paragraph_format": frozenset({"value"}),
    "inspect_paragraph_settings": frozenset(
        {"selected", "selected_value", "text"}
    ),
    "inspect_paragraph_tab_settings": frozenset(
        {"display_text", "selected", "value"}
    ),
    "inspect_list_customization": frozenset(
        {
            "number_format",
            "start_at",
            "character_style",
            "prefix",
            "suffix",
            "all_levels_same",
        }
    ),
    "inspect_list_position": frozenset(
        {"aligned_at", "numbering_alignment", "at", "indent_at"}
    ),
    "inspect_shape_text_frame": frozenset({"horizontal_orientation_position"}),
    "inspect_shape_text_geometry": frozenset({"text_frame_top_is_above_shape_bottom"}),
    "inspect_table_properties": frozenset(
        {
            "background.color.blue",
            "background.color.green",
            "background.color.red",
            "alignment.free.checked",
            "borders.merge_adjacent_line_styles.selected",
            "name",
            "page_break_enabled",
            "page_style_enabled",
            "spacing.above",
            "spacing.below",
            "spacing.left",
            "spacing.right",
            "text_flow.break.selected",
            "text_flow.break.column.checked",
            "text_flow.keep_with_next.selected",
            "text_flow.repeat_heading.selected",
            "text_flow.text_orientation",
            "text_flow.vertical_alignment",
            "width",
        }
    ),
    "inspect_text_field": frozenset(
        {"author_trimmed", "content", "count", "has_elements", "has_more_elements", "supports_service", "text", "value"}
    ),
    "inspect_text_fields": frozenset(
        {"author_trimmed", "content", "count", "each_matching_field.value", "has_elements", "has_more_elements", "supports_service", "text", "value"}
    ),
    "inspect_text_frame": frozenset({"border.line_width", "size.width_mm100"}),
    "inspect_text_frames": frozenset({"border.line_width", "size.width_mm100"}),
    "inspect_text_section": frozenset(
        {"endnotes_collect_at_text_end", "footnotes_collect_at_text_end", "is_visible"}
    ),
    "inspect_text_sections": frozenset({"count"}),
    "inspect_tracked_changes_dialog": frozenset(
        {"children", "top_level_change_count", "visible_count"}
    ),
    "inspect_word_count_dialog": frozenset({"selected_words"}),
    "inspect_writer_document": frozenset({"page_count"}),
    "inspect_writer_selection": frozenset({"selected_text"}),
    "observe_tracked_changes": frozenset({"change_count", "count"}),
    "page_style_header": frozenset({"text"}),
    "parse_auto_redaction_targets": frozenset({"count", "name", "content"}),
    "parse_comments": frozenset(
        {"author", "identifiers", "read_only", "resolved", "text"}
    ),
    "parse_watermark_settings": frozenset(
        {"text", "angle_display", "transparency_display"}
    ),
    "parse_document": frozenset({"first_text_element"}),
    "parse_footnotes": frozenset({"count", "has_elements", "text", "string"}),
    "parse_paragraphs": frozenset({"count", "page_style_name", "paragraphs", "text"}),
    "parse_tables": frozenset(
        {"background_color_hex", "cells", "columns.count", "count", "name", "rows.count", "table"}
    ),
    "parse_text_fields": frozenset(
        {"any_field_supports_service", "count", "each_matching_field.value", "has_elements", "has_more_elements", "supports_service", "text", "value"}
    ),
    "parse_writer_notes": frozenset({"count"}),
    "read_document_text": frozenset({"full_text", "text"}),
    "read_paragraph_numbering_level": frozenset({"bullet_char"}),
    "resolve_script": frozenset({"script"}),
    "spreadsheet_document_model": frozenset(
        {"sheets[0].draw_page[0].anchor.implementation_name"}
    ),
    "spreadsheet_cell": frozenset({"string"}),
    "writer_controller": frozenset({"has_infobar"}),
    "writer_document_model": frozenset(
        {"anchor_type", "graphic_objects.count", "list_label", "object_count", "text", "text_frames.count", "text_frames[0].text.string"}
    ),
    "writer_document_state": frozenset({"current_page"}),
    "writer_page_style": frozenset(
        {
            "FooterIsOn",
            "HeaderIsOn",
            "footer.default.text",
            "footer.first.text",
            "footer.left.text",
            "footer.right.text",
            "header.default.text",
            "header.first.text",
            "header.left.text",
            "header.right.text",
        }
    ),
    "writer_tracked_changes": frozenset({"pending_count"}),
    "word_count_dialog": frozenset(
        {
            "selection.words",
            "document.words",
            "selection.characters_including_spaces",
            "document.characters_including_spaces",
            "selection.characters_excluding_spaces",
            "document.characters_excluding_spaces",
            "selection.cjk_characters",
            "document.cjk_characters",
        }
    ),
}

_DRAW_PAGE_OBJECT_PROJECTIONS = frozenset(
    {
        "BarCodeProperties.Border",
        "BarCodeProperties.ErrorCorrection",
        "BarCodeProperties.Payload",
        "BarCodeProperties.Type",
        "SignatureLineCanAddComment",
        "SignatureLineShowSignDate",
        "SignatureLineSigningInstructions",
        "SignatureLineSuggestedSignerEmail",
        "SignatureLineSuggestedSignerName",
        "SignatureLineSuggestedSignerTitle",
    }
)

_NOTE_COLLECTION_BY_ORACLE_KIND = {
    "endnote_property": "endnotes",
    "footnote_property": "footnotes",
}


def _argument_index(arguments: list[dict[str, Any]]) -> dict[str, int]:
    return {
        str(item.get("name")): index
        for index, item in enumerate(arguments)
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }


def _set_argument(
    arguments: list[dict[str, Any]], name: str, value_type: str, value: Any
) -> None:
    encoded = (
        "true"
        if value_type == "boolean" and value is True
        else "false"
        if value_type == "boolean" and value is False
        else str(value)
    )
    item = {"name": name, "value_type": value_type, "value": encoded}
    positions = _argument_index(arguments)
    if name in positions:
        arguments[positions[name]] = item
    else:
        arguments.append(item)


def _rename_argument(arguments: list[dict[str, Any]], old: str, new: str) -> None:
    for item in arguments:
        if item.get("name") == old:
            item["name"] = new


def _integer_argument(arguments: list[dict[str, Any]], name: str) -> int | None:
    for item in arguments:
        if item.get("name") == name and item.get("value_type") == "integer":
            try:
                return int(item.get("value"))
            except (TypeError, ValueError):
                return None
    return None


def normalize_gui_observer_channel(channel: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(channel)
    observer = str(result.get("observer", ""))
    projection = str(result.get("projection", ""))
    arguments = result.setdefault("arguments", [])
    if not isinstance(arguments, list):
        raise GuiObserverContractError("observer arguments must be a list")

    table_aliases = {
        "row_count": "rows.count",
        "column_count": "columns.count",
    }
    if observer == "parse_tables" and projection in table_aliases:
        result["projection"] = table_aliases[projection]
        _rename_argument(arguments, "table", "table_index")
        return result

    if observer == "parse_tables" and projection in {
        "count",
        "table",
        "cells",
        "name",
        "background_color_hex",
        "rows.count",
        "columns.count",
    }:
        _rename_argument(arguments, "table", "table_index")
        return result

    if observer in {"writer_document", "parse_writer_document"} and projection in {
        "text",
        "text_range",
    }:
        result["observer"] = (
            "get_document_text" if projection == "text" else "document_text"
        )
        result["projection"] = "text" if projection == "text" else "substring"
        if projection == "text_range":
            _rename_argument(arguments, "start", "start_offset")
            _rename_argument(arguments, "end", "end_offset")
        return result

    if observer == "writer_document_model" and projection == "full_text":
        result["observer"] = "get_document_text"
        result["projection"] = "text"
        return result

    if observer == "extract_document_text" and projection == "full_text":
        result["observer"] = "get_document_text"
        result["projection"] = "text"
        return result

    if observer == "document_text" and projection == "full_text":
        result["observer"] = "get_document_text"
        return result

    if observer == "document_text" and projection == "substring":
        _rename_argument(arguments, "start", "start_offset")
        _rename_argument(arguments, "end", "end_offset")
        return result

    if observer == "inspect_document" and projection == "text":
        start = _integer_argument(arguments, "start")
        end = _integer_argument(arguments, "end")
        result["observer"] = "document_text" if start is not None else "get_document_text"
        result["projection"] = "substring" if start is not None else "text"
        if start is not None:
            _rename_argument(arguments, "start", "start_offset")
            _rename_argument(arguments, "end", "end_offset")
        return result

    if observer == "page_style_settings" and projection == "grid_display_enabled":
        result["observer"] = "inspect_page_style"
        result["projection"] = "value"
        _set_argument(arguments, "property", "string", "GridDisplay")
        return result

    if observer == "inspect_ui_control" and projection == "Text":
        control = next(
            (
                str(item.get("value", ""))
                for item in arguments
                if isinstance(item, dict) and item.get("name") == "control"
            ),
            "",
        )
        if control == "cbWestSize":
            result["observer"] = "inspect_current_selection"
            result["projection"] = "character.font_size_display"
            arguments[:] = []
            return result

    if observer == "inspect_paragraph_format_dialog" and projection == "text":
        property_name = next(
            (
                str(item.get("value", ""))
                for item in arguments
                if isinstance(item, dict) and item.get("name") == "property"
            ),
            "",
        )
        metric = {
            "before_text_indent": "left_margin",
            "after_text_indent": "right_margin",
            "first_line_indent": "first_line_indent",
            "spacing_above_paragraph": "top_margin",
            "spacing_below_paragraph": "bottom_margin",
        }.get(property_name)
        if metric is not None:
            result["observer"] = "inspect_current_selection"
            result["projection"] = f"paragraph.{metric}_display"
            arguments[:] = []
            return result

    if observer == "inspect_paragraph_format_dialog" and projection in {
        "selected",
        "selected_entry_text",
    }:
        property_name = next(
            (
                str(item.get("value", ""))
                for item in arguments
                if isinstance(item, dict) and item.get("name") == "property"
            ),
            "",
        )
        mapped = {
            "automatic_first_line_indent": "automatic_first_line_indent",
            "contextual_spacing": "contextual_spacing",
            "register_alignment": "register_alignment",
            "line_spacing": "line_spacing_display",
        }.get(property_name)
        if mapped is not None:
            result["observer"] = "inspect_current_selection"
            result["projection"] = f"paragraph.{mapped}"
            arguments[:] = []
            return result

    if observer == "parse_navigator_tree":
        path = next(
            (
                item.get("value")
                for item in arguments
                if isinstance(item, dict) and item.get("name") == "path"
            ),
            None,
        )
        if path == '["Comments"]' and projection in {"child_count", "label"}:
            result["observer"] = "inspect_text_fields"
            result["projection"] = "count" if projection == "child_count" else "content"
            arguments[:] = [
                item for item in arguments if item.get("name") != "path"
            ]
            _rename_argument(arguments, "child_index", "index")
            _set_argument(
                arguments,
                "service",
                "string",
                "com.sun.star.text.TextField.Annotation",
            )
            return result

    if observer == "parse_tracked_changes" and projection == "count":
        result["observer"] = "inspect_document_redlines"
        return result
        index_path = next(
            (
                item.get("value")
                for item in arguments
                if isinstance(item, dict) and item.get("name") == "index_path"
            ),
            None,
        )
        if projection in {"child_count", "label"} and (
            (isinstance(path, str) and path.startswith('["Headings"'))
            or isinstance(index_path, str)
        ):
            result["observer"] = "inspect_document_outline"
            return result

    if observer in {
        "inspect_document_text",
        "observe_document_text",
        "extract_document_text",
        "parse_document_text",
    } and projection in {
        "substring",
        "slice",
        "text_slice",
        "text_range",
        "prefix",
    }:
        result["observer"] = "document_text"
        result["projection"] = "substring"
        _rename_argument(arguments, "start", "start_offset")
        _rename_argument(arguments, "end", "end_offset")
        length = _integer_argument(arguments, "length")
        start = _integer_argument(arguments, "start_offset") or 0
        if length is not None and _integer_argument(arguments, "end_offset") is None:
            _set_argument(arguments, "end_offset", "integer", start + length)
        return result

    if observer == "writer_document_text" and projection in {"substring", "prefix"}:
        result["observer"] = "document_text"
        result["projection"] = "substring"
        _rename_argument(arguments, "start", "start_offset")
        _rename_argument(arguments, "end", "end_offset")
        if projection == "prefix" and _integer_argument(arguments, "start_offset") is None:
            _set_argument(arguments, "start_offset", "integer", 0)
        length = _integer_argument(arguments, "length")
        start = _integer_argument(arguments, "start_offset") or 0
        if length is not None and _integer_argument(arguments, "end_offset") is None:
            _set_argument(arguments, "end_offset", "integer", start + length)
        return result

    if observer == "inspect_document_text":
        match = _TEXT_RANGE.fullmatch(projection)
        if match:
            result["observer"] = "document_text"
            result["projection"] = "substring"
            _set_argument(arguments, "start_offset", "integer", int(match.group(1)))
            _set_argument(arguments, "end_offset", "integer", int(match.group(2)))
            return result

    if observer in {"parse_document_text", "extract_document_text"} and projection in {
        "text",
        "normalized_text",
    }:
        start = _integer_argument(arguments, "start_offset")
        end = _integer_argument(arguments, "end_offset")
        if start is not None or end is not None:
            result["observer"] = "document_text"
            result["projection"] = "substring"
        else:
            result["observer"] = "get_document_text"
            result["projection"] = "text"
        if projection == "normalized_text":
            _set_argument(arguments, "normalize_line_endings", "boolean", True)
        return result

    if observer == "inspect_writer_document" and projection == "count":
        collection = next(
            (
                str(item.get("value", "")).lower()
                for item in arguments
                if item.get("name") == "collection"
            ),
            "",
        )
        if collection in {"footnotes", "endnotes"}:
            result["observer"] = f"document_{collection}"
            return result
        if collection in {"textsections", "text_sections"}:
            result["observer"] = "inspect_text_sections"
            return result

    simple_aliases = {
        ("character_format_dialog", "font_style"): (
            "inspect_current_selection",
            "character.font_style",
        ),
        ("inspect_current_character_formatting", "font_style"): (
            "inspect_current_selection",
            "character.font_style",
        ),
        ("document_embedded_objects", "count"): (
            "inspect_document_embedded_objects",
            "count",
        ),
        ("inspect_embedded_objects", "count"): (
            "inspect_document_embedded_objects",
            "count",
        ),
        ("observe_document_page_style", "header_enabled"): (
            "writer_page_style",
            "HeaderIsOn",
        ),
        ("observe_document_header", "text"): (
            "writer_page_style",
            "header.default.text",
        ),
        ("document_controller", "page_count"): ("inspect_document", "page_count"),
        ("observe_document", "page_count"): ("inspect_document", "page_count"),
        ("document_properties", "is_modified"): ("inspect_document", "is_modified"),
        ("inspect_tracked_changes", "entry_count"): (
            "inspect_document_redlines",
            "count",
        ),
    }
    alias = simple_aliases.get((observer, projection))
    if alias is not None:
        result["observer"], result["projection"] = alias
        return result

    return result


def normalize_gui_observation_plan(plan: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(plan)
    for item in result.get("plans", []):
        if not isinstance(item, dict):
            continue
        item["observer_channels"] = [
            normalize_gui_observer_channel(channel)
            for channel in item.get("observer_channels", [])
        ]
    return result


def materialize_checkpoint_observer_channel(
    checkpoint_id: str, oracle: dict[str, Any]
) -> dict[str, Any]:
    channel = {
        "checkpoint_id": checkpoint_id,
        "observer": oracle.get("observer"),
        "projection": oracle.get("projection"),
        "arguments": deepcopy(oracle.get("arguments", [])),
    }
    if (
        channel["observer"] == "inspect_writer_document"
        and channel["projection"] == "text"
    ):
        arguments = channel["arguments"]
        if "collection" not in _argument_index(arguments):
            collection = _NOTE_COLLECTION_BY_ORACLE_KIND.get(
                str(oracle.get("kind", ""))
            )
            if collection is None:
                raise GuiObserverContractError(
                    "inspect_writer_document.text requires an explicit "
                    "footnotes or endnotes collection"
                )
            _set_argument(arguments, "collection", "string", collection)
    return channel


def bind_intent_observer_channel(
    channel: dict[str, Any], intent: dict[str, Any]
) -> dict[str, Any]:
    result = deepcopy(channel)
    if (
        result.get("observer") != "parse_comments"
        or result.get("projection") != "text"
        or any(
            item.get("name") == "comment_text"
            for item in result.get("arguments", [])
            if isinstance(item, dict)
        )
    ):
        return result
    bound = {
        item.get("name"): item
        for item in intent.get("bound_arguments", [])
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    selector = bound.get("comment_text", bound.get("text"))
    if selector is None:
        return result
    result["arguments"].append(
        {
            "name": "comment_text",
            "value_type": selector["value_type"],
            "value": selector["value"],
        }
    )
    return result


def observer_projection_pairs(plan: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    normalized = normalize_gui_observation_plan(plan)
    pairs: list[tuple[str, str]] = []
    for item in normalized.get("plans", []):
        for channel in item.get("observer_channels", []):
            pair = (str(channel.get("observer", "")), str(channel.get("projection", "")))
            if pair not in pairs:
                pairs.append(pair)
    return tuple(pairs)


def normalize_gui_observer_value(
    channel: dict[str, Any], value: Any
) -> Any:
    normalized = normalize_gui_observer_channel(channel)
    if normalized.get("projection") in {
        "page_style",
        "page_style_name",
    } and value == "None":
        return None
    return value


def validate_gui_observer_channel(channel: dict[str, Any]) -> dict[str, Any]:
    normalized = normalize_gui_observer_channel(channel)
    observer = str(normalized.get("observer", ""))
    projection = str(normalized.get("projection", ""))
    if observer == "inspect_writer_document" and projection == "text":
        collection = next(
            (
                str(item.get("value", "")).lower()
                for item in normalized.get("arguments", [])
                if isinstance(item, dict) and item.get("name") == "collection"
            ),
            "",
        )
        if collection not in {"endnotes", "footnotes"}:
            raise GuiObserverContractError(
                "inspect_writer_document.text requires collection=endnotes "
                "or collection=footnotes"
            )
        return normalized
    if observer == "inspect_draw_page_object":
        if projection not in _DRAW_PAGE_OBJECT_PROJECTIONS:
            raise GuiObserverContractError(
                f"unsupported GUI observer channel: {observer}.{projection}"
            )
        return normalized
    if projection not in _SUPPORTED_PROJECTIONS.get(observer, frozenset()):
        raise GuiObserverContractError(
            f"unsupported GUI observer channel: {observer}.{projection}"
        )
    return normalized


def validate_gui_observation_plan(plan: dict[str, Any]) -> None:
    for plan_index, item in enumerate(plan.get("plans", [])):
        if not isinstance(item, dict) or item.get("status") != "planned":
            continue
        for channel_index, channel in enumerate(item.get("observer_channels", [])):
            try:
                validate_gui_observer_channel(channel)
            except GuiObserverContractError as error:
                intent_id = item.get("intent_id", f"plan[{plan_index}]")
                raise GuiObserverContractError(
                    f"{intent_id}.observer_channels[{channel_index}]: {error}"
                ) from error


__all__ = [
    "bind_intent_observer_channel",
    "GuiObserverContractError",
    "materialize_checkpoint_observer_channel",
    "normalize_gui_observation_plan",
    "normalize_gui_observer_channel",
    "normalize_gui_observer_value",
    "observer_projection_pairs",
    "validate_gui_observation_plan",
    "validate_gui_observer_channel",
]
