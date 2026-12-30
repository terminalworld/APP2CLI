from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import tempfile
from types import CodeType, FrameType
from typing import Any, Callable, Iterable
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from generation_pipeline.document_object_state import (
    document_object_state_delta,
    is_document_object_state,
    observe_document_object_properties,
)
from generation_pipeline.gui_observer_contract import normalize_gui_observer_channel
from generation_pipeline.task_spec import parse_named_values


class IntentObservationError(RuntimeError):
    pass


_SAFE_ARTIFACT_COMPONENT = re.compile(r"[^a-zA-Z0-9_.-]+")


def _snapshot_contract(document: Any) -> tuple[str, str, str]:
    supports_service = getattr(document, "supportsService", None)
    if not callable(supports_service):
        raise IntentObservationError("active component has no document service identity")
    for service, suffix, filter_name, label in (
        ("com.sun.star.text.TextDocument", ".odt", "writer8", "Writer"),
        ("com.sun.star.sheet.SpreadsheetDocument", ".ods", "calc8", "Calc"),
        (
            "com.sun.star.presentation.PresentationDocument",
            ".odp",
            "impress8",
            "Impress",
        ),
    ):
        if supports_service(service):
            return suffix, filter_name, label
    raise IntentObservationError("active component is not a supported document")


def gui_document_snapshot_suffix(frame: FrameType) -> str:
    return _snapshot_contract(_document_from_frame(frame))[0]


def export_gui_document_snapshot(frame: FrameType, target: Path) -> None:
    document = _document_from_frame(frame)
    suffix, selected_filter, label = _snapshot_contract(document)
    if target.suffix.lower() != suffix:
        raise IntentObservationError(
            f"{label} snapshot target must use {suffix}: {target}"
        )
    import uno

    target.parent.mkdir(parents=True, exist_ok=True)
    filter_name = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
    filter_name.Name = "FilterName"
    filter_name.Value = selected_filter
    overwrite = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
    overwrite.Name = "Overwrite"
    overwrite.Value = True
    document.storeToURL(
        uno.systemPathToFileUrl(str(target.resolve())),
        (filter_name, overwrite),
    )
    if not target.is_file():
        raise IntentObservationError(
            f"{label} snapshot export produced no artifact: {target}"
        )


def artifact_channel_supported(channel: dict[str, Any]) -> bool:
    channel = normalize_gui_observer_channel(channel)
    observer = channel.get("observer")
    if observer == "writer_page_style":
        return channel.get("projection") in {
            "HeaderIsOn",
            *_ODT_PAGE_STYLE_TEXT_ELEMENTS,
        }
    if observer == "inspect_page_style":
        return channel.get("projection") in {"value", "text", "text_object"}
    if observer == "inspect_page_style_field_content":
        return channel.get("projection") == "first_element.text"
    if observer == "page_style_header":
        return channel.get("projection") == "text"
    if observer == "inspect_document_style_properties":
        return channel.get("projection") == "IsLandscape"
    if observer == "document_endnotes":
        return channel.get("projection") == "count"
    if observer in {"document_footnotes", "parse_footnotes"}:
        return channel.get("projection") in {
            "count",
            "has_elements",
            "text",
            "string",
        }
    if observer == "parse_writer_notes":
        return channel.get("projection") == "count"
    if observer == "inspect_writer_document" and channel.get("projection") == "text":
        arguments = parse_named_values(channel.get("arguments", []))
        return str(arguments.get("collection", "")).lower() in {
            "endnotes",
            "footnotes",
        }
    if observer == "writer_document_model":
        return channel.get("projection") in {
            "list_label",
            "text",
            "text_frames[0].text.string",
        }
    if observer == "inspect_draw_page":
        return channel.get("projection") == "object_count"
    if observer == "inspect_document_embedded_objects":
        return channel.get("projection") == "count"
    if observer == "inspect_document_links":
        return channel.get("projection") in {"link_count", "target_path"}
    if observer == "inspect_document_properties":
        return channel.get("projection") == "is_readonly"
    if observer == "inspect_document_qr_code":
        return channel.get("projection") in {
            "payload",
            "error_correction",
            "border",
        }
    if observer == "inspect_draw_page_object":
        return channel.get("projection") in {
            "SignatureLineSuggestedSignerName",
            "SignatureLineSuggestedSignerTitle",
            "SignatureLineSuggestedSignerEmail",
            "SignatureLineCanAddComment",
            "SignatureLineShowSignDate",
            "SignatureLineSigningInstructions",
        }
    if observer == "inspect_document_indexes":
        return channel.get("projection") == "count"
    if observer == "inspect_document_redlines":
        return channel.get("projection") == "count"
    if observer == "observe_tracked_changes":
        return channel.get("projection") in {"change_count", "count"}
    if observer == "document_style_properties":
        arguments = parse_named_values(channel.get("arguments", []))
        return (
            channel.get("projection") == "hex_value"
            and arguments.get("style_family") == "PageStyles"
            and arguments.get("property") in {"BackColor", "FillColor"}
            and isinstance(arguments.get("style_name"), str)
            and bool(arguments.get("style_name"))
        )
    if observer in {"get_document_text", "read_document_text"}:
        return channel.get("projection") in {"full_text", "text"}
    if observer == "document_text":
        return channel.get("projection") == "substring"
    if observer == "read_paragraph_numbering_level":
        return channel.get("projection") == "bullet_char"
    if observer in {"inspect_text_field", "inspect_text_fields", "parse_text_fields"}:
        return channel.get("projection") in {
            "author_trimmed",
            "content",
            "count",
            "has_elements",
            "has_more_elements",
            "supports_service",
            "text",
            "value",
            "each_matching_field.value",
        }
    if observer == "inspect_content_control":
        return channel.get("projection") in {"alias", "tag", "tab_index"}
    if observer == "inspect_paragraph_style_properties":
        return channel.get("projection") == "parent_style"
    if observer == "parse_comments":
        return channel.get("projection") == "resolved"
    if observer == "inspect_current_selection":
        return channel.get("projection") in {
            "paragraph.left_margin",
            "paragraph.right_margin",
            "paragraph.top_margin",
            "paragraph.bottom_margin",
            "paragraph.first_line_indent",
            "text",
        }
    if observer == "parse_document":
        return channel.get("projection") == "first_text_element"
    if observer == "inspect_document":
        return channel.get("projection") in {"is_read_only", "page_count", "text"}
    if observer in {
        "document_layout",
        "document_properties",
        "inspect_document_layout",
        "inspect_writer_document",
    }:
        return channel.get("projection") == "page_count"
    return observer in {
        "parse_document_text",
        "parse_draw_page",
        "parse_paragraphs",
        "parse_tables",
        "writer_tracked_changes",
        "writer_document_text",
    }


ODF_NS = {
    "config": "urn:oasis:names:tc:opendocument:xmlns:config:1.0",
    "dc": "http://purl.org/dc/elements/1.1/",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "meta": "urn:oasis:names:tc:opendocument:xmlns:meta:1.0",
    "loext": "urn:org:documentfoundation:names:experimental:office:xmlns:loext:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
}


_ODT_PAGE_STYLE_TEXT_ELEMENTS = {
    "header.default.text": "header",
    "header.first.text": "header-first",
    "header.left.text": "header-left",
    "header.right.text": "header-right",
    "footer.default.text": "footer",
    "footer.first.text": "footer-first",
    "footer.left.text": "footer-left",
    "footer.right.text": "footer-right",
}


_ODT_TEXT_FIELD_SERVICES = {
    "text-input": "com.sun.star.text.TextField.Input",
    "user-field-input": "com.sun.star.text.TextField.InputUser",
    "variable-set": "com.sun.star.text.TextField.SetExpression",
    "variable-get": "com.sun.star.text.TextField.GetExpression",
    "page-count": "com.sun.star.text.TextField.PageCount",
    "page-number": "com.sun.star.text.TextField.PageNumber",
    "paragraph-count": "com.sun.star.text.TextField.ParagraphCount",
    "word-count": "com.sun.star.text.TextField.WordCount",
    "character-count": "com.sun.star.text.TextField.CharacterCount",
}


def _odt_page_count(artifact: Path) -> int:
    with ZipFile(artifact) as archive:
        try:
            root = ET.fromstring(archive.read("meta.xml"))
        except KeyError as error:
            raise IntentObservationError("ODT artifact has no meta.xml") from error
        statistic_tag = f"{{{ODF_NS['meta']}}}document-statistic"
        page_count_key = f"{{{ODF_NS['meta']}}}page-count"
        statistic = next(root.iter(statistic_tag), None)
        if statistic is not None and statistic.get(page_count_key) is not None:
            try:
                return int(statistic.get(page_count_key, ""))
            except ValueError as error:
                raise IntentObservationError(
                    "ODT metadata has an invalid page count"
                ) from error

        try:
            content = ET.fromstring(archive.read("content.xml"))
            styles = ET.fromstring(archive.read("styles.xml"))
        except KeyError as error:
            raise IntentObservationError(
                "ODT has no page-count metadata or page-break structure"
            ) from error
    style_name_key = f"{{{ODF_NS['style']}}}name"
    break_key = f"{{{ODF_NS['fo']}}}break-before"
    paragraph_properties = f"{{{ODF_NS['style']}}}paragraph-properties"
    page_break_styles: set[str] = set()
    for root in (styles, content):
        for style in root.iter(f"{{{ODF_NS['style']}}}style"):
            properties = next(
                (child for child in style if child.tag == paragraph_properties),
                None,
            )
            if properties is not None and properties.get(break_key) == "page":
                name = style.get(style_name_key)
                if name:
                    page_break_styles.add(name)
    style_key = f"{{{ODF_NS['text']}}}style-name"
    paragraph_tags = {
        f"{{{ODF_NS['text']}}}p",
        f"{{{ODF_NS['text']}}}h",
    }
    breaks = sum(
        1
        for element in content.iter()
        if element.tag in paragraph_tags
        and element.get(style_key) in page_break_styles
    )
    return 1 + breaks


def _odt_load_readonly(artifact: Path) -> bool:
    try:
        with ZipFile(artifact) as archive:
            root = ET.fromstring(archive.read("settings.xml"))
    except (KeyError, OSError, ET.ParseError) as error:
        raise IntentObservationError(
            f"ODT artifact has no valid settings.xml: {error}"
        ) from error
    item_tag = f"{{{ODF_NS['config']}}}config-item"
    name_key = f"{{{ODF_NS['config']}}}name"
    type_key = f"{{{ODF_NS['config']}}}type"
    matches = [
        item
        for item in root.iter(item_tag)
        if item.get(name_key) == "LoadReadonly"
    ]
    if len(matches) != 1:
        raise IntentObservationError(
            "ODT settings must contain exactly one LoadReadonly item"
        )
    item = matches[0]
    if item.get(type_key) != "boolean":
        raise IntentObservationError("ODT LoadReadonly setting is not boolean")
    value = (item.text or "").strip().lower()
    if value not in {"true", "false"}:
        raise IntentObservationError("ODT LoadReadonly setting is invalid")
    return value == "true"


def _count(collection: Any) -> int:
    get_count = getattr(collection, "getCount", None)
    if callable(get_count):
        return int(get_count())
    return len(collection)


def _item(collection: Any, index: int) -> Any:
    get_by_index = getattr(collection, "getByIndex", None)
    if callable(get_by_index):
        return get_by_index(index)
    return collection[index]


def _items(collection: Any) -> list[Any]:
    return [_item(collection, index) for index in range(_count(collection))]


def _enumeration_items(collection: Any) -> list[Any]:
    create = getattr(collection, "createEnumeration", None)
    if not callable(create):
        return _items(collection)
    enumeration = create()
    values = []
    while enumeration.hasMoreElements():
        values.append(enumeration.nextElement())
    return values


def _property(value: Any, name: str) -> Any:
    getter = getattr(value, "getPropertyValue", None)
    if callable(getter):
        try:
            return getter(name)
        except Exception:
            pass
    if hasattr(value, name):
        return getattr(value, name)
    named_getter = getattr(value, f"get{name}", None)
    if callable(named_getter):
        try:
            return named_getter()
        except TypeError:
            pass
    raise IntentObservationError(f"UNO property is unavailable: {name}")


def _chart_member(value: Any, name: str) -> Any:
    try:
        member = getattr(value, name)
    except Exception:
        member = None
    if member is not None:
        return member
    getter = getattr(value, f"get{name}", None)
    if callable(getter):
        return getter()
    property_getter = getattr(value, "getPropertyValue", None)
    if callable(property_getter):
        try:
            return property_getter(name)
        except Exception:
            pass
    raise IntentObservationError(f"UNO chart member is unavailable: {name}")


def _scalar(value: Any, label: str) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    enum_value = getattr(value, "value", None)
    if isinstance(enum_value, (bool, int, float, str)):
        return enum_value
    raise IntentObservationError(f"UNO property is not a scalar: {label}")


def _enum_name(value: Any, label: str) -> str:
    scalar = _scalar(value, label)
    return str(scalar).rsplit(".", 1)[-1].upper()


def _collection_attribute(document: Any, name: str) -> Any:
    value = getattr(document, name, None)
    if value is not None:
        return value
    getter = getattr(document, f"get{name}", None)
    if callable(getter):
        return getter()
    raise IntentObservationError(f"document collection is unavailable: {name}")


def _live_table_state(
    document: Any,
    *,
    table_index: int | None = None,
    cell_names: list[str] | None = None,
) -> dict[str, Any]:
    tables = document.getTextTables()
    state = {
        "count": _count(tables),
        "tables": [
            {
                "index": index,
                "rows": _count(_item(tables, index).getRows()),
                "columns": _count(_item(tables, index).getColumns()),
            }
            for index in range(_count(tables))
        ],
    }
    requested = list(cell_names or [])
    if requested:
        if table_index is None:
            table_index = 0
        if table_index < 0 or table_index >= state["count"]:
            raise IntentObservationError(
                f"table_index {table_index} does not exist"
            )
        table = _item(tables, table_index)
        state["cells"] = {
            name: str(table.getCellByName(name).String) for name in requested
        }
        state["table_index"] = table_index
    return state


def _table_object(document: Any, arguments: dict[str, Any]) -> tuple[int, Any]:
    tables = document.getTextTables()
    index = int(arguments.get("table_index", arguments.get("table", 0)))
    if index < 0 or index >= _count(tables):
        raise IntentObservationError(f"table index {index} does not exist")
    return index, _item(tables, index)


def _missing_index_state(
    identity: str, index: int, projection: str
) -> dict[str, Any]:
    if index < 0:
        raise IntentObservationError(f"{identity} index must be non-negative")
    return {identity: index, "exists": False, projection: None}


def _table_cells(table: Any) -> dict[str, str]:
    get_names = getattr(table, "getCellNames", None)
    if not callable(get_names):
        raise IntentObservationError("text table has no cell-name enumeration")
    return {
        str(name): str(table.getCellByName(name).String)
        for name in get_names()
    }


def _document_from_frame(frame: FrameType) -> Any:
    owner = frame.f_locals.get("self")
    ui_test = getattr(owner, "ui_test", None)
    get_component = getattr(ui_test, "get_component", None)
    if callable(get_component):
        try:
            document = get_component()
        except Exception:
            document = None
        if document is not None:
            return document
    document = frame.f_locals.get("document")
    if document is None:
        raise IntentObservationError("active LibreOffice document is unavailable")
    return document


def _paragraph_texts_live(document: Any) -> list[str]:
    return [str(paragraph.String) for paragraph in _paragraphs_live(document)]


def _paragraphs_live(document: Any) -> list[Any]:
    enumeration = document.Text.createEnumeration()
    paragraphs: list[Any] = []
    while enumeration.hasMoreElements():
        element = enumeration.nextElement()
        supports_service = getattr(element, "supportsService", None)
        if callable(supports_service) and supports_service(
            "com.sun.star.text.TextTable"
        ):
            continue
        if hasattr(element, "String"):
            paragraphs.append(element)
        elif hasattr(element, "getString"):
            paragraphs.append(element)
    return paragraphs


def _writer_outline_tree(document: Any) -> list[dict[str, Any]]:
    roots: list[dict[str, Any]] = []
    stack: list[tuple[int, dict[str, Any]]] = []
    for paragraph in _paragraphs_live(document):
        text = str(_property(paragraph, "String"))
        try:
            level = int(_property(paragraph, "OutlineLevel"))
        except IntentObservationError:
            level = 0
        if not text or level < 1:
            continue
        node: dict[str, Any] = {"label": text, "children": []}
        while stack and stack[-1][0] >= level:
            stack.pop()
        if stack:
            stack[-1][1]["children"].append(node)
        else:
            roots.append(node)
        stack.append((level, node))
    return roots


def _typed_arguments(channel: dict[str, Any]) -> dict[str, Any]:
    raw = channel.get("arguments", [])
    if not isinstance(raw, list):
        raise IntentObservationError("observer channel arguments must be V3 values")
    return parse_named_values(raw, "observer_channel.arguments")


def _current_controller(document: Any) -> Any:
    controller = getattr(document, "CurrentController", None)
    if controller is None:
        get_controller = getattr(document, "getCurrentController", None)
        controller = get_controller() if callable(get_controller) else None
    if controller is None:
        raise IntentObservationError(
            "active LibreOffice document has no current controller"
        )
    return controller


def _calc_cell_from_arguments(document: Any, arguments: dict[str, Any]) -> Any:
    raw_sheet = arguments.get(
        "sheet_index", arguments.get("sheet", arguments.get("table", 0))
    )
    if isinstance(raw_sheet, dict):
        raw_sheet = raw_sheet.get("sheet_index", 0)
    if isinstance(raw_sheet, str):
        match = re.fullmatch(r"sheet_index[:_](\d+)", raw_sheet)
        if match is not None:
            raw_sheet = match.group(1)
    sheets = document.getSheets()
    if isinstance(raw_sheet, str) and not re.fullmatch(r"-?\d+", raw_sheet):
        if not raw_sheet or not sheets.hasByName(raw_sheet):
            raise IntentObservationError("Calc sheet name does not exist")
        sheet = sheets.getByName(raw_sheet)
    else:
        sheet_index = int(raw_sheet)
        if sheet_index < 0:
            raise IntentObservationError("Calc sheet index must be non-negative")
        sheet = sheets.getByIndex(sheet_index)
    cell_name = arguments.get("cell")
    if cell_name is not None:
        name = str(cell_name)
        if not name:
            raise IntentObservationError("Calc A1 cell name must not be empty")
        return sheet.getCellRangeByName(name)
    column = int(arguments.get("column_index", arguments.get("column", -1)))
    row = int(arguments.get("row_index", arguments.get("row", -1)))
    if min(column, row) < 0:
        raise IntentObservationError(
            "Calc cell observer requires an A1 cell or zero-based row/column"
        )
    return sheet.getCellByPosition(column, row)


def _calc_numeric_value(cell: Any) -> int | float:
    value = float(cell.getValue())
    return int(value) if value.is_integer() else value


def _uno_enum_tail(value: Any) -> str:
    return str(getattr(value, "value", value)).rsplit(".", 1)[-1].upper()


def _calc_locale_display(locale: Any) -> str:
    language = str(getattr(locale, "Language", ""))
    country = str(getattr(locale, "Country", ""))
    if not language:
        return "[None]"
    if language.lower() == "en" and country.upper() == "US":
        return "English (USA)"
    return language + (f" ({country})" if country else "")


def _calc_script_locale_value(locale: Any) -> str:
    language = str(getattr(locale, "Language", ""))
    country = str(getattr(locale, "Country", ""))
    if language.lower() in {"", "zxx"}:
        return "[None]"
    return "-".join(item for item in (language, country) if item)


def _calc_number_format_state(document: Any, cell: Any) -> dict[str, Any]:
    formats = document.getNumberFormats()
    properties = formats.getByKey(int(_property(cell, "NumberFormat")))
    code = str(_property(properties, "FormatString"))
    positive = code.split(";", 1)[0]
    integer, _, fractional = positive.partition(".")
    decimal_places = sum(character in {"0", "#"} for character in fractional)
    leading_zeroes = integer.count("0")
    locale = getattr(properties, "Locale", getattr(cell, "CharLocale", None))
    return {
        "category": "Number",
        "locale": _calc_locale_display(locale),
        "decimal_places": str(decimal_places),
        "leading_zeroes": str(leading_zeroes),
        "negative_numbers_red": "[RED]" in code.upper(),
        "thousands_separator": "," in integer,
        "format_code": code,
    }


def _calc_selected_cell(document: Any) -> Any:
    selection = _current_controller(document).getSelection()
    get_address = getattr(selection, "getCellAddress", None)
    if callable(get_address):
        address = get_address()
    else:
        range_address = selection.getRangeAddress()
        address = type(
            "CalcSelectedCellAddress",
            (),
            {
                "Sheet": range_address.Sheet,
                "Column": range_address.StartColumn,
                "Row": range_address.StartRow,
            },
        )()
    return document.getSheets().getByIndex(address.Sheet).getCellByPosition(
        address.Column, address.Row
    )


def _calc_rounded_numeric_value(
    cell: Any, arguments: dict[str, Any], projection: str
) -> int | float:
    value = float(cell.getValue())
    encoded = re.fullmatch(
        r"numeric_value_rounded_(\d+)_(?:decimal|decimals)", projection
    )
    if encoded is not None:
        return round(value, int(encoded.group(1)))
    if projection == "numeric_value_rounded_integer":
        return round(value)
    if projection not in {"rounded_number", "rounded_numeric_value"}:
        raise IntentObservationError(
            f"unsupported Calc rounded-number projection: {projection}"
        )
    if "decimal_places" not in arguments:
        raise IntentObservationError(
            "Calc rounded-number observer requires decimal_places"
        )
    return round(value, int(arguments["decimal_places"]))


def _calc_range_numeric_values(
    document: Any, arguments: dict[str, Any]
) -> list[int | float]:
    range_name = str(arguments.get("range", ""))
    if not range_name:
        raise IntentObservationError(
            "Calc numeric-values observer requires a source-bound range"
        )
    cell_arguments = dict(arguments)
    cell_arguments["cell"] = range_name
    target = _calc_cell_from_arguments(document, cell_arguments)
    address = target.getRangeAddress()
    sheet_arguments = dict(arguments)
    sheet_arguments.pop("range", None)
    values = []
    for row in range(address.StartRow, address.EndRow + 1):
        for column in range(address.StartColumn, address.EndColumn + 1):
            positioned = dict(sheet_arguments, column=column, row=row)
            values.append(
                _calc_numeric_value(
                    _calc_cell_from_arguments(document, positioned)
                )
            )
    return values


def _calc_numeric_arithmetic_sequence(
    document: Any, arguments: dict[str, Any]
) -> dict[str, int | float]:
    sheet_index = int(arguments.get("sheet_index", arguments.get("sheet", 0)))
    range_name = str(arguments.get("range", ""))
    if sheet_index < 0 or not range_name:
        raise IntentObservationError(
            "Calc arithmetic-sequence observer target is incomplete"
        )
    sheet = document.getSheets().getByIndex(sheet_index)
    target = sheet.getCellRangeByName(range_name)
    address = target.getRangeAddress()
    if address.StartColumn != address.EndColumn and address.StartRow != address.EndRow:
        raise IntentObservationError(
            "Calc arithmetic-sequence observer requires one row or one column"
        )
    values = []
    for row in range(address.StartRow, address.EndRow + 1):
        for column in range(address.StartColumn, address.EndColumn + 1):
            values.append(_calc_numeric_value(sheet.getCellByPosition(column, row)))
    if not values:
        raise IntentObservationError("Calc arithmetic-sequence range is empty")
    step: int | float = 0 if len(values) == 1 else values[1] - values[0]
    return {
        "first": values[0],
        "last": values[-1],
        "step": step,
        "count": len(values),
    }


def _calc_range_cell_values(
    document: Any, arguments: dict[str, Any]
) -> list[dict[str, Any]]:
    sheet_index = int(arguments.get("sheet_index", 0))
    range_name = arguments.get("range")
    if sheet_index < 0 or not isinstance(range_name, str) or not range_name:
        raise IntentObservationError(
            "Calc range-cell observer target is incomplete"
        )
    sheet = document.getSheets().getByIndex(sheet_index)
    address = sheet.getCellRangeByName(range_name).getRangeAddress()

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
            "value": _calc_numeric_value(
                sheet.getCellByPosition(column, row)
            ),
        }
        for row in range(address.StartRow, address.EndRow + 1)
        for column in range(address.StartColumn, address.EndColumn + 1)
    ]


def _calc_table_cells(
    document: Any, arguments: dict[str, Any]
) -> Any:
    raw_table = arguments.get("table", arguments.get("sheet_index", 0))
    if isinstance(raw_table, dict):
        raw_table = raw_table.get("sheet_index", 0)
    if isinstance(raw_table, str):
        match = re.fullmatch(r"sheet_index[:_](\d+)", raw_table)
        if match is not None:
            raw_table = match.group(1)
    sheet_index = int(raw_table)
    if sheet_index < 0:
        raise IntentObservationError("Calc sheet index must be non-negative")
    sheet = document.getSheets().getByIndex(sheet_index)
    range_name = arguments.get("range")
    if range_name is not None:
        if not isinstance(range_name, str) or not range_name:
            raise IntentObservationError("Calc table range must be source-bound")
        address = sheet.getCellRangeByName(range_name).getRangeAddress()
    else:
        cursor = sheet.createCursor()
        goto_used_end = getattr(cursor, "gotoEndOfUsedArea", None)
        if not callable(goto_used_end):
            raise IntentObservationError(
                "Calc sheet has no public used-area cursor"
            )
        goto_used_end(True)
        address = cursor.getRangeAddress()
    if (
        address.StartColumn == address.EndColumn
        and address.StartRow == address.EndRow
    ):
        cell = sheet.getCellByPosition(address.StartColumn, address.StartRow)
        get_type = getattr(cell, "getType", None)
        cell_type = str(get_type()).upper() if callable(get_type) else ""
        return (
            _calc_numeric_value(cell)
            if "VALUE" in cell_type or "FORMULA" in cell_type
            else str(cell.getString())
        )
    return [
        [
            {
                "formula": str(
                    sheet.getCellByPosition(column, row).getFormula()
                ),
                "string": str(
                    sheet.getCellByPosition(column, row).getString()
                ),
                "value": _calc_numeric_value(
                    sheet.getCellByPosition(column, row)
                ),
            }
            for column in range(address.StartColumn, address.EndColumn + 1)
        ]
        for row in range(address.StartRow, address.EndRow + 1)
    ]


def _first_uno_property(value: Any, *names: str) -> Any:
    for name in names:
        try:
            return _property(value, name)
        except IntentObservationError:
            continue
    raise IntentObservationError(
        "UNO properties are unavailable: " + ", ".join(names)
    )


def _uno_member(value: Any, name: str) -> Any:
    getter = getattr(value, f"get{name}", None)
    if callable(getter):
        try:
            return getter()
        except TypeError:
            pass
    return _property(value, name)


def _uno_enum_name(value: Any) -> str:
    return str(getattr(value, "value", value)).rsplit(".", 1)[-1].upper()


def _calc_validation_state(document: Any, arguments: dict[str, Any]) -> dict[str, Any]:
    cell = _calc_cell_from_arguments(document, arguments)
    validation = _property(cell, "Validation")
    validation_type = _uno_enum_name(_uno_member(validation, "Type"))
    allow_label = {
        "ANY": "All values",
        "WHOLE": "Integer",
        "DECIMAL": "Decimal",
        "DATE": "Date",
        "TIME": "Time",
        "TEXT_LEN": "Text length",
        "LIST": "List",
        "CELL_RANGE": "Cell range",
        "CUSTOM": "Custom",
    }.get(validation_type, validation_type)
    operator = _uno_enum_name(_uno_member(validation, "Operator"))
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
    alert_style = _uno_enum_name(
        _first_uno_property(validation, "ErrorAlertStyle", "AlertStyle")
    )
    alert_label = {
        "STOP": "Stop",
        "WARNING": "Warning",
        "INFO": "Information",
        "MACRO": "Macro",
    }.get(alert_style, alert_style)
    formula1 = str(_uno_member(validation, "Formula1"))
    if validation_type == "LIST" and formula1.startswith("$"):
        allow_label = "Cell range"
    list_entries = formula1
    if re.fullmatch(r'"(?:[^"]|"")*"(?:;"(?:[^"]|"")*")*', formula1):
        list_entries = "\n".join(
            item.replace('""', '"')
            for item in re.findall(r'"((?:[^"]|"")*)"', formula1)
        )
    return {
        "allow": allow_label,
        "formula": formula1.replace(";", ","),
        "source_range": formula1,
        "list_entries": list_entries,
        "criteria.allow_type": allow_label,
        "criteria.allow_empty": (
            "true"
            if bool(
                _first_uno_property(
                    validation, "IgnoreBlankCells", "AllowBlankCells"
                )
            )
            else "false"
        ),
        "criteria.condition": condition,
        "criteria.minimum": formula1,
        "criteria.maximum": str(_uno_member(validation, "Formula2")),
        "input_help.enabled": (
            "true" if bool(_property(validation, "ShowInputMessage")) else "false"
        ),
        "input_help.title": str(_property(validation, "InputTitle")),
        "input_help.message": str(_property(validation, "InputMessage")),
        "error_alert.action": alert_label,
        "error_alert.title": str(_property(validation, "ErrorTitle")),
        "error_alert.message": str(_property(validation, "ErrorMessage")),
    }


def _calc_position_display(document: Any) -> str:
    controller = _current_controller(document)
    get_selection = getattr(controller, "getSelection", None)
    selection = get_selection() if callable(get_selection) else None
    if selection is None:
        raise IntentObservationError("Calc position display has no selection")
    get_address = getattr(selection, "getCellAddress", None)
    if callable(get_address):
        address = get_address()
    else:
        get_range = getattr(selection, "getRangeAddress", None)
        if not callable(get_range):
            raise IntentObservationError(
                "Calc position display selection has no public address"
            )
        range_address = get_range()
        address = type(
            "CalcAddress",
            (),
            {
                "Sheet": range_address.Sheet,
                "Column": range_address.StartColumn,
                "Row": range_address.StartRow,
            },
        )()
    names = _property(document, "NamedRanges")
    for name in names.getElementNames():
        named = names.getByName(name)
        referred = named.getReferredCells()
        if referred is None:
            continue
        referred_address = referred.getRangeAddress()
        if (
            referred_address.Sheet == address.Sheet
            and referred_address.StartColumn <= address.Column <= referred_address.EndColumn
            and referred_address.StartRow <= address.Row <= referred_address.EndRow
        ):
            return str(name)
    column = address.Column + 1
    label = ""
    while column:
        column, remainder = divmod(column - 1, 26)
        label = chr(65 + remainder) + label
    return f"{label}{address.Row + 1}"


def _calc_page_style(document: Any, style_name: str = "default") -> Any:
    families = _uno_member(document, "StyleFamilies")
    page_styles = families.getByName("PageStyles")
    names = list(page_styles.getElementNames())
    wanted = next(
        (name for name in names if str(name).lower() == style_name.lower()),
        None,
    )
    if wanted is None:
        active = _current_controller(document).getActiveSheet()
        wanted = str(_property(active, "PageStyle"))
    return page_styles.getByName(wanted)


def _a1_column(index: int) -> str:
    value = index + 1
    label = ""
    while value:
        value, remainder = divmod(value - 1, 26)
        label = chr(65 + remainder) + label
    return label


def _calc_range_text(address: Any, *, rows: bool = False, columns: bool = False) -> str:
    if rows:
        return (
            f"${address.StartRow + 1}"
            if address.StartRow == address.EndRow
            else f"${address.StartRow + 1}:${address.EndRow + 1}"
        )
    if columns:
        start = _a1_column(address.StartColumn)
        end = _a1_column(address.EndColumn)
        return f"${start}" if start == end else f"${start}:${end}"
    start = f"${_a1_column(address.StartColumn)}${address.StartRow + 1}"
    end = f"${_a1_column(address.EndColumn)}${address.EndRow + 1}"
    return start if start == end else f"{start}:{end}"


def _calc_print_sheet(document: Any, arguments: dict[str, Any]) -> Any:
    sheets = document.getSheets()
    requested = arguments.get("sheet")
    if requested == "newly copied sheet":
        return sheets.getByIndex(sheets.getCount() - 1)
    if isinstance(requested, str) and requested and sheets.hasByName(requested):
        return sheets.getByName(requested)
    return _current_controller(document).getActiveSheet()


def _calc_print_settings(document: Any, arguments: dict[str, Any]) -> dict[str, str]:
    sheet = _calc_print_sheet(document, arguments)
    print_areas = tuple(sheet.getPrintAreas())
    print_range = ";".join(_calc_range_text(item) for item in print_areas)
    rows = sheet.getTitleRows()
    columns = sheet.getTitleColumns()
    repeating_rows = (
        _calc_range_text(rows, rows=True) if sheet.getPrintTitleRows() else ""
    )
    repeating_columns = (
        _calc_range_text(columns, columns=True)
        if sheet.getPrintTitleColumns()
        else ""
    )
    return {
        "print_area.range": print_range,
        "print_area.selection_entry_text": (
            "- selection -" if print_areas else "- entire sheet -"
        ),
        "print_titles.repeating_rows": repeating_rows,
        "print_titles.repeating_columns": repeating_columns,
        "print_area_range": print_range,
        "print_area_mode": "- selection -" if print_areas else "- entire sheet -",
        "repeating_rows": repeating_rows,
        "repeating_columns": repeating_columns,
    }


def _presentation_page(document: Any, arguments: dict[str, Any]) -> Any:
    pages = _collection_attribute(document, "DrawPages")
    if "slide_number" in arguments:
        number = int(arguments["slide_number"])
        if number < 1:
            raise IntentObservationError("slide_number must be one-based and positive")
        index = number - 1
    else:
        index = int(arguments.get("slide_index", arguments.get("page_index", 0)))
    if index < 0 or index >= _count(pages):
        raise IntentObservationError(f"presentation slide index {index} does not exist")
    return _item(pages, index)


def _presentation_graphic_links(document: Any) -> list[str]:
    links: list[str] = []
    pages = _collection_attribute(document, "DrawPages")
    for page_index in range(_count(pages)):
        page = _item(pages, page_index)
        for shape_index in range(_count(page)):
            shape = _item(page, shape_index)
            supports_service = getattr(shape, "supportsService", None)
            if callable(supports_service) and not supports_service(
                "com.sun.star.drawing.GraphicObjectShape"
            ):
                continue
            for property_name in ("GraphicURL", "GraphicStreamURL"):
                try:
                    value = _property(shape, property_name)
                except IntentObservationError:
                    continue
                if not isinstance(value, str) or not value:
                    continue
                if value.startswith(
                    ("vnd.sun.star.GraphicObject:", "vnd.sun.star.Package:")
                ):
                    continue
                if value not in links:
                    links.append(value)
    return links


def _odp_external_image_links(artifact: Path) -> list[str]:
    try:
        with ZipFile(artifact) as archive:
            content = ET.fromstring(archive.read("content.xml"))
    except (KeyError, OSError, ET.ParseError) as error:
        raise IntentObservationError(
            f"ODP artifact has no valid content.xml: {error}"
        ) from error
    image_tag = f"{{{ODF_NS['draw']}}}image"
    href_key = f"{{{ODF_NS['xlink']}}}href"
    internal_prefixes = (
        "Pictures/",
        "ObjectReplacements/",
        "Thumbnails/",
        "Configurations2/",
    )
    links = []
    for image in content.iter(image_tag):
        href = str(image.get(href_key, ""))
        if (
            href
            and not href.startswith(internal_prefixes)
            and not href.startswith("#")
            and href not in links
        ):
            links.append(href)
    return links


def _page_count(document: Any) -> int:
    controller = _current_controller(document)
    if not hasattr(controller, "PageCount"):
        raise IntentObservationError(
            "active Writer document has no observable page count"
        )
    return int(controller.PageCount)


def _named_item(collection: Any, name: str) -> Any:
    get_by_name = getattr(collection, "getByName", None)
    if callable(get_by_name):
        return get_by_name(name)
    if hasattr(collection, name):
        return getattr(collection, name)
    try:
        return collection[name]
    except (KeyError, IndexError, TypeError) as error:
        raise IntentObservationError(
            f"named item is unavailable: {name}"
        ) from error


def _named_item_or_none(collection: Any, name: str) -> Any | None:
    has_by_name = getattr(collection, "hasByName", None)
    if callable(has_by_name) and not bool(has_by_name(name)):
        return None
    get_element_names = getattr(collection, "getElementNames", None)
    if callable(get_element_names) and name not in set(get_element_names()):
        return None
    return _named_item(collection, name)


def _style_family(document: Any, family_name: str) -> Any:
    families = document.StyleFamilies
    if hasattr(families, family_name):
        return getattr(families, family_name)
    return _named_item(families, family_name)


def _page_style(document: Any, arguments: dict[str, Any]) -> tuple[str, Any]:
    style_name = str(
        arguments.get(
            "style_name",
            arguments.get("page_style", arguments.get("style", "Standard")),
        )
    )
    return style_name, _named_item(
        _style_family(document, "PageStyles"), style_name
    )


def _text_value(document: Any, arguments: dict[str, Any]) -> str:
    text = str(document.Text.String)
    if arguments.get("normalize_line_endings") is True:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    operations = arguments.get("normalization_operations", [])
    if isinstance(operations, list):
        if "remove_line_feed" in operations:
            text = text.replace("\n", "")
        if "remove_carriage_return" in operations:
            text = text.replace("\r", "")
    return text


def _draw_page_object(document: Any, index: int) -> Any:
    draw_page = document.DrawPage
    if index < 0 or index >= _count(draw_page):
        raise IntentObservationError(f"draw-page object {index} does not exist")
    return _item(draw_page, index)


def _draw_shape(document: Any, arguments: dict[str, Any]) -> Any:
    shape_index = int(arguments.get("shape_index", arguments.get("object_index", 0)))
    page_index = int(
        arguments.get("draw_page_index", arguments.get("page_index", 0))
    )
    pages = getattr(document, "DrawPages", None)
    if pages is not None:
        page = _item(pages, page_index)
    else:
        if page_index != 0:
            raise IntentObservationError(
                f"draw-page index {page_index} does not exist"
            )
        page = _collection_attribute(document, "DrawPage")
    if shape_index < 0 or shape_index >= _count(page):
        raise IntentObservationError(
            f"draw-page object {shape_index} does not exist"
        )
    return _item(page, shape_index)


def _shape_text_frame(shape: Any) -> Any:
    getter = getattr(shape, "getText", None)
    if not callable(getter):
        raise IntentObservationError("drawing shape exposes no text frame")
    return getter()


def _chart_document(document: Any) -> Any:
    diagram = getattr(document, "FirstDiagram", None)
    if diagram is not None:
        return document
    embedded = getattr(document, "EmbeddedObjects", None)
    if embedded is not None and _count(embedded):
        component = getattr(_item(embedded, 0), "Component", None)
        if component is not None and getattr(component, "FirstDiagram", None) is not None:
            return component
    raise IntentObservationError("active document exposes no chart model")


def _chart_document_from_frame(
    frame: FrameType, active_document: Any
) -> Any | None:
    candidates = [frame.f_locals.get("xDocument"), active_document]
    seen: set[int] = set()
    for candidate in candidates:
        if candidate is None or id(candidate) in seen:
            continue
        seen.add(id(candidate))
        try:
            return _chart_document(candidate)
        except IntentObservationError:
            continue
    return None


def _selection(document: Any, arguments: dict[str, Any]) -> Any:
    controller = _current_controller(document)
    selection = getattr(controller, "Selection", None)
    if selection is None:
        getter = getattr(controller, "getSelection", None)
        selection = getter() if callable(getter) else None
    if selection is None:
        raise IntentObservationError("current document selection is unavailable")
    count = getattr(selection, "getCount", None)
    if callable(count):
        index = int(arguments.get("selection_index", 0))
        if index < 0 or index >= int(count()):
            raise IntentObservationError(f"selection index {index} does not exist")
        selection = selection.getByIndex(index)
    return selection


def _text_fields(document: Any) -> list[Any]:
    return _enumeration_items(_collection_attribute(document, "TextFields"))


def _content_controls(document: Any) -> list[Any]:
    controls: list[Any] = []
    for paragraph in _enumeration_items(document.Text):
        for portion in _enumeration_items(paragraph):
            control = getattr(portion, "ContentControl", None)
            if control is not None and all(control is not item for item in controls):
                controls.append(control)
    return controls


def _text_frame(document: Any, arguments: dict[str, Any]) -> Any:
    frames = _collection_attribute(document, "TextFrames")
    name = str(arguments.get("frame_name", ""))
    if name:
        return _named_item(frames, name)
    index = int(arguments.get("text_frame_index", arguments.get("object_index", 0)))
    return _item(frames, index)


def _implementation_name(value: Any) -> str:
    getter = getattr(value, "getImplementationName", None)
    if callable(getter):
        return str(getter())
    name = getattr(value, "ImplementationName", None)
    if name is None:
        raise IntentObservationError("UNO object has no implementation name")
    return str(name)


def _document_argument(
    frame: FrameType, default: Any, arguments: dict[str, Any]
) -> Any:
    requested = str(arguments.get("document", ""))
    if requested and requested not in {"active", "current"}:
        candidate = frame.f_locals.get(requested)
        if candidate is not None:
            return candidate
    return default


def _top_focus_window(frame: FrameType) -> Any:
    owner = frame.f_locals.get("self")
    xuitest = getattr(owner, "xUITest", None)
    if xuitest is None:
        xuitest = frame.f_locals.get("xUITest")
    getter = getattr(xuitest, "getTopFocusWindow", None)
    if not callable(getter):
        raise IntentObservationError("UITest top-focus window is unavailable")
    return getter()


def _ui_state(frame: FrameType, control_id: str) -> dict[str, Any]:
    try:
        from uitest.uihelper.common import get_state_as_dict
    except ImportError as error:
        raise IntentObservationError("UITest state helper is unavailable") from error
    window = _top_focus_window(frame)
    try:
        control = window.getChild(control_id)
    except Exception as error:
        raise IntentObservationError(
            f"UITest control is unavailable: {control_id}"
        ) from error
    return dict(get_state_as_dict(control))


def _ui_control(frame: FrameType, control_id: str) -> Any:
    window = _top_focus_window(frame)
    try:
        return window.getChild(control_id)
    except Exception as error:
        raise IntentObservationError(
            f"UITest control is unavailable: {control_id}"
        ) from error


def _optional_ui_state(frame: FrameType, control_id: str) -> dict[str, Any] | None:
    try:
        return _ui_state(frame, control_id)
    except IntentObservationError as error:
        if str(error) != f"UITest control is unavailable: {control_id}":
            raise
        return None


def _text_frame_or_missing(
    document: Any, arguments: dict[str, Any], projection: str
) -> tuple[Any | None, dict[str, Any] | None]:
    frames = _collection_attribute(document, "TextFrames")
    name = str(arguments.get("frame_name", ""))
    if name:
        has_by_name = getattr(frames, "hasByName", None)
        if _count(frames) == 0 or (
            callable(has_by_name) and not bool(has_by_name(name))
        ):
            return None, {"frame_name": name, "exists": False, projection: None}
        return _named_item(frames, name), None
    index = int(arguments.get("text_frame_index", arguments.get("object_index", 0)))
    if index < 0:
        raise IntentObservationError("text-frame index must be non-negative")
    if index >= _count(frames):
        return None, _missing_index_state("text_frame_index", index, projection)
    return _item(frames, index), None


def _command_status(frame: FrameType, document: Any, command: str) -> Any:
    owner = frame.f_locals.get("self")
    context = getattr(owner, "xContext", None)
    if context is None:
        context = frame.f_locals.get("xContext")
    if context is None:
        raise IntentObservationError(
            "command-status observation requires the active UNO context"
        )
    try:
        import unohelper
        from com.sun.star.frame import XStatusListener
        from com.sun.star.util import URL
    except ImportError as error:
        raise IntentObservationError(
            "command-status UNO listener types are unavailable"
        ) from error

    class StatusListener(XStatusListener, unohelper.Base):
        def __init__(self) -> None:
            self.state = None

        def statusChanged(self, event: Any) -> None:
            self.state = event.State

    url = URL()
    url.Complete = command
    transformer = context.ServiceManager.createInstance(
        "com.sun.star.util.URLTransformer"
    )
    _, url = transformer.parseStrict(url)
    dispatcher = _current_controller(document).queryDispatch(url, "_self", 0)
    if dispatcher is None:
        raise IntentObservationError(
            f"command dispatcher is unavailable: {command}"
        )
    listener = StatusListener()
    dispatcher.addStatusListener(listener, url)
    dispatcher.removeStatusListener(listener, url)
    if listener.state is None:
        raise IntentObservationError(
            f"command status was not reported: {command}"
        )
    return listener.state


_PAGE_STYLE_TEXT_PROJECTIONS = {
    "header.default.text": "HeaderText",
    "header.first.text": "HeaderTextFirst",
    "header.left.text": "HeaderTextLeft",
    "header.right.text": "HeaderTextRight",
    "footer.default.text": "FooterText",
    "footer.first.text": "FooterTextFirst",
    "footer.left.text": "FooterTextLeft",
    "footer.right.text": "FooterTextRight",
}


def observe_gui_channel(frame: FrameType, channel: dict[str, Any]) -> dict[str, Any]:
    channel = normalize_gui_observer_channel(channel)
    observer = channel["observer"]
    projection = channel["projection"]
    arguments = _typed_arguments(channel)
    ui_observers = {
        "auto_redaction_target_editor",
        "auto_redaction_targets",
        "chapter_numbering_dialog",
        "inspect_content_control_properties_dialog",
        "inspect_chart_data",
        "inspect_field_dialog",
        "inspect_input_field_dialog",
        "inspect_page_numbering_settings",
        "inspect_tracked_changes_dialog",
        "inspect_word_count_dialog",
        "master_elements_settings",
        "word_count_dialog",
        "document_statistics",
        "get_state_as_dict",
        "parse_auto_redaction_targets",
    }
    document = None if observer in ui_observers else _document_from_frame(frame)

    if observer == "parse_spreadsheet":
        if projection == "sheet_count_delta":
            return {projection: int(document.getSheets().getCount())}
        if projection == "numeric_values":
            return {projection: _calc_range_numeric_values(document, arguments)}
        cell = _calc_cell_from_arguments(document, arguments)
        if projection in {"string", "display_text"}:
            return {projection: str(cell.getString())}
        if projection in {"numeric_value", "value", "number"}:
            return {projection: _calc_numeric_value(cell)}
        if projection == "formula":
            return {projection: str(cell.getFormula())}
        if projection in {"rounded_number", "rounded_numeric_value"} or re.fullmatch(
            r"numeric_value_rounded_(?:integer|\d+_(?:decimal|decimals))",
            projection,
        ):
            return {
                projection: _calc_rounded_numeric_value(
                    cell, arguments, projection
                )
            }
        if projection in {"text", "text_value"}:
            return {projection: str(cell.getString())}
        fields = cell.getTextFields()
        if projection == "text_field_count":
            return {projection: _count(fields)}
        if projection == "url":
            index = int(arguments.get("text_field_index", 0))
            if index < 0 or index >= _count(fields):
                raise IntentObservationError(
                    f"Calc hyperlink index {index} does not exist"
                )
            return {projection: str(_property(_item(fields, index), "URL"))}
        raise IntentObservationError(
            f"unsupported spreadsheet projection: {projection}"
        )
    if observer == "number_format_dialog_state":
        if projection != "text" or arguments.get("control") != "format_code":
            raise IntentObservationError("unsupported number-format dialog state")
        cell = _calc_selected_cell(document)
        return {projection: _calc_number_format_state(document, cell)["format_code"]}
    if observer == "dialog_control":
        if projection != "text" or arguments.get("control") != "formatted":
            raise IntentObservationError("unsupported Calc dialog control")
        return {
            projection: _calc_number_format_state(
                document, _calc_selected_cell(document)
            )["format_code"]
        }
    if observer == "inspect_dialog":
        if (
            projection != "text"
            or arguments.get("dialog") != "row_height"
            or arguments.get("field") != "value"
        ):
            raise IntentObservationError("unsupported Calc dialog inspection")
        cell = str(arguments.get("cell", ""))
        if not cell:
            raise IntentObservationError("Calc row-height inspection needs a cell")
        sheet = document.getSheets().getByIndex(0)
        address = sheet.getCellRangeByName(cell).getCellAddress()
        height = int(sheet.getRows().getByIndex(address.Row).Height)
        return {projection: f"{height / 1000.0:.2f} cm"}
    if observer in {"validation_dialog", "inspect_cell_validation"}:
        state = _calc_validation_state(document, arguments)
        if observer == "validation_dialog":
            property_name = str(arguments.get("property", ""))
            if property_name not in state:
                raise IntentObservationError(
                    f"unsupported validation-dialog property: {property_name}"
                )
            if projection not in {"selected_text", "text"}:
                raise IntentObservationError(
                    f"unsupported validation-dialog projection: {projection}"
                )
            return {projection: state[property_name]}
        if projection not in state:
            raise IntentObservationError(
                f"unsupported cell-validation projection: {projection}"
            )
        return {projection: state[projection]}
    if observer == "position_display":
        if projection != "text":
            raise IntentObservationError(
                f"unsupported position-display projection: {projection}"
            )
        return {projection: _calc_position_display(document)}
    if observer == "named_range_manager":
        if projection != "item_count":
            raise IntentObservationError(
                f"unsupported named-range-manager projection: {projection}"
            )
        return {
            projection: int(_property(document, "NamedRanges").getCount())
        }
    if observer == "inspect_print_area_settings":
        state = _calc_print_settings(document, arguments)
        if projection in state:
            return {projection: state[projection]}
        field = str(arguments.get("field", ""))
        if field not in state:
            raise IntentObservationError(
                f"unsupported print-area field: {field}"
            )
        if projection not in {"text", "selected_entry_text"}:
            raise IntentObservationError(
                f"unsupported print-area projection: {projection}"
            )
        return {projection: state[field]}
    if observer == "inspect_page_format_scale":
        style = _calc_page_style(document)
        width = int(_property(style, "ScaleToPagesX"))
        height = int(_property(style, "ScaleToPagesY"))
        values = {
            "scaling_mode": (
                "Shrink print range(s) to width/height"
                if width > 0 or height > 0
                else "Reduce/enlarge printout"
            ),
            "page_width_text": str(width),
            "page_height_text": str(height),
        }
        if projection not in values:
            raise IntentObservationError(
                f"unsupported page-scale projection: {projection}"
            )
        return {projection: values[projection]}
    if observer in {"inspect_page_format_dialog", "parse_spreadsheet_page_styles"}:
        style_name = str(arguments.get("style", "default"))
        style = _calc_page_style(document, style_name)
        property_name = {
            "first_page_footer_is_shared": "FirstPageFooterIsShared",
            "first_page_header_is_shared": "FirstPageHeaderIsShared",
            "footer_on": "FooterIsOn",
            "header_on": "HeaderIsOn",
        }.get(projection)
        if observer == "inspect_page_format_dialog":
            if arguments.get("option") != "same_header_first_page" or projection != "selected":
                raise IntentObservationError("unsupported page-format option")
            return {
                projection: (
                    "true"
                    if bool(_property(style, "FirstPageHeaderIsShared"))
                    else "false"
                )
            }
        if property_name is None:
            raise IntentObservationError(
                f"unsupported spreadsheet page-style projection: {projection}"
            )
        return {projection: bool(_property(style, property_name))}
    if observer == "inspect_page_style_content_editor":
        if projection != "text":
            raise IntentObservationError("unsupported page-content projection")
        style = _calc_page_style(document)
        if bool(_property(style, "HeaderIsOn")):
            content_name = "FirstPageHeaderContent"
        elif bool(_property(style, "FooterIsOn")):
            content_name = "FirstPageFooterContent"
        else:
            return {projection: ""}
        content = _property(style, content_name)
        zone = str(arguments.get("zone", ""))
        text = {
            "left": _property(content, "LeftText"),
            "center": _property(content, "CenterText"),
            "right": _property(content, "RightText"),
        }.get(zone)
        if text is None:
            raise IntentObservationError(f"unsupported page-content zone: {zone}")
        return {projection: str(text.getString())}
    if observer == "inspect_sheet":
        if projection != "name" or arguments.get("sheet", "current") != "current":
            raise IntentObservationError(
                f"unsupported sheet projection: {projection}"
            )
        controller = _current_controller(document)
        get_active = getattr(controller, "getActiveSheet", None)
        sheet = get_active() if callable(get_active) else controller.ActiveSheet
        get_name = getattr(sheet, "getName", None)
        name = get_name() if callable(get_name) else _property(sheet, "Name")
        return {projection: str(name)}
    if observer == "inspect_consolidation_settings":
        descriptor = document.createConsolidationDescriptor(False)
        if projection == "function":
            return {
                projection: _uno_enum_tail(descriptor.getFunction()).title()
            }
        if projection == "source_range_count":
            return {projection: len(tuple(descriptor.getSources()))}
        if projection == "destination":
            address = descriptor.getStartOutputPosition()
            sheet = document.getSheets().getByIndex(int(address.Sheet))
            column = int(address.Column) + 1
            label = ""
            while column:
                column, remainder = divmod(column - 1, 26)
                label = chr(ord("A") + remainder) + label
            return {
                projection: (
                    f"${sheet.getName()}."
                    f"${label}${int(address.Row) + 1}"
                )
            }
        if projection == "group_by_row_labels":
            return {projection: bool(descriptor.getUseRowHeaders())}
        if projection == "group_by_column_labels":
            return {projection: bool(descriptor.getUseColumnHeaders())}
        raise IntentObservationError(
            f"unsupported consolidation projection: {projection}"
        )
    if observer == "calc_document":
        if projection == "sheets.count":
            return {projection: int(document.getSheets().getCount())}
        if projection == "hidden":
            sheet_index = int(arguments.get("sheet_index", 0))
            row_index = int(arguments.get("row_index", -1))
            if min(sheet_index, row_index) < 0:
                raise IntentObservationError("Calc row target is incomplete")
            row = document.getSheets().getByIndex(sheet_index).getRows().getByIndex(
                row_index
            )
            return {projection: not bool(_property(row, "IsVisible"))}
        if projection == "draw_object_count":
            sheet_name = arguments.get("sheet")
            sheets = document.getSheets()
            if isinstance(sheet_name, str) and sheet_name:
                if not sheets.hasByName(sheet_name):
                    raise IntentObservationError(
                        f"Calc sheet does not exist: {sheet_name}"
                    )
                sheet = sheets.getByName(sheet_name)
            else:
                sheet = sheets.getByIndex(0)
            page = _property(sheet, "DrawPage")
            return {projection: _count(page)}
        if projection == "cells":
            return {projection: _calc_range_cell_values(document, arguments)}
        if projection not in {"cell.value", "value", "numeric_value"}:
            raise IntentObservationError(
                f"unsupported Calc-document projection: {projection}"
            )
        return {projection: _calc_numeric_value(
            _calc_cell_from_arguments(document, arguments)
        )}
    if observer == "inspect_database_range":
        if projection != "auto_filter_enabled":
            raise IntentObservationError(
                f"unsupported database-range projection: {projection}"
            )
        table_index = int(arguments.get("table_index", 0))
        if table_index < 0:
            raise IntentObservationError(
                "database-range table index must be non-negative"
            )
        unnamed_ranges = _property(document, "UnnamedDatabaseRanges")
        get_by_table = getattr(unnamed_ranges, "getByTable", None)
        if not callable(get_by_table):
            raise IntentObservationError(
                "Calc unnamed database ranges expose no getByTable"
            )
        database_range = get_by_table(table_index)
        return {projection: bool(_property(database_range, "AutoFilter"))}
    if observer in {"inspect_cell", "parse_cell_hyperlinks"}:
        cell = _calc_cell_from_arguments(document, arguments)
        if observer == "inspect_cell" and projection == "text":
            return {projection: str(cell.getString())}
        if observer == "inspect_cell" and projection == "formula":
            return {projection: str(cell.getFormula())}
        if observer == "inspect_cell" and projection == "property_value":
            property_name = arguments.get("property")
            if not isinstance(property_name, str) or not property_name:
                raise IntentObservationError("Calc cell property name is missing")
            value = _property(cell, property_name)
            if isinstance(value, (bool, int, float, str)):
                return {projection: value}
            return {projection: _uno_enum_tail(value)}
        fields = cell.getTextFields()
        if projection in {"count", "text_field_count"}:
            return {projection: _count(fields)}
        if projection == "url":
            index = int(
                arguments.get("index", arguments.get("text_field_index", 0))
            )
            if index < 0 or index >= _count(fields):
                raise IntentObservationError(
                    f"Calc hyperlink index {index} does not exist"
                )
            return {projection: str(_property(_item(fields, index), "URL"))}
        raise IntentObservationError(
            f"unsupported Calc hyperlink projection: {observer}.{projection}"
        )
    if observer in {"inspect_external_links", "inspect_dde_link_editor"}:
        links = _property(document, "DDELinks")
        count = _count(links)
        if observer == "inspect_external_links":
            if projection != "count":
                raise IntentObservationError(
                    f"unsupported external-link projection: {projection}"
                )
            return {projection: count}
        if projection not in {"application", "file", "category"}:
            raise IntentObservationError(
                f"unsupported DDE-link projection: {projection}"
            )
        if count == 0:
            return {projection: ""}
        link = _item(links, 0)
        getter = {
            "application": "getApplication",
            "file": "getTopic",
            "category": "getItem",
        }[projection]
        method = getattr(link, getter, None)
        if not callable(method):
            raise IntentObservationError(
                f"DDE link exposes no public {getter} method"
            )
        return {projection: str(method())}
    if observer == "inspect_spreadsheet":
        if projection == "active_sheet_index":
            sheets = document.getSheets()
            controller = _current_controller(document)
            get_active = getattr(controller, "getActiveSheet", None)
            active = get_active() if callable(get_active) else controller.ActiveSheet
            active_name = active.getName()
            names = list(sheets.getElementNames())
            return {projection: names.index(active_name)}
        if projection != "background_color":
            raise IntentObservationError(
                f"unsupported spreadsheet inspection projection: {projection}"
            )
        sheet_index = int(arguments.get("sheet_index", 0))
        cell_name = str(arguments.get("cell", ""))
        if sheet_index < 0 or not cell_name:
            raise IntentObservationError("spreadsheet inspection target is incomplete")
        cell = document.getSheets().getByIndex(sheet_index).getCellRangeByName(
            cell_name
        )
        return {projection: int(_property(cell, "CellBackColor"))}
    if observer == "spreadsheet_cell_format":
        cell = _calc_cell_from_arguments(document, arguments)
        if projection == "horizontal_alignment":
            raw = _uno_enum_tail(_property(cell, "HoriJustify"))
            return {
                projection: {
                    "0": "Standard",
                    "1": "Left",
                    "2": "Center",
                    "3": "Right",
                    "4": "Block",
                    "5": "Repeat",
                }.get(raw, raw.title())
            }
        if projection == "vertical_alignment":
            raw = _uno_enum_tail(_property(cell, "VertJustify"))
            return {
                projection: {
                    "0": "Standard",
                    "1": "Top",
                    "2": "Center",
                    "3": "Bottom",
                }.get(raw, raw.title())
            }
        if projection == "indent_matches_applied_value":
            return {projection: int(_property(cell, "ParaIndent")) > 0}
        if projection == "vertically_stacked":
            return {projection: _uno_enum_tail(_property(cell, "Orientation")) == "STACKED"}
        if projection == "wrap_text":
            return {projection: bool(_property(cell, "IsTextWrapped"))}
        if projection == "hyphenation":
            return {projection: bool(_property(cell, "ParaIsHyphenation"))}
        if projection == "text_direction":
            mode = _uno_enum_tail(_property(cell, "WritingMode"))
            return {
                projection: (
                    "Left-to-right (LTR)"
                    if mode in {"LR_TB", "0"}
                    else mode
                )
            }
        if projection == "forbidden_character_rules_enabled":
            return {projection: bool(_property(cell, "ParaIsForbiddenRules"))}
        raise IntentObservationError(
            f"unsupported spreadsheet-cell-format projection: {projection}"
        )
    if observer == "get_active_sheet":
        if projection != "index":
            raise IntentObservationError(
                f"unsupported active-sheet projection: {projection}"
            )
        sheets = document.getSheets()
        controller = _current_controller(document)
        get_active = getattr(controller, "getActiveSheet", None)
        active = get_active() if callable(get_active) else controller.ActiveSheet
        return {projection: list(sheets.getElementNames()).index(active.getName())}
    if observer in {"parse_cells", "parse_sheet_cell", "inspect_cell_format"}:
        sheet_index = int(arguments.get("sheet_index", 0))
        cell_name = str(arguments.get("cell", ""))
        if sheet_index < 0 or not cell_name:
            raise IntentObservationError("Calc cell observer target is incomplete")
        cell = document.getSheets().getByIndex(sheet_index).getCellRangeByName(
            cell_name
        )
        if observer == "parse_cells" and projection in {"text", "numeric_value"}:
            return {
                projection: (
                    str(cell.getString())
                    if projection == "text"
                    else _calc_numeric_value(cell)
                )
            }
        if observer == "parse_sheet_cell" and projection == "numeric_value":
            value = float(cell.getValue())
            return {projection: int(value) if value.is_integer() else value}
        if observer == "inspect_cell_format" and projection == "font_style":
            weight = float(_property(cell, "CharWeight"))
            posture = _uno_enum_tail(_property(cell, "CharPosture"))
            if weight >= 150:
                style = "Bold"
            elif posture not in {"NONE", "0", "FONT_SLANT_NONE"}:
                style = "Italic"
            else:
                style = "Regular"
            return {projection: style}
        if observer == "inspect_cell_format" and projection == "outer_line_width":
            edge = str(arguments.get("edge", "")).lower()
            property_name = {
                "top": "TopBorder",
                "bottom": "BottomBorder",
                "left": "LeftBorder",
                "right": "RightBorder",
            }.get(edge)
            if property_name is None:
                raise IntentObservationError("Calc border edge is invalid")
            line = _property(cell, property_name)
            return {projection: int(_property(line, "OuterLineWidth"))}
        if observer == "inspect_cell_format" and projection == "rotation_degrees":
            return {projection: int(round(int(_property(cell, "RotateAngle")) / 100))}
        if observer == "inspect_cell_format" and projection == "format_code":
            return {projection: _calc_number_format_state(document, cell)["format_code"]}
        if observer == "inspect_cell_format" and projection in {
            "selected",
            "selected_value",
            "display_text",
        }:
            section = str(arguments.get("section", ""))
            option = str(arguments.get("option", arguments.get("property", "")))
            effect = str(arguments.get("effect", ""))
            script = str(arguments.get("script", ""))
            if section == "Cell protection":
                protection = _property(cell, "CellProtection")
                value = {
                    "hide_formula": bool(_property(protection, "IsFormulaHidden")),
                    "hide_all": bool(_property(protection, "IsHidden")),
                    "hide_when_printing": bool(_property(protection, "IsPrintHidden")),
                }.get(option)
                if value is None:
                    raise IntentObservationError("Calc protection option is invalid")
                return {projection: value}
            if effect:
                if effect == "relief":
                    value = {"EMBOSSED": "Embossed", "ENGRAVED": "Engraved"}.get(
                        _uno_enum_tail(_property(cell, "CharRelief")), "None"
                    )
                elif effect in {"overline", "strikeout", "underline"}:
                    property_name = {
                        "overline": "CharOverline",
                        "strikeout": "CharStrikeout",
                        "underline": "CharUnderline",
                    }[effect]
                    value = {
                        "SINGLE": "Single",
                        "1": "Single",
                    }.get(_uno_enum_tail(_property(cell, property_name)), "None")
                elif effect in {"emphasis", "emphasis_position"}:
                    emphasis = int(_property(cell, "CharEmphasis"))
                    value = (
                        "Dot"
                        if effect == "emphasis" and emphasis in {1, 11}
                        else (
                            "Below text"
                            if effect == "emphasis_position" and emphasis == 11
                            else "None"
                        )
                    )
                else:
                    raise IntentObservationError("Calc font effect is invalid")
                return {projection: value}
            if script:
                suffix = {
                    "western": "",
                    "east_asian": "Asian",
                    "complex_text": "Complex",
                }.get(script)
                if suffix is None:
                    raise IntentObservationError("Calc font script is invalid")
                if option == "size":
                    size = float(_property(cell, "CharHeight" + suffix))
                    return {projection: f"{size:g} pt"}
                if option == "language":
                    return {
                        projection: _calc_script_locale_value(
                            _property(cell, "CharLocale" + suffix)
                        )
                    }
                raise IntentObservationError("Calc script-font property is invalid")
            number_state = _calc_number_format_state(document, cell)
            if option in number_state:
                return {projection: number_state[option]}
        raise IntentObservationError(
            f"unsupported Calc cell observer projection: {observer}.{projection}"
        )
    if observer in {
        "calc_cell",
        "inspect_spreadsheet_cell",
        "observe_calc_cell",
        "read_cell",
        "parse_spreadsheet_cell",
        "parse_spreadsheet_cells",
        "spreadsheet_document",
    }:
        if (
            observer == "parse_spreadsheet_cells"
            and projection == "numeric_arithmetic_sequence"
        ):
            return {
                projection: _calc_numeric_arithmetic_sequence(document, arguments)
            }
        cell = _calc_cell_from_arguments(document, arguments)
        if projection in {"numeric_value", "value"}:
            return {projection: _calc_numeric_value(cell)}
        if projection == "background_color":
            return {projection: int(_property(cell, "CellBackColor"))}
        if projection == "rounded_numeric_value":
            return {
                projection: _calc_rounded_numeric_value(
                    cell, arguments, projection
                )
            }
        if projection == "formula":
            return {projection: str(cell.getFormula())}
        if projection in {"string", "string_value", "text", "display_text"}:
            return {projection: str(cell.getString())}
        if projection in {"has_nonempty_text", "has_text"}:
            return {projection: bool(str(cell.getString()))}
        raise IntentObservationError(
            f"unsupported Calc cell observer projection: {observer}.{projection}"
        )
    if observer in {
        "calc_row_visibility",
        "inspect_row",
        "inspect_row_visibility",
        "inspect_sheet_row",
        "inspect_spreadsheet_row",
        "inspect_spreadsheet_rows",
        "observe_calc_row",
        "spreadsheet_row_state",
        "spreadsheet_rows",
    }:
        sheet_index = int(arguments.get("sheet_index", 0))
        indices = arguments.get(
            "row_indices_zero_based", arguments.get("row_indices")
        )
        if indices is None:
            indices = [int(arguments.get("row_index", -1))]
        if not isinstance(indices, list) or not indices:
            raise IntentObservationError("Calc row observer target is incomplete")
        row_indices = [int(index) for index in indices]
        if sheet_index < 0 or any(index < 0 for index in row_indices):
            raise IntentObservationError("Calc row indices must be non-negative")
        rows = document.getSheets().getByIndex(sheet_index).getRows()
        hidden = [
            not bool(_property(rows.getByIndex(index), "IsVisible"))
            for index in row_indices
        ]
        if projection in {"all_hidden", "all_rows_hidden"}:
            return {projection: all(hidden)}
        if projection == "all_visible":
            return {projection: all(not value for value in hidden)}
        if len(hidden) != 1:
            raise IntentObservationError(
                f"Calc row projection {projection} requires one row"
            )
        if projection == "hidden":
            return {projection: hidden[0]}
        if projection == "visible":
            return {projection: not hidden[0]}
        raise IntentObservationError(
            f"unsupported Calc row projection: {observer}.{projection}"
        )
    if observer == "inspect_navigator":
        category = str(arguments.get("category", ""))
        if category == "comments" and projection == "item_count":
            count = 0
            sheets = document.getSheets()
            for index in range(sheets.getCount()):
                count += int(sheets.getByIndex(index).getAnnotations().getCount())
            return {projection: count}
        raise IntentObservationError(
            f"unsupported Navigator projection: {category}.{projection}"
        )
    if observer == "inspect_row_height":
        if projection not in {"formatted_height", "uses_default_height"}:
            raise IntentObservationError(
                f"unsupported row-height projection: {projection}"
            )
        row_number = int(arguments.get("row", 1))
        if row_number < 1:
            raise IntentObservationError("row number must be one-based and positive")
        controller = _current_controller(document)
        get_active = getattr(controller, "getActiveSheet", None)
        sheet = get_active() if callable(get_active) else controller.ActiveSheet
        row = sheet.getRows().getByIndex(row_number - 1)
        if projection == "uses_default_height":
            return {projection: str(bool(_property(row, "OptimalHeight"))).lower()}
        height = int(_property(row, "Height"))
        return {projection: f"{height / 1000:.2f} cm"}
    if observer == "spreadsheet_column":
        if projection != "formatted_width":
            raise IntentObservationError(
                f"unsupported spreadsheet-column projection: {projection}"
            )
        column_name = str(arguments.get("column", ""))
        if not re.fullmatch(r"[A-Za-z]+", column_name):
            raise IntentObservationError("column must be an A1 column label")
        controller = _current_controller(document)
        get_active = getattr(controller, "getActiveSheet", None)
        sheet = get_active() if callable(get_active) else controller.ActiveSheet
        address = sheet.getCellRangeByName(f"{column_name.upper()}1").getCellAddress()
        width = int(_property(sheet.getColumns().getByIndex(address.Column), "Width"))
        return {projection: f"{width / 1000:.2f} cm"}
    if observer in {"spreadsheet_cell_comment", "parse_cell_annotations"}:
        if projection not in {"text", "annotation_text"}:
            raise IntentObservationError(
                f"unsupported Calc annotation projection: {projection}"
            )
        if observer == "spreadsheet_cell_comment":
            sheet_index = int(arguments.get("sheet_index", 0))
            cell = document.getSheets().getByIndex(sheet_index).getCellRangeByName(
                str(arguments.get("cell", ""))
            )
        else:
            table = str(arguments.get("table", "sheet_index_0"))
            match = re.fullmatch(r"sheet_index_(\d+)", table)
            if match is None:
                raise IntentObservationError("annotation table identity is unsupported")
            sheet = document.getSheets().getByIndex(int(match.group(1)))
            cell = sheet.getCellByPosition(
                int(arguments.get("column", 0)), int(arguments.get("row", 0))
            )
        annotation = cell.getAnnotation()
        text = str(annotation.getString())
        return {projection: text if text else None}
    if observer == "format_cells_dialog":
        binding = {
            "selected_category": ("categorylb", "SelectEntryText"),
            "decimal_places_text": ("decimalsed", "Text"),
            "decimal_places_enabled": ("decimalsed", "Enabled"),
            "leading_zeroes_text": ("leadzerosed", "Text"),
            "format_code_text": ("formatted", "Text"),
        }.get(projection)
        if binding is None:
            raise IntentObservationError(
                f"unsupported format-cells projection: {projection}"
            )
        control_id, state_key = binding
        state = _optional_ui_state(frame, control_id)
        if state is None:
            return {"exists": False, projection: None}
        return {"exists": True, projection: str(state[state_key])}

    if observer == "slideshow_settings":
        presentation = document.getPresentation()
        setting = str(arguments.get("setting", ""))
        if setting == "start_from_slide" and projection == "checked":
            value: Any = not bool(_property(presentation, "IsShowAll"))
        elif setting == "starting_slide" and projection == "selected_entry_text":
            first_page = str(_property(presentation, "FirstPage"))
            pages = _collection_attribute(document, "DrawPages")
            value = first_page
            for index in range(_count(pages)):
                page = _item(pages, index)
                get_name = getattr(page, "getName", None)
                name = get_name() if callable(get_name) else getattr(page, "Name", "")
                if str(name) == first_page:
                    value = f"Slide {index + 1}"
                    break
        elif projection == "selected":
            property_name = {
                "manual_slide_advance": "IsAutomatic",
                "pointer_visible": "IsMouseVisible",
                "pointer_as_pen": "UsePen",
                "animations_allowed": "AllowAnimations",
                "change_slides_by_click": "IsTransitionOnClick",
            }.get(setting)
            if property_name is None:
                raise IntentObservationError(
                    f"unsupported slideshow setting: {setting}"
                )
            value = bool(_property(presentation, property_name))
        else:
            raise IntentObservationError(
                f"unsupported slideshow setting projection: {setting}.{projection}"
            )
        if isinstance(value, bool):
            value = str(value).lower()
        return {projection: value}
    if observer in {"inspect_custom_show_editor", "inspect_custom_show_dialog"}:
        shows = document.getCustomPresentations()
        names = list(shows.getElementNames())
        if observer == "inspect_custom_show_dialog":
            if projection != "children_count":
                raise IntentObservationError(
                    f"unsupported custom-show-dialog projection: {projection}"
                )
            return {"children_count": str(len(names))}
        if projection == "text":
            return {"text": names[0] if names else None}
        if projection == "children_count":
            count = shows.getByName(names[0]).getCount() if names else 0
            return {"children_count": str(count)}
        raise IntentObservationError(
            f"unsupported custom-show-editor projection: {projection}"
        )
    if observer in {"inspect_slide_shape", "inspect_shape_properties"}:
        page = _presentation_page(document, arguments)
        index = int(arguments.get("shape_index", arguments.get("shape", 0)))
        if index < 0 or index >= _count(page):
            return {"shape_index": index, "exists": False, projection: None}
        shape = _item(page, index)
        if projection in {"width", "height"}:
            target = _property(shape, "Size")
            property_name = projection.capitalize()
        elif projection in {"size.width", "size.height"}:
            target = _property(shape, "Size")
            property_name = projection.rsplit(".", 1)[-1].capitalize()
        else:
            raise IntentObservationError(
                f"unsupported presentation-shape projection: {projection}"
            )
        value = _property(target, property_name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise IntentObservationError("presentation shape size is not numeric")
        return {"shape_index": index, "exists": True, projection: value}
    if observer == "inspect_page_properties":
        page = _presentation_page(document, arguments)
        if projection.startswith("background."):
            background = _property(page, "Background")
            if background is None:
                return {"exists": False, projection: None}
            if projection == "background.fill_style":
                value: Any = _enum_name(
                    _property(background, "FillStyle"), "FillStyle"
                )
            elif projection == "background.fill_hatch_name":
                value = str(_property(background, "FillHatchName"))
            else:
                hatch_property = {
                    "background.fill_hatch.style": "Style",
                    "background.fill_hatch.color": "Color",
                    "background.fill_hatch.distance": "Distance",
                    "background.fill_hatch.angle": "Angle",
                }.get(projection)
                if hatch_property is None:
                    raise IntentObservationError(
                        f"unsupported page-background projection: {projection}"
                    )
                hatch = _property(background, "FillHatch")
                raw = _property(hatch, hatch_property)
                value = (
                    _enum_name(raw, hatch_property)
                    if hatch_property == "Style"
                    else int(raw)
                )
            return {"exists": True, projection: value}
        border_property = {
            "border_left": "BorderLeft",
            "border_right": "BorderRight",
            "border_top": "BorderTop",
            "border_bottom": "BorderBottom",
        }.get(projection)
        if border_property is None:
            raise IntentObservationError(
                f"unsupported page-properties projection: {projection}"
            )
        return {projection: int(_property(page, border_property))}
    if observer == "inspect_master_page_properties":
        if projection != "background_full_size":
            raise IntentObservationError(
                f"unsupported master-page projection: {projection}"
            )
        masters = _collection_attribute(document, "MasterPages")
        index = int(arguments.get("master_page_index", 0))
        if index < 0 or index >= _count(masters):
            return {"master_page_index": index, "exists": False, projection: None}
        master = _item(masters, index)
        return {
            "master_page_index": index,
            "exists": True,
            "background_full_size": bool(_property(master, "BackgroundFullSize")),
        }
    if observer == "presentation_view":
        if projection != "current_slide_number":
            raise IntentObservationError(
                f"unsupported presentation-view projection: {projection}"
            )
        page = _current_controller(document).getCurrentPage()
        number = getattr(page, "Number", None)
        if isinstance(number, bool) or not isinstance(number, int):
            raise IntentObservationError(
                "Impress current page has no numeric Number"
            )
        return {"current_slide_number": number}
    if observer == "inspect_presentation":
        supports_service = getattr(document, "supportsService", None)
        if not callable(supports_service) or not supports_service(
            "com.sun.star.presentation.PresentationDocument"
        ):
            raise IntentObservationError(
                "inspect_presentation requires an Impress document"
            )
        if projection == "current_slide":
            page = _current_controller(document).getCurrentPage()
            number = getattr(page, "Number", None)
            if isinstance(number, bool) or not isinstance(number, int):
                raise IntentObservationError(
                    "Impress current page has no numeric Number"
                )
            return {"current_slide": str(number)}
        if projection == "slide_count":
            return {"slide_count": _count(document.DrawPages)}
        raise IntentObservationError(
            f"unsupported presentation projection: {projection}"
        )
    if observer == "inspect_slide_background":
        page = _presentation_page(document, arguments)
        background = _property(page, "Background")
        if projection == "fill_gradient_name":
            try:
                return {
                    "exists": True,
                    projection: str(_property(background, "FillGradientName")),
                }
            except IntentObservationError:
                return {"exists": False, projection: None}
        gradient_properties = {
            "fill_gradient.style": ("Style", "scalar"),
            "fill_gradient.start_color_hex": ("StartColor", "hex"),
            "fill_gradient.angle": ("Angle", "integer"),
            "fill_gradient.border": ("Border", "integer"),
            "fill_gradient.x_offset": ("XOffset", "integer"),
            "fill_gradient.y_offset": ("YOffset", "integer"),
            "fill_gradient.start_intensity": ("StartIntensity", "integer"),
            "fill_gradient.end_intensity": ("EndIntensity", "integer"),
        }
        binding = gradient_properties.get(projection)
        if binding is None:
            raise IntentObservationError(
                f"unsupported slide-background projection: {projection}"
            )
        property_name, value_kind = binding
        try:
            gradient = _property(background, "FillGradient")
        except IntentObservationError:
            return {"exists": False, projection: None}
        value = _scalar(_property(gradient, property_name), property_name)
        if value_kind == "hex":
            if isinstance(value, bool) or not isinstance(value, int):
                raise IntentObservationError("gradient color is not an integer")
            value = hex(value)
        elif value_kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise IntentObservationError(
                    f"gradient property is not an integer: {property_name}"
                )
        return {"exists": True, projection: value}
    if observer == "presentation_document":
        if projection == "slide_count":
            return {"slide_count": _count(_collection_attribute(document, "DrawPages"))}
        if projection == "is_readonly":
            read_only = getattr(document, "isReadonly", None)
            if not callable(read_only):
                raise IntentObservationError(
                    "Impress document does not expose isReadonly()"
                )
            return {"is_readonly": bool(read_only())}
        if projection == "current_selection_implementation_name":
            selection = getattr(document, "CurrentSelection", None)
            if selection is None:
                controller = _current_controller(document)
                getter = getattr(controller, "getSelection", None)
                selection = getter() if callable(getter) else None
            get_name = getattr(selection, "getImplementationName", None)
            name = get_name() if callable(get_name) else None
            return {
                "exists": isinstance(name, str),
                "current_selection_implementation_name": (
                    name if isinstance(name, str) else None
                ),
            }
        page = _presentation_page(document, arguments)
        shape_index = int(arguments.get("shape_index", 0))
        if shape_index < 0:
            raise IntentObservationError(
                "presentation shape index must be non-negative"
            )
        if shape_index >= _count(page):
            return {
                "shape_index": shape_index,
                "exists": False,
                projection: None,
            }
        shape = _item(page, shape_index)
        if projection == "text":
            value = getattr(shape, "String", None)
            if not isinstance(value, str):
                text = getattr(shape, "Text", None)
                value = getattr(text, "String", None)
            if not isinstance(value, str):
                raise IntentObservationError(
                    "presentation shape has no public text string"
                )
            return {
                "shape_index": shape_index,
                "exists": True,
                "text": value,
            }
        if projection == "paragraph_numbering_levels":
            text = getattr(shape, "Text", None)
            create_enumeration = getattr(text, "createEnumeration", None)
            if not callable(create_enumeration):
                raise IntentObservationError(
                    "presentation shape has no paragraph enumeration"
                )
            enumeration = create_enumeration()
            levels = []
            while enumeration.hasMoreElements():
                paragraph = enumeration.nextElement()
                level = getattr(paragraph, "NumberingLevel", None)
                if level is not None and (
                    isinstance(level, bool) or not isinstance(level, int)
                ):
                    raise IntentObservationError(
                        "presentation paragraph NumberingLevel is neither null nor numeric"
                    )
                levels.append(level)
            return {
                "shape_index": shape_index,
                "exists": True,
                "paragraph_numbering_levels": levels,
            }
        bound_rect = _property(shape, "BoundRect")
        property_name = {
            "bound_rect.height": "Height",
            "bound_rect.width": "Width",
        }.get(projection)
        if property_name is None:
            raise IntentObservationError(
                f"unsupported presentation-document projection: {projection}"
            )
        value = _property(bound_rect, property_name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise IntentObservationError(
                f"presentation BoundRect.{property_name} is not an integer"
            )
        return {"shape_index": shape_index, "exists": True, projection: value}
    if observer == "parse_presentation":
        page = _presentation_page(
            document,
            {
                "slide_index": int(
                    arguments.get("slide", arguments.get("slide_index", 0))
                )
            },
        )
        shape_index = int(arguments.get("shape", arguments.get("shape_index", 0)))
        if projection == "count":
            collection = str(arguments.get("collection", "shapes"))
            if collection != "shapes":
                raise IntentObservationError(
                    f"unsupported presentation collection: {collection}"
                )
            return {"count": _count(page)}
        if shape_index < 0:
            raise IntentObservationError("presentation shape index must be non-negative")
        if shape_index >= _count(page):
            return {"shape_index": shape_index, "exists": False, projection: None}
        shape = _item(page, shape_index)
        if projection.startswith("bound_rect."):
            target = _property(shape, "BoundRect")
            property_name = {
                "bound_rect.height": "Height",
                "bound_rect.width": "Width",
            }.get(projection)
        elif projection.startswith("size."):
            target = _property(shape, "Size")
            property_name = {"size.height": "Height", "size.width": "Width"}.get(
                projection
            )
        elif projection.startswith("position."):
            target = _property(shape, "Position")
            property_name = {"position.x": "X", "position.y": "Y"}.get(projection)
        else:
            target = None
            property_name = None
        if target is None or property_name is None:
            raise IntentObservationError(
                f"unsupported parse-presentation projection: {projection}"
            )
        value = _property(target, property_name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise IntentObservationError(
                f"presentation geometry is not an integer: {projection}"
            )
        return {"shape_index": shape_index, "exists": True, projection: value}
    if observer == "master_elements_settings":
        if projection != "selected":
            raise IntentObservationError(
                f"unsupported master-elements projection: {projection}"
            )
        element = str(arguments.get("element", ""))
        control_id = {
            "footer": "footer",
            "date_time": "datetime",
            "page_number": "pagenumber",
        }.get(element)
        if control_id is None:
            raise IntentObservationError(
                f"unsupported master element identity: {element}"
            )
        return {"selected": str(_ui_state(frame, control_id)["Selected"])}
    if observer == "presentation_master_assignment":
        if projection != "selected_master_name":
            raise IntentObservationError(
                f"unsupported master-assignment projection: {projection}"
            )
        current_page = _current_controller(document).getCurrentPage()
        get_master = getattr(current_page, "getMasterPage", None)
        master = get_master() if callable(get_master) else current_page
        get_name = getattr(master, "getName", None)
        name = get_name() if callable(get_name) else getattr(master, "Name", None)
        if not isinstance(name, str):
            raise IntentObservationError("assigned Impress master page has no name")
        return {"selected_master_name": name}
    if observer == "slide_rename_dialog":
        if projection != "name":
            raise IntentObservationError(
                f"unsupported slide-rename projection: {projection}"
            )
        page = _current_controller(document).getCurrentPage()
        get_name = getattr(page, "getName", None)
        name = get_name() if callable(get_name) else getattr(page, "Name", None)
        if not isinstance(name, str):
            raise IntentObservationError("current Impress page has no public name")
        return {"name": name}
    if observer == "inspect_style_hierarchy":
        if projection != "name":
            raise IntentObservationError(
                f"unsupported style-hierarchy projection: {projection}"
            )
        group_index = int(arguments.get("group_index", 0))
        style_index = int(arguments.get("style_index", 0))
        if group_index != 0 or style_index < 0:
            raise IntentObservationError(
                "style hierarchy requires group_index=0 and non-negative style_index"
            )
        get_families = getattr(document, "getStyleFamilies", None)
        families = (
            get_families()
            if callable(get_families)
            else getattr(document, "StyleFamilies", None)
        )
        get_family_names = getattr(families, "getElementNames", None)
        if not callable(get_family_names):
            raise IntentObservationError(
                "Impress document has no public style families"
            )
        graphic_families = [
            name
            for name in get_family_names()
            if "graphic" in str(name).casefold()
        ]
        if len(graphic_families) != 1:
            raise IntentObservationError(
                "Impress graphic style family is not unambiguous"
            )
        family = families.getByName(graphic_families[0])
        candidates = []
        for style_name in family.getElementNames():
            style = family.getByName(style_name)
            is_user_defined = getattr(style, "isUserDefined", None)
            if not callable(is_user_defined) or not bool(is_user_defined()):
                continue
            display_name = getattr(style, "DisplayName", None)
            if not isinstance(display_name, str) or not display_name:
                get_name = getattr(style, "getName", None)
                display_name = (
                    get_name() if callable(get_name) else str(style_name)
                )
            candidates.append(str(display_name))
        if style_index >= len(candidates):
            return {
                "group_index": group_index,
                "style_index": style_index,
                "exists": False,
                "name": None,
            }
        return {
            "group_index": group_index,
            "style_index": style_index,
            "exists": True,
            "name": candidates[style_index],
        }
    if observer == "inspect_document_links":
        links = _presentation_graphic_links(document)
        if not links:
            with tempfile.TemporaryDirectory(prefix="gui-impress-links-") as temp:
                snapshot = Path(temp) / "links.odp"
                export_gui_document_snapshot(frame, snapshot)
                links = _odp_external_image_links(snapshot)
        if projection == "link_count":
            return {"link_count": len(links)}
        if projection == "target_path":
            index = int(arguments.get("link_index", 0))
            if index < 0 or index >= len(links):
                return {"link_index": index, "exists": False, "target_path": None}
            return {"link_index": index, "exists": True, "target_path": links[index]}
        raise IntentObservationError(
            f"unsupported document-links projection: {projection}"
        )
    if observer == "inspect_document_properties":
        if projection != "is_readonly":
            raise IntentObservationError(
                f"unsupported document-properties projection: {projection}"
            )
        read_only = getattr(document, "isReadonly", None)
        if not callable(read_only):
            raise IntentObservationError("document does not expose isReadonly()")
        return {"is_readonly": bool(read_only())}

    if observer == "inspect_field_dialog":
        if projection == "selected_text":
            semantic_control = str(arguments.get("control", ""))
            control_id = {
                "field_type": "type-doc",
                "field_selection": "select-doc",
                "field_format": "format-doc",
            }.get(semantic_control)
            if control_id is None:
                raise IntentObservationError(
                    f"unsupported field-dialog control: {semantic_control}"
                )
            return {"selected_text": str(_ui_state(frame, control_id)["SelectEntryText"])}
        control_id, state_key = {
            "selected_field_type": ("type-var", "SelectEntryText"),
            "selected_number_format": ("numformat-var", "SelectEntryText"),
            "selected_reference": ("select-var", "SelectEntryText"),
            "field_value": ("value-var", "Text"),
            "field_name": ("name-var", "Text"),
        }.get(projection, (None, None))
        if control_id is None:
            raise IntentObservationError(
                f"unsupported field-dialog projection: {projection}"
            )
        return {projection: str(_ui_state(frame, control_id)[state_key])}
    if observer == "get_state_as_dict":
        control_id = str(arguments.get("control_id", ""))
        if control_id not in {"colsnf", "spacing1mf", "autowidth"}:
            raise IntentObservationError(
                "generic UI-state observer requires a supported column control"
            )
        state = _optional_ui_state(frame, control_id)
        if state is not None:
            return {projection: str(state[projection])}
        active_document = _document_from_frame(frame)
        view_cursor = _current_controller(active_document).getViewCursor()
        style = active_document.StyleFamilies.getByName("PageStyles").getByName(
            str(view_cursor.PageStyleName)
        )
        columns = style.TextColumns
        if control_id == "colsnf":
            value = str(int(columns.getColumnCount()))
        elif control_id == "spacing1mf":
            descriptors = list(columns.getColumns())
            if len(descriptors) < 2:
                value = "0.00 cm"
            else:
                relative_gap = int(descriptors[0].RightMargin) + int(
                    descriptors[1].LeftMargin
                )
                printable_width = (
                    int(style.Width)
                    - int(style.LeftMargin)
                    - int(style.RightMargin)
                )
                centimeters = (
                    relative_gap
                    * printable_width
                    / int(columns.getReferenceValue())
                    / 1000.0
                )
                value = f"{centimeters:.2f} cm"
        else:
            value = "true" if bool(columns.IsAutomatic) else "false"
        return {projection: value}
    if observer == "inspect_input_field_dialog":
        control_id = {"name_text": "name", "input_text": "text"}.get(projection)
        if control_id is None:
            raise IntentObservationError(
                f"unsupported input-field-dialog projection: {projection}"
            )
        return {projection: str(_ui_state(frame, control_id)["Text"])}
    if observer == "inspect_word_count_dialog":
        if projection != "selected_words":
            raise IntentObservationError(
                f"unsupported word-count-dialog projection: {projection}"
            )
        state = _optional_ui_state(frame, "selectwords")
        if state is None:
            return {
                "control_id": "selectwords",
                "exists": False,
                "selected_words": None,
            }
        return {"selected_words": str(state["Text"])}
    if observer in {"word_count_dialog", "document_statistics"}:
        canonical = {
            "selection.word_count": "selection.words",
            "document.word_count": "document.words",
            "selection.character_count_including_spaces": (
                "selection.characters_including_spaces"
            ),
            "document.character_count_including_spaces": (
                "document.characters_including_spaces"
            ),
            "selection.character_count_excluding_spaces": (
                "selection.characters_excluding_spaces"
            ),
            "document.character_count_excluding_spaces": (
                "document.characters_excluding_spaces"
            ),
            "selection.cjk_character_count": "selection.cjk_characters",
            "document.cjk_character_count": "document.cjk_characters",
        }.get(projection, projection)
        control_id = {
            "selection.words": "selectwords",
            "document.words": "docwords",
            "selection.characters_including_spaces": "selectchars",
            "document.characters_including_spaces": "docchars",
            "selection.characters_excluding_spaces": "selectcharsnospaces",
            "document.characters_excluding_spaces": "doccharsnospaces",
            "selection.cjk_characters": "selectcjkchars",
            "document.cjk_characters": "doccjkchars",
        }.get(canonical)
        if control_id is None:
            raise IntentObservationError("word-count projection is invalid")
        state = _optional_ui_state(frame, control_id)
        if state is not None:
            return {projection: str(state["Text"])}
        active_document = _document_from_frame(frame)
        controller = _current_controller(active_document)
        selection = controller.getSelection()
        count = getattr(selection, "getCount", None)
        if callable(count):
            selected_text = "".join(
                str(getattr(selection.getByIndex(index), "String", ""))
                for index in range(int(count()))
            )
        else:
            selected_text = str(getattr(selection, "String", ""))
        scope, _, metric = canonical.partition(".")
        text_value = (
            selected_text
            if scope == "selection"
            else str(active_document.Text.String)
        )
        statistics = (
            {
                str(item.Name): int(item.Value)
                for item in active_document.DocumentProperties.DocumentStatistics
            }
            if scope == "document"
            else {}
        )
        statistic_name = {
            "words": "WordCount",
            "characters_including_spaces": "CharacterCount",
            "characters_excluding_spaces": "NonWhitespaceCharacterCount",
        }.get(metric)
        if statistic_name is not None and statistic_name in statistics:
            value = statistics[statistic_name]
        elif metric == "words":
            value = len(re.findall(r"[^\W_]+", text_value, re.UNICODE))
        elif metric == "characters_including_spaces":
            value = len(text_value)
        elif metric == "characters_excluding_spaces":
            value = sum(not character.isspace() for character in text_value)
        elif metric == "cjk_characters":
            value = sum(
                "\u3400" <= character <= "\u9fff"
                or "\uf900" <= character <= "\ufaff"
                for character in text_value
            )
        else:
            raise IntentObservationError("word-count metric is invalid")
        return {projection: str(value)}
    if observer == "inspect_content_control_properties_dialog":
        if projection != "text":
            raise IntentObservationError(
                f"unsupported content-control-dialog projection: {projection}"
            )
        field = str(arguments.get("field", ""))
        control_id = {
            "alias": "aliasentry",
            "tag": "tagentry",
            "tab_index": "tabindexspinbutton",
        }.get(field)
        if control_id is None:
            raise IntentObservationError(
                f"unsupported content-control-dialog field: {field}"
            )
        return {"text": str(_ui_state(frame, control_id)["Text"])}
    if observer in {"auto_redaction_targets", "parse_auto_redaction_targets"}:
        targets = _ui_control(frame, "targets")
        children = list(targets.getChildren())
        if projection == "count":
            return {"count": len(children)}
        index = int(arguments.get("index", 0))
        if index < 0:
            raise IntentObservationError(
                "auto-redaction target index must be non-negative"
            )
        if index >= len(children):
            return {"index": index, "exists": False, projection: None}
        state = _ui_state(frame, "targets")
        del state
        try:
            from uitest.uihelper.common import get_state_as_dict
            target = targets.getChild(index)
            values = re.split(r"\t+", str(get_state_as_dict(target)["Text"]))
        except Exception as error:
            raise IntentObservationError(
                f"auto-redaction target {index} is unreadable"
            ) from error
        value_index = {"name": 0, "content": 2}.get(projection)
        if value_index is None or value_index >= len(values):
            raise IntentObservationError(
                f"unsupported auto-redaction target projection: {projection}"
            )
        return {projection: values[value_index]}
    if observer == "auto_redaction_target_editor":
        if projection != "selected_entry_position" or arguments.get("field") != "type":
            raise IntentObservationError(
                f"unsupported auto-redaction editor projection: {projection}"
            )
        return {
            "selected_entry_position": int(_ui_state(frame, "type")["SelectEntryPos"])
        }
    if observer == "inspect_tracked_changes_dialog":
        changes = _ui_control(frame, "writerchanges")
        if projection == "top_level_change_count":
            return {projection: len(changes.getChildren())}
        state = _ui_state(frame, "writerchanges")
        state_key = {"children": "Children", "visible_count": "VisibleCount"}.get(projection)
        if state_key is None:
            raise IntentObservationError(
                f"unsupported tracked-changes-dialog projection: {projection}"
            )
        return {projection: int(state[state_key])}
    if observer == "chapter_numbering_dialog":
        if projection != "selected_entry_text" or arguments.get("setting") != "paragraph_style":
            raise IntentObservationError(
                f"unsupported chapter-numbering-dialog projection: {projection}"
            )
        return {projection: str(_ui_state(frame, "style")["SelectEntryText"])}
    if observer == "inspect_page_numbering_settings":
        if projection != "selected_format":
            raise IntentObservationError(
                f"unsupported page-numbering projection: {projection}"
            )
        return {projection: str(_ui_state(frame, "comboLayoutFormat")["SelectEntryText"])}
    if observer == "inspect_chart_data":
        if projection != "text":
            raise IntentObservationError(
                f"unsupported chart-data projection: {projection}"
            )
        field = str(arguments.get("field", ""))
        control_id = {
            "series_name": "entry0",
            "category_name": "entry1",
        }.get(field)
        if control_id is None:
            raise IntentObservationError(
                f"unsupported chart-data field: {field}"
            )
        state = _optional_ui_state(frame, control_id)
        if state is None:
            return {"control_id": control_id, "exists": False, "text": None}
        return {"text": str(state["Text"])}

    if observer == "spreadsheet_cell":
        if projection not in {
            "string",
            "text",
            "display_text",
            "formula",
            "has_text",
            "numeric_value",
            "value",
            "rounded_numeric_value",
        }:
            raise IntentObservationError(
                f"unsupported spreadsheet-cell projection: {projection}"
            )
        get_sheets = getattr(document, "getSheets", None)
        if not callable(get_sheets):
            result = {"exists": False, projection: None}
            if "cell" not in arguments:
                result.update(
                    {
                        "sheet": int(arguments.get("sheet", 0)),
                        "column": int(arguments.get("column", 0)),
                        "row": int(arguments.get("row", 0)),
                    }
                )
            return result
        try:
            cell = _calc_cell_from_arguments(document, arguments)
            if projection == "has_text":
                value = bool(str(cell.getString()))
            elif projection in {"string", "text", "display_text"}:
                value = str(cell.getString())
            elif projection == "formula":
                value = str(cell.getFormula())
            elif projection in {"numeric_value", "value"}:
                value = _calc_numeric_value(cell)
            else:
                value = _calc_rounded_numeric_value(
                    cell, arguments, projection
                )
        except Exception as error:
            raise IntentObservationError(
                "active component does not expose the requested Calc cell"
            ) from error
        result = {
            projection: (
                str(value)
                if projection in {"string", "text", "display_text", "formula"}
                else value
            )
        }
        if "cell" not in arguments:
            result.update(
                {
                    "sheet": int(arguments.get("sheet", 0)),
                    "column": int(arguments.get("column", 0)),
                    "row": int(arguments.get("row", 0)),
                }
            )
        return result

    if observer == "inspect_table_properties":
        table_index = int(arguments.get("table_index", 0))
        tables = document.getTextTables()
        names = list(tables.getElementNames())
        if table_index < 0 or table_index >= len(names):
            return {"table_index": table_index, "exists": False, projection: None}
        table = tables.getByName(names[table_index])
        if projection == "page_break_enabled":
            break_type = _property(table, "BreakType")
            break_name = str(getattr(break_type, "value", break_type))
            page_style = str(_property(table, "PageDescName") or "")
            return {projection: break_name not in {"", "NONE"} or bool(page_style)}
        if projection == "page_style_enabled":
            return {projection: bool(str(_property(table, "PageDescName") or ""))}
        if projection in {
            "background.color.red",
            "background.color.green",
            "background.color.blue",
        }:
            get_names = getattr(table, "getCellNames", None)
            names = list(get_names()) if callable(get_names) else ["A1"]
            if not names:
                raise IntentObservationError("table has no background-color cell")
            color = int(_property(table.getCellByName(names[0]), "BackColor")) & 0xFFFFFF
            shift = {
                "background.color.red": 16,
                "background.color.green": 8,
                "background.color.blue": 0,
            }[projection]
            return {projection: str((color >> shift) & 0xFF)}
        if projection == "name":
            getter = getattr(table, "getName", None)
            return {
                "name": str(
                    getter() if callable(getter) else _property(table, "Name")
                )
            }
        if projection == "alignment.free.checked":
            orientation = int(_property(table, "HoriOrient"))
            return {projection: "true" if orientation == 0 else "false"}
        if projection == "borders.merge_adjacent_line_styles.selected":
            return {
                projection: (
                    "true"
                    if bool(_property(table, "CollapsingBorders"))
                    else "false"
                )
            }
        if projection.startswith("text_flow."):
            break_type = _property(table, "BreakType")
            break_name = str(getattr(break_type, "value", break_type))
            cell_names = list(table.getCellNames())
            if not cell_names:
                raise IntentObservationError("table has no text-flow cell")
            cell = table.getCellByName(cell_names[0])
            value = {
                "text_flow.break.selected": (
                    "true" if break_name != "NONE" else "false"
                ),
                "text_flow.break.column.checked": (
                    "true" if break_name.startswith("COLUMN_") else "false"
                ),
                "text_flow.keep_with_next.selected": (
                    "true"
                    if bool(_property(table, "KeepTogether"))
                    else "false"
                ),
                "text_flow.repeat_heading.selected": (
                    "true"
                    if bool(_property(table, "RepeatHeadline"))
                    else "false"
                ),
                "text_flow.text_orientation": (
                    "Vertical (bottom to top)"
                    if int(_property(cell, "WritingMode")) == 5
                    else str(int(_property(cell, "WritingMode")))
                ),
                "text_flow.vertical_alignment": (
                    "Bottom"
                    if int(_property(cell, "VertOrient")) == 3
                    else str(int(_property(cell, "VertOrient")))
                ),
            }.get(projection)
            if value is None:
                raise IntentObservationError(
                    "table text-flow projection is invalid"
                )
            return {projection: value}
        property_name = {
            "width": "Width",
            "spacing.left": "LeftMargin",
            "spacing.right": "RightMargin",
            "spacing.above": "TopMargin",
            "spacing.below": "BottomMargin",
        }.get(projection)
        if property_name is not None:
            value = int(_property(table, property_name)) / 1000.0
            return {projection: f"{value:.2f} cm"}
        raise IntentObservationError(
            f"unsupported table-properties projection: {projection}"
        )
    if observer == "parse_tables":
        if callable(getattr(document, "getSheets", None)) and not callable(
            getattr(document, "getTextTables", None)
        ):
            if projection == "rounded_numeric_value":
                cell = _calc_cell_from_arguments(document, arguments)
                return {
                    projection: _calc_rounded_numeric_value(
                        cell, arguments, projection
                    )
                }
            if projection != "cells":
                raise IntentObservationError(
                    f"unsupported Calc table projection: {projection}"
                )
            return {projection: _calc_table_cells(document, arguments)}
        cell_names = arguments.get("cell_names", [])
        if not isinstance(cell_names, list) or not all(
            isinstance(name, str) and name for name in cell_names
        ):
            raise IntentObservationError(
                "parse_tables cell_names must be a list of non-empty strings"
            )
        table_index = int(arguments.get("table_index", 0))
        state = _live_table_state(document)
        if projection == "count":
            return {"count": state["count"]}
        if projection == "table":
            if table_index < 0:
                raise IntentObservationError(
                    "table index must be non-negative"
                )
            if table_index >= state["count"]:
                return _missing_index_state("table", table_index, projection)
            return _live_table_state(
                document,
                table_index=table_index,
                cell_names=cell_names,
            )
        if projection in {"rows.count", "columns.count"}:
            requested_index = int(
                arguments.get("table", arguments.get("table_index", 0))
            )
            if requested_index < 0 or requested_index >= state["count"]:
                if requested_index < 0:
                    raise IntentObservationError(
                        "table index must be non-negative"
                    )
                return _missing_index_state(
                    "table", requested_index, projection
                )
            dimension = projection.split(".", 1)[0]
            return {
                "table": requested_index,
                projection: int(state["tables"][requested_index][dimension]),
            }
        if projection == "cells":
            requested_index = int(
                arguments.get("table", arguments.get("table_index", 0))
            )
            if requested_index < 0:
                raise IntentObservationError("table index must be non-negative")
            if requested_index >= state["count"]:
                return _missing_index_state("table", requested_index, projection)
            requested_index, table = _table_object(document, arguments)
            return {"table": requested_index, "cells": _table_cells(table)}
        if projection == "name":
            requested_index = int(
                arguments.get("table", arguments.get("table_index", 0))
            )
            if requested_index < 0:
                raise IntentObservationError("table index must be non-negative")
            if requested_index >= state["count"]:
                return _missing_index_state("table", requested_index, projection)
            requested_index, table = _table_object(document, arguments)
            return {
                "table": requested_index,
                "name": str(_property(table, "Name")),
            }
        if projection == "background_color_hex":
            requested_index = int(
                arguments.get("table", arguments.get("table_index", 0))
            )
            if requested_index < 0:
                raise IntentObservationError("table index must be non-negative")
            if requested_index >= state["count"]:
                return _missing_index_state("table", requested_index, projection)
            requested_index, table = _table_object(document, arguments)
            cell_name = str(arguments.get("cell", ""))
            if not cell_name:
                raise IntentObservationError(
                    "table background-color observation requires cell"
                )
            color = int(_property(table.getCellByName(cell_name), "BackColor"))
            return {
                "table": requested_index,
                "cell": cell_name,
                "background_color_hex": f"{color & 0xFFFFFF:06X}",
            }
        raise IntentObservationError(
            f"unsupported table projection: {projection}"
        )
    if observer in {"writer_document_text", "parse_document_text"}:
        text = _text_value(document, arguments)
        if observer == "parse_document_text" and arguments.get(
            "line_ending_normalization"
        ) == "replace_crlf_with_lf":
            text = text.replace("\r\n", "\n")
        key = "normalized_text" if observer == "parse_document_text" else "text"
        return {key: text}
    if observer in {
        "get_document_text",
        "read_document_text",
    }:
        if projection not in {"full_text", "text"}:
            raise IntentObservationError(
                f"unsupported document-text projection: {projection}"
            )
        return {projection: _text_value(document, arguments)}
    if observer == "document_text":
        if projection != "substring":
            raise IntentObservationError(
                f"unsupported document-text projection: {projection}"
            )
        text = _text_value(document, arguments)
        start = int(arguments.get("start", arguments.get("start_offset", 0)))
        end = int(arguments.get("end", arguments.get("end_offset", len(text))))
        return {"substring": text[start:end]}
    if observer == "inspect_document" and projection == "text":
        text = "\n".join(_paragraph_texts_live(document))
        start = int(arguments.get("start", arguments.get("start_offset", 0)))
        end = int(arguments.get("end", arguments.get("end_offset", len(text))))
        return {"text": text[start:end]}
    if observer == "inspect_writer_document" and projection == "text":
        collection_name = str(arguments.get("collection", "")).lower()
        uno_collection = {
            "endnotes": "Endnotes",
            "footnotes": "Footnotes",
        }.get(collection_name)
        if uno_collection is None:
            raise IntentObservationError(
                "Writer note text requires collection=endnotes or footnotes"
            )
        notes = _collection_attribute(document, uno_collection)
        index = int(arguments.get("index", 0))
        if index < 0:
            raise IntentObservationError("Writer note index must be non-negative")
        if index >= _count(notes):
            return {
                "collection": collection_name,
                "index": index,
                "exists": False,
                "text": None,
            }
        return {
            "collection": collection_name,
            "index": index,
            "exists": True,
            "text": str(_property(_item(notes, index), "String")),
        }
    if observer in {
        "document_layout",
        "document_properties",
        "inspect_document_layout",
        "inspect_writer_document",
    }:
        if projection != "page_count":
            raise IntentObservationError(
                f"unsupported document-layout projection: {projection}"
            )
        return {"page_count": _page_count(document)}
    if observer == "inspect_document":
        if projection == "page_count":
            return {"page_count": _page_count(document)}
        if projection == "is_read_only":
            is_read_only = getattr(document, "isReadonly", None)
            value = (
                is_read_only()
                if callable(is_read_only)
                else getattr(document, "IsReadOnly", None)
            )
            if value is None:
                return {"exists": False, "is_read_only": None}
            return {"is_read_only": bool(value)}
        if projection == "is_modified":
            is_modified = getattr(document, "isModified", None)
            value = (
                is_modified()
                if callable(is_modified)
                else getattr(document, "Modified", None)
            )
            if value is None:
                raise IntentObservationError(
                    "active Writer document has no observable modified state"
                )
            return {"is_modified": bool(value)}
        raise IntentObservationError(
            f"unsupported inspect-document projection: {projection}"
        )
    if observer == "document_endnotes":
        if projection != "count":
            raise IntentObservationError(
                f"unsupported endnotes projection: {projection}"
            )
        return {"count": _count(document.Endnotes)}
    if observer in {"document_footnotes", "parse_footnotes"}:
        notes = _collection_attribute(document, "Footnotes")
        if projection in {"count", "has_elements"}:
            value = _count(notes)
            return {projection: value if projection == "count" else value > 0}
        if projection in {"text", "string"}:
            index = int(arguments.get("index", 0))
            if index < 0:
                raise IntentObservationError("footnote index must be non-negative")
            if index >= _count(notes):
                return {"index": index, "exists": False, projection: None}
            return {projection: str(_item(notes, index).String)}
        raise IntentObservationError(
            f"unsupported footnotes projection: {projection}"
        )
    if observer == "parse_writer_notes":
        note_type = str(arguments.get("note_type", "")).lower()
        collection_name = {
            "footnote": "Footnotes",
            "footnotes": "Footnotes",
            "endnote": "Endnotes",
            "endnotes": "Endnotes",
        }.get(note_type)
        if collection_name is None or projection != "count":
            raise IntentObservationError(
                f"unsupported Writer-note observation: {note_type}.{projection}"
            )
        return {"count": _count(_collection_attribute(document, collection_name))}
    if observer == "inspect_document_embedded_objects":
        if projection != "count":
            raise IntentObservationError(
                f"unsupported embedded-objects projection: {projection}"
            )
        objects = getattr(document, "EmbeddedObjects", None)
        if objects is None:
            getter = getattr(document, "getEmbeddedObjects", None)
            objects = getter() if callable(getter) else None
        if objects is None:
            raise IntentObservationError(
                "active Writer document has no embedded-objects collection"
            )
        return {"count": _count(objects)}
    if observer == "document_selection":
        selection = _selection(document, arguments)
        if projection == "text":
            text = getattr(selection, "String", None)
            if text is None:
                getter = getattr(selection, "getString", None)
                text = getter() if callable(getter) else None
            if text is None:
                raise IntentObservationError("selection has no observable text")
            return {"text": str(text)}
        if projection == "implementation_name":
            return {"implementation_name": _implementation_name(selection)}
        raise IntentObservationError(
            f"unsupported document-selection projection: {projection}"
        )
    if observer == "inspect_current_selection":
        selection = _selection(document, arguments)
        if projection == "text":
            return {"text": str(_property(selection, "String"))}
        if projection == "character.font_style":
            weight = float(_property(selection, "CharWeight"))
            return {projection: "Bold" if weight >= 150.0 else "Regular"}
        if projection == "character.font_size_display":
            size = float(_property(selection, "CharHeight"))
            formatted = str(int(size)) if size.is_integer() else f"{size:g}"
            return {projection: f"{formatted} pt"}
        boolean_property = {
            "paragraph.automatic_first_line_indent": "ParaIsAutoFirstLineIndent",
            "paragraph.contextual_spacing": "ParaContextMargin",
            "paragraph.register_alignment": "ParaRegisterModeActive",
        }.get(projection)
        if boolean_property is not None:
            return {
                projection: (
                    "true" if bool(_property(selection, boolean_property)) else "false"
                )
            }
        if projection == "paragraph.line_spacing_display":
            spacing = _property(selection, "ParaLineSpacing")
            mode = int(_property(spacing, "Mode"))
            height = int(_property(spacing, "Height"))
            return {
                projection: "Double" if mode == 0 and height == 200 else f"{mode}:{height}"
            }
        property_name = {
            "paragraph.left_margin": "ParaLeftMargin",
            "paragraph.right_margin": "ParaRightMargin",
            "paragraph.top_margin": "ParaTopMargin",
            "paragraph.bottom_margin": "ParaBottomMargin",
            "paragraph.first_line_indent": "ParaFirstLineIndent",
            "paragraph.left_margin_display": "ParaLeftMargin",
            "paragraph.right_margin_display": "ParaRightMargin",
            "paragraph.top_margin_display": "ParaTopMargin",
            "paragraph.bottom_margin_display": "ParaBottomMargin",
            "paragraph.first_line_indent_display": "ParaFirstLineIndent",
        }.get(projection)
        if property_name is None:
            raise IntentObservationError(
                f"unsupported current-selection projection: {projection}"
            )
        value = int(_property(selection, property_name))
        if projection.endswith("_display"):
            return {projection: f"{value / 2540.0:.2f}″"}
        return {projection: value}
    if observer == "inspect_paragraph_asian_typography_setting":
        if projection != "selected":
            raise IntentObservationError(
                f"unsupported Asian typography projection: {projection}"
            )
        property_name = {
            "forbidden_list": "ParaIsForbiddenRules",
            "hanging_punctuation": "ParaIsHangingPunctuation",
            "spacing_application": "ParaIsCharacterDistance",
        }.get(arguments.get("setting"))
        if property_name is None:
            raise IntentObservationError("Asian typography setting is invalid")
        selection = _selection(document, arguments)
        return {
            "selected": "true" if bool(_property(selection, property_name)) else "false"
        }
    if observer == "inspect_paragraph_format":
        if projection != "value":
            raise IntentObservationError(
                f"unsupported paragraph-format projection: {projection}"
            )
        property_name = arguments.get("property")
        selection = _selection(document, arguments)
        if property_name == "text_direction":
            return {"value": "Left-to-right (LTR)" if int(_property(selection, "WritingMode")) == 0 else "Right-to-left (RTL)"}
        if property_name == "vertical_alignment":
            return {"value": "Top" if int(_property(selection, "ParaVertAlignment")) == 2 else str(int(_property(selection, "ParaVertAlignment")))}
        if property_name == "justified_alignment_selected":
            return {"value": int(_property(selection, "ParaAdjust")) == 2}
        if property_name == "last_line_alignment":
            return {"value": "Justified" if int(_property(selection, "ParaLastLineAdjust")) == 2 else str(int(_property(selection, "ParaLastLineAdjust")))}
        if property_name == "single_word_expansion":
            return {"value": bool(_property(selection, "ParaExpandSingleWord"))}
        if property_name == "snap_to_text":
            return {"value": bool(_property(selection, "SnapToGrid"))}
        raise IntentObservationError("paragraph-format property is invalid")
    if observer == "inspect_paragraph_settings":
        selection = _selection(document, arguments)
        setting = arguments.get("setting")
        if setting == "outline_level":
            value: Any = f"Level {int(_property(selection, 'OutlineLevel'))}"
        elif setting == "numbering_style":
            programmatic = str(_property(selection, "NumberingStyleName"))
            value = {"Outline": "Heading Numbering", "List 1": "Bullet •"}.get(
                programmatic, programmatic
            )
        elif setting == "restart_paragraph_count":
            value = (
                "true"
                if bool(_property(selection, "ParaIsNumberingRestart"))
                else "false"
            )
        elif setting == "restart_paragraph_value":
            value = str(int(_property(selection, "NumberingStartValue")))
        else:
            raise IntentObservationError("paragraph numbering setting is invalid")
        return {projection: value}
    if observer == "inspect_paragraph_tab_settings":
        selection = _selection(document, arguments)
        stops = list(_property(selection, "ParaTabStops"))
        if not stops:
            return {projection: None}
        stop = stops[0]
        setting = arguments.get("setting")
        if projection == "selected":
            option = arguments.get("option")
            if setting == "alignment":
                alignment = _property(stop, "Alignment")
                alignment_name = str(getattr(alignment, "value", alignment)).upper()
                selected = alignment_name == {
                    "left": "LEFT",
                    "center": "CENTER",
                    "right": "RIGHT",
                    "decimal": "DECIMAL",
                }.get(option)
            elif setting == "leader_style":
                fill = _property(stop, "FillChar")
                selected = str(getattr(fill, "value", fill)) == {
                    "dots": ".",
                    "dash": "-",
                    "underscore": "_",
                    "custom_character": "p",
                }.get(option)
            else:
                raise IntentObservationError("tab-stop selected setting is invalid")
            return {"selected": bool(selected)}
        if projection == "value":
            property_name = {
                "decimal_character": "DecimalChar",
                "leader_character": "FillChar",
            }.get(setting)
            if property_name is None:
                raise IntentObservationError("tab-stop value setting is invalid")
            value = _property(stop, property_name)
            return {"value": str(getattr(value, "value", value))}
        if projection == "display_text" and setting == "position":
            return {"display_text": f"{int(_property(stop, 'Position')) / 1000.0:.2f} cm"}
        raise IntentObservationError("tab-stop observation is invalid")
    if observer in {"inspect_list_customization", "inspect_list_position"}:
        selection = _selection(document, arguments)
        rules = _property(selection, "NumberingRules")
        if rules is None:
            if observer == "inspect_list_customization":
                return {
                    projection: {
                        "number_format": "1, 2, 3, ...",
                        "start_at": "1",
                        "character_style": "None",
                        "prefix": "",
                        "suffix": ".",
                        "all_levels_same": "false",
                    }.get(projection)
                }
            return {projection: None}
        level_index = int(_property(selection, "NumberingLevel"))
        if not 0 <= level_index < _count(rules):
            level_index = 0
        level = _item(rules, level_index)
        values = {str(item.Name): item.Value for item in level}
        if projection == "number_format":
            value = {
                4: "1, 2, 3, ...",
                0: "A, B, C, ...",
                1: "a, b, c, ...",
            }.get(int(values["NumberingType"]))
        elif projection == "start_at":
            value = str(int(values["StartWith"]))
        elif projection == "character_style":
            programmatic_name = str(values.get("CharStyleName", ""))
            if not programmatic_name:
                value = "None"
            else:
                styles = _property(document, "StyleFamilies").getByName(
                    "CharacterStyles"
                )
                style = styles.getByName(programmatic_name)
                value = str(
                    getattr(style, "DisplayName", programmatic_name)
                )
        elif projection == "prefix":
            value = str(values.get("Prefix", ""))
        elif projection == "suffix":
            value = str(values.get("Suffix", ""))
        elif projection == "all_levels_same":
            value = (
                "true"
                if bool(_property(rules, "IsContinuousNumbering"))
                else "false"
            )
        elif projection == "aligned_at":
            value = (
                f"{(int(values['IndentAt']) + int(values['FirstLineIndent'])) / 100:.1f} mm"
            )
        elif projection == "at":
            value = f"{int(values['ListtabStopPosition']) / 100:.1f} mm"
        elif projection == "indent_at":
            value = f"{int(values['IndentAt']) / 100:.1f} mm"
        elif projection == "numbering_alignment":
            value = {3: "Left", 2: "Centered", 1: "Right"}.get(
                int(values["Adjust"])
            )
        else:
            raise IntentObservationError("list-rule projection is invalid")
        return {projection: value}
    if observer in {
        "observe_dropdown_items",
        "inspect_form_field_properties_dialog",
        "inspect_choice_list",
        "inspect_choice_list_item",
    }:
        fields = [
            field
            for field in _text_fields(document)
            if callable(getattr(field, "getFieldType", None))
            and str(field.getFieldType())
            == "vnd.oasis.opendocument.field.FORMDROPDOWN"
        ]
        if len(fields) != 1:
            raise IntentObservationError(
                "dropdown observation requires one unambiguous form field"
            )
        parameters = fields[0].getParameters()
        items = (
            [
                str(item)
                for item in parameters.getByName("Dropdown_ListEntry")
            ]
            if parameters.hasByName("Dropdown_ListEntry")
            else []
        )
        if projection in {"count", "item_count"}:
            value: Any = len(items)
            if observer == "inspect_choice_list":
                value = str(value)
        elif projection in {"text", "item_text"}:
            index = int(arguments.get("index", -1))
            value = items[index] if 0 <= index < len(items) else None
        else:
            raise IntentObservationError(
                "dropdown observer projection is invalid"
            )
        return {projection: value}
    if observer == "inspect_character_format":
        selection = _selection(document, arguments)
        if projection in {"font_size_display", "language_display"}:
            script = arguments.get("script")
            names = {
                "western": ("CharHeight", "CharLocale"),
                "east_asian": ("CharHeightAsian", "CharLocaleAsian"),
                "complex_text_layout": (
                    "CharHeightComplex",
                    "CharLocaleComplex",
                ),
            }.get(script)
            if names is None:
                raise IntentObservationError("character observer script is invalid")
            if projection == "font_size_display":
                size = float(_property(selection, names[0]))
                display = str(int(size)) if size.is_integer() else f"{size:g}"
                value: Any = f"{display} pt"
            else:
                locale = _property(selection, names[1])
                language = str(getattr(locale, "Language", ""))
                country = str(getattr(locale, "Country", ""))
                value = "[None]" if language in {"", "zxx"} else "-".join(
                    item for item in (language, country) if item
                )
        elif projection == "effects.case_mapping":
            value = {
                0: "None",
                1: "UPPERCASE",
                2: "lowercase",
                3: "Capitalize Every Word",
                4: "Small capitals",
            }.get(int(_property(selection, "CharCaseMap")))
        elif projection == "effects.relief":
            value = {0: "None", 1: "Embossed", 2: "Engraved"}.get(
                int(_property(selection, "CharRelief"))
            )
        elif projection == "effects.hidden":
            value = bool(_property(selection, "CharHidden"))
        elif projection in {
            "effects.overline",
            "effects.strikeout",
            "effects.underline",
        }:
            property_name = {
                "effects.overline": "CharOverline",
                "effects.strikeout": "CharStrikeout",
                "effects.underline": "CharUnderline",
            }[projection]
            value = (
                "Single"
                if int(_property(selection, property_name)) == 1
                else "None"
            )
        elif projection == "effects.emphasis_mark":
            value = (
                "Dot"
                if int(_property(selection, "CharEmphasis")) in {1, 11}
                else "None"
            )
        elif projection == "effects.emphasis_position":
            value = (
                "Below text"
                if int(_property(selection, "CharEmphasis")) == 11
                else "Above text"
            )
        elif projection == "position.superscript":
            value = int(_property(selection, "CharEscapement")) > 0
        elif projection == "position.rotation_90_degrees":
            value = int(_property(selection, "CharRotation")) == 900
        elif projection == "position.scale_width_display":
            value = f"{int(_property(selection, 'CharScaleWidth'))}%"
        elif projection == "position.kerning_display":
            points = int(_property(selection, "CharKerning")) * 72.0 / 2540.0
            value = f"{points:.1f} pt"
        elif projection == "position.pair_kerning":
            value = bool(_property(selection, "CharAutoKerning"))
        elif projection == "position.fit_to_line":
            value = bool(_property(selection, "CharRotationIsFitToLine"))
        elif projection == "position.no_hyphenation":
            value = bool(_property(selection, "CharNoHyphenation"))
        else:
            raise IntentObservationError("character observer projection is invalid")
        return {projection: value}
    if observer == "inspect_writer_selection":
        if projection != "selected_text":
            raise IntentObservationError(
                "Writer selection projection must be selected_text"
            )
        controller = _current_controller(document)
        selection = controller.getSelection()
        count = getattr(selection, "getCount", None)
        if callable(count):
            selected_text = "".join(
                str(getattr(selection.getByIndex(index), "String", ""))
                for index in range(int(count()))
            )
        else:
            selected_text = str(getattr(selection, "String", ""))
        return {"selected_text": selected_text}
    if observer == "inspect_dialog_control":
        if arguments.get("control") != "select-ref":
            raise IntentObservationError(
                "dialog-control observer supports only Set Reference entries"
            )
        names = list(
            _collection_attribute(document, "ReferenceMarks").getElementNames()
        )
        if projection == "children_count":
            value: Any = str(len(names))
        elif projection == "text":
            index = int(arguments.get("entry_index", -1))
            value = str(names[index]) if 0 <= index < len(names) else None
        else:
            raise IntentObservationError(
                "Set Reference observer projection is invalid"
            )
        return {projection: value}
    if observer == "document_paragraphs":
        paragraph_index = int(arguments.get("paragraph_index", 0))
        if paragraph_index < 1:
            raise IntentObservationError(
                "document_paragraphs paragraph_index must be one-based"
            )
        paragraphs = _paragraphs_live(document)
        if paragraph_index > len(paragraphs):
            return {
                "paragraph_index": paragraph_index,
                "exists": False,
                projection: None,
            }
        paragraph = paragraphs[paragraph_index - 1]
        if projection == "text":
            value = (
                str(paragraph.String)
                if hasattr(paragraph, "String")
                else str(paragraph.getString())
            )
            return {"paragraph_index": paragraph_index, "text": value}
        if projection == "page_style":
            if not hasattr(paragraph, "PageDescName"):
                raise IntentObservationError(
                    "paragraph has no observable page style"
                )
            page_style = paragraph.PageDescName
            return {
                "paragraph_index": paragraph_index,
                "page_style": (
                    None if page_style is None else str(page_style)
                ),
            }
        raise IntentObservationError(
            f"unsupported document-paragraph projection: {projection}"
        )
    if observer == "inspect_current_paragraph_style":
        if projection != "style_name":
            raise IntentObservationError(
                f"unsupported current paragraph-style projection: {projection}"
            )
        controller = document.getCurrentController()
        view_cursor = controller.getViewCursor()
        getter = getattr(view_cursor, "getPropertyValue", None)
        style_name = (
            getter("ParaStyleName")
            if callable(getter)
            else getattr(view_cursor, "ParaStyleName", None)
        )
        if not isinstance(style_name, str) or not style_name:
            raise IntentObservationError(
                "current paragraph has no observable paragraph style"
            )
        return {"style_name": style_name}
    if observer == "inspect_paragraph_style_properties":
        style_name = str(arguments.get("style_name", ""))
        if not style_name:
            raise IntentObservationError(
                "inspect_paragraph_style_properties requires style_name"
            )
        families = document.StyleFamilies
        paragraph_styles = getattr(families, "ParagraphStyles", None)
        if paragraph_styles is None:
            get_family = getattr(families, "getByName", None)
            if not callable(get_family):
                raise IntentObservationError(
                    "paragraph style family is unavailable"
                )
            paragraph_styles = get_family("ParagraphStyles")
        get_style = getattr(paragraph_styles, "getByName", None)
        style = (
            get_style(style_name)
            if callable(get_style)
            else paragraph_styles[style_name]
        )
        if projection == "parent_style":
            get_parent = getattr(style, "getParentStyle", None)
            parent = (
                get_parent()
                if callable(get_parent)
                else getattr(style, "ParentStyle", None)
            )
            if parent is None:
                raise IntentObservationError(
                    f"paragraph style has no observable parent: {style_name}"
                )
            return {"style_name": style_name, "parent_style": str(parent)}
        getter = getattr(style, "getPropertyValue", None)
        if not callable(getter):
            raise IntentObservationError(
                f"paragraph style has no property getter: {style_name}"
            )
        if projection == "outline_level":
            value: Any = f"Level {int(getter('OutlineLevel'))}"
        elif projection == "list_style":
            programmatic_name = str(getter("NumberingStyleName"))
            if not programmatic_name:
                value = "None"
            else:
                numbering_styles = families.getByName("NumberingStyles")
                numbering_style = numbering_styles.getByName(
                    programmatic_name
                )
                value = {
                    "Outline": "Heading Numbering",
                }.get(
                    programmatic_name,
                    str(
                        getattr(
                            numbering_style, "DisplayName", programmatic_name
                        )
                    ),
                )
        elif projection == "restart_line_numbering_at_paragraph":
            value = int(getter("ParaLineNumberStartValue")) > 0
        elif projection == "line_numbering_restart_start":
            value = max(1, int(getter("ParaLineNumberStartValue")))
        else:
            raise IntentObservationError(
                f"unsupported paragraph-style projection: {projection}"
            )
        return {"style_name": style_name, projection: value}
    if observer == "writer_tracked_changes":
        if projection != "pending_count":
            raise IntentObservationError(
                f"unsupported tracked-changes projection: {projection}"
            )
        redlines = getattr(document, "Redlines", None)
        if redlines is None:
            raise IntentObservationError(
                "active Writer document has no Redlines collection"
            )
        return {"pending_count": _count(redlines)}
    if observer == "writer_page_style":
        style_name, style = _page_style(document, arguments)
        text_property = _PAGE_STYLE_TEXT_PROJECTIONS.get(projection)
        if text_property is not None:
            text_object = getattr(style, text_property, None)
            if text_object is None:
                return {"style": style_name, projection: None}
            if not hasattr(text_object, "String"):
                raise IntentObservationError(
                    f"page style text projection is unavailable: {projection}"
                )
            return {"style": style_name, projection: str(text_object.String)}
        if not hasattr(style, projection):
            raise IntentObservationError(
                f"page style projection is unavailable: {projection}"
            )
        return {"style": style_name, projection: getattr(style, projection)}
    if observer == "inspect_document_style_properties":
        family_name = str(arguments.get("style_family", ""))
        style_name = str(arguments.get("style_name", ""))
        if not family_name or not style_name:
            raise IntentObservationError(
                "document style observation requires family and style names"
            )
        style = _named_item(_style_family(document, family_name), style_name)
        if not hasattr(style, projection):
            raise IntentObservationError(
                f"style projection is unavailable: {projection}"
            )
        return {
            "style_family": family_name,
            "style_name": style_name,
            projection: getattr(style, projection),
        }
    if observer == "document_style_properties":
        family_name = str(arguments.get("style_family", ""))
        style_name = str(arguments.get("style_name", ""))
        property_name = str(arguments.get("property", ""))
        if not family_name or not style_name or not property_name:
            raise IntentObservationError(
                "document style observation requires family, style, and property"
            )
        style = _named_item(_style_family(document, family_name), style_name)
        value = _property(style, property_name)
        if projection == "hex_value":
            return {"hex_value": f"{int(value) & 0xFFFFFF:06X}"}
        if projection == "value":
            return {"value": _scalar(value, property_name)}
        raise IntentObservationError(
            f"unsupported document-style projection: {projection}"
        )
    if observer == "inspect_page_style":
        style_name, style = _page_style(document, arguments)
        if projection == "value":
            property_name = str(arguments.get("property", ""))
            property_name = {
                "header_text": "HeaderText",
                "footer_text": "FooterText",
            }.get(property_name, property_name)
            value = _property(style, property_name)
            if property_name in {"HeaderText", "FooterText"}:
                value = None if value is None else str(_property(value, "String"))
            return {
                "page_style": style_name,
                "property": property_name,
                "value": _scalar(value, property_name),
            }
        if projection in {"text", "text_object"}:
            region = str(arguments.get("region", "header"))
            variant = str(arguments.get("variant", "default"))
            semantic_projection = f"{region}.{variant}.text"
            property_name = _PAGE_STYLE_TEXT_PROJECTIONS.get(semantic_projection)
            if property_name is None:
                raise IntentObservationError(
                    f"unsupported page-style text region: {semantic_projection}"
                )
            text_object = _property(style, property_name)
            return {
                "page_style": style_name,
                projection: (
                    None
                    if text_object is None
                    else str(_property(text_object, "String"))
                ),
            }
        raise IntentObservationError(
            f"unsupported page-style projection: {projection}"
        )
    if observer in {"inspect_page_style_field_content", "page_style_header"}:
        if observer == "inspect_page_style_field_content":
            if projection != "first_element.text":
                raise IntentObservationError(
                    f"unsupported page-style-field projection: {projection}"
                )
            area = str(arguments.get("area", "")).lower()
            if area not in {"header", "footer"}:
                raise IntentObservationError(
                    f"unsupported page-style area: {area}"
                )
            style_name, style = _page_style(document, arguments)
            text_object = _property(style, f"{area.title()}Text")
            if text_object is None:
                return {
                    "page_style": style_name,
                    "exists": False,
                    "first_element.text": None,
                }
            elements = _enumeration_items(text_object)
            if not elements:
                return {
                    "page_style": style_name,
                    "exists": False,
                    "first_element.text": None,
                }
            return {
                "page_style": style_name,
                "exists": True,
                "first_element.text": str(_property(elements[0], "String")),
            }
        if projection != "text":
            raise IntentObservationError(
                f"unsupported page-style-header projection: {projection}"
            )
        page_side = str(arguments.get("page_side", "default")).lower()
        semantic_projection = f"header.{page_side}.text"
        property_name = _PAGE_STYLE_TEXT_PROJECTIONS.get(semantic_projection)
        if property_name is None:
            raise IntentObservationError(
                f"unsupported page-style header side: {page_side}"
            )
        style_name, style = _page_style(document, arguments)
        return {
            "page_style": style_name,
            "text": str(_property(_property(style, property_name), "String")),
        }
    if observer == "get_command_status":
        if projection != "status":
            raise IntentObservationError(
                f"unsupported command-status projection: {projection}"
            )
        command = str(arguments.get("command", ""))
        if not command:
            raise IntentObservationError(
                "command-status observation requires command"
            )
        return {"command": command, "status": _command_status(frame, document, command)}
    if observer in {"inspect_text_field", "parse_text_fields", "inspect_text_fields"}:
        fields = _text_fields(document)
        service_filter = arguments.get("service")
        if service_filter is not None:
            if not isinstance(service_filter, str) or not service_filter:
                raise IntentObservationError("text-field service filter is invalid")
            fields = [
                field
                for field in fields
                if callable(getattr(field, "supportsService", None))
                and field.supportsService(service_filter)
            ]
        if projection in {"count", "has_elements", "has_more_elements"}:
            count = len(fields)
            return {
                projection: count if projection == "count" else count > 0
            }
        if projection in {"any_field_supports_service", "supports_service"}:
            service = str(arguments.get("service", ""))
            if not service:
                raise IntentObservationError(
                    "text-field service observation requires service"
                )
            index = arguments.get("index")
            if index is not None:
                field_index = int(index)
                if field_index < 0:
                    raise IntentObservationError(
                        "text-field index must be non-negative"
                    )
                if field_index >= len(fields):
                    return {
                        "index": field_index,
                        "exists": False,
                        projection: None,
                    }
                candidates = [fields[field_index]]
            else:
                candidates = fields
            value = any(
                callable(getattr(field, "supportsService", None))
                and field.supportsService(service)
                for field in candidates
            )
            return {projection: value}
        index = int(arguments.get("index", 0))
        if index < 0:
            raise IntentObservationError("text-field index must be non-negative")
        if index >= len(fields):
            return {"index": index, "exists": False, projection: None}
        field = fields[index]
        if projection in {"content", "text", "value"}:
            property_name = {
                "content": "Content",
                "text": "String",
                "value": "Content",
            }[projection]
            return {projection: str(_property(field, property_name))}
        if projection == "author_trimmed":
            author = str(_property(field, "Author"))
            return {"author_trimmed": author.strip()}
        if projection == "each_matching_field.value":
            property_name = str(arguments.get("field_name", ""))
            if not property_name:
                raise IntentObservationError(
                    "matching-field observation requires field_name"
                )
            values = []
            for field in fields:
                try:
                    direct_value = _property(field, property_name)
                except IntentObservationError:
                    direct_value = None
                else:
                    values.append(_scalar(direct_value, property_name))
                    continue
                try:
                    nested_fields = _property(field, "Fields")
                except IntentObservationError:
                    continue
                for nested in _items(nested_fields):
                    if str(_property(nested, "Name")) == property_name:
                        values.append(
                            _scalar(_property(nested, "Value"), property_name)
                        )
            return {"each_matching_field.value": values}
    if observer == "parse_comments":
        comments = [
            field
            for field in _text_fields(document)
            if callable(getattr(field, "supportsService", None))
            and field.supportsService("com.sun.star.text.TextField.Annotation")
        ]
        comment_text = arguments.get("comment_text")
        if projection == "identifiers":
            return {
                "identifiers": [
                    f"Comment{number}"
                    for number in range(1, len(comments) + 1)
                ]
            }
        if comment_text is not None:
            matches = [
                (index, comment)
                for index, comment in enumerate(comments)
                if str(_property(comment, "Content")) == comment_text
            ]
            if len(matches) != 1:
                return {"exists": False, projection: None}
            index, comment = matches[0]
        else:
            raw_index = arguments.get("comment_index", arguments.get("index"))
            if raw_index is None:
                comment_id = str(arguments.get("comment_id", ""))
                match = re.fullmatch(r"Comment([1-9][0-9]*)", comment_id)
                raw_index = int(match.group(1)) - 1 if match is not None else 0
            index = int(raw_index)
            if index < 0:
                raise IntentObservationError("comment index must be non-negative")
            if index >= len(comments):
                return {"index": index, "exists": False, projection: None}
            comment = comments[index]
        if projection == "text":
            return {"text": str(_property(comment, "Content"))}
        if projection == "resolved":
            return {
                "resolved": "true" if bool(_property(comment, "Resolved")) else "false"
            }
        if projection == "author":
            return {"author": str(_property(comment, "Author"))}
        if projection == "read_only":
            for property_name in ("IsReadOnly", "ReadOnly"):
                try:
                    return {
                        "read_only": (
                            "true"
                            if bool(_property(comment, property_name))
                            else "false"
                        )
                    }
                except IntentObservationError:
                    continue
            readonly = getattr(document, "isReadonly", None)
            if not callable(readonly):
                raise IntentObservationError("comment read-only state is unavailable")
            return {"read_only": "true" if bool(readonly()) else "false"}
        raise IntentObservationError(f"unsupported comment projection: {projection}")
        raise IntentObservationError(
            f"unsupported text-field projection: {projection}"
        )
    if observer == "parse_watermark_settings":
        draw_page = _collection_attribute(document, "DrawPage")
        states = []
        for index in range(_count(draw_page)):
            shape = _item(draw_page, index)
            if not str(getattr(shape, "Name", "")).startswith(
                "PowerPlusWaterMarkObject"
            ):
                continue
            matrix = _property(shape, "Transformation")
            get_string = getattr(shape, "getString", None)
            text_value = (
                str(get_string())
                if callable(get_string)
                else str(getattr(shape, "String", ""))
            )
            states.append(
                {
                    "text": text_value,
                    "angle": int(
                        round(
                            abs(
                                math.degrees(
                                    math.atan2(
                                        float(matrix.Line1.Column2),
                                        float(matrix.Line1.Column1),
                                    )
                                )
                            )
                        )
                    ),
                    "transparency": int(
                        _property(shape, "FillTransparence")
                    ),
                }
            )
        if states and any(state != states[0] for state in states[1:]):
            raise IntentObservationError("watermark shapes disagree")
        state = states[0] if states else {
            "text": "",
            "angle": 45,
            "transparency": 50,
        }
        if projection == "text":
            value: Any = state["text"]
        elif projection == "angle_display":
            value = f"{state['angle']}°"
        elif projection == "transparency_display":
            value = f"{state['transparency']}%"
        else:
            raise IntentObservationError("watermark projection is invalid")
        return {projection: value}
    if observer == "inspect_content_control":
        controls = _content_controls(document)
        control_index = int(arguments.get("content_control_index", 0))
        if control_index < 0:
            raise IntentObservationError(
                "content-control index must be non-negative"
            )
        if control_index >= len(controls):
            return {
                "content_control_index": control_index,
                "exists": False,
                projection: None,
            }
        control = controls[control_index]
        if projection == "list_items.count":
            return {"list_items.count": len(control.ListItems)}
        if projection in {"name", "value"}:
            item_index = int(arguments.get("item_index", 0))
            field_index = int(arguments.get("field_index", 0))
            if item_index < 0 or field_index < 0:
                raise IntentObservationError(
                    "content-control item and field indexes must be non-negative"
                )
            if item_index >= len(control.ListItems):
                return {
                    "item_index": item_index,
                    "field_index": field_index,
                    "exists": False,
                    projection: None,
                }
            if field_index >= len(control.ListItems[item_index]):
                return {
                    "item_index": item_index,
                    "field_index": field_index,
                    "exists": False,
                    projection: None,
                }
            field = control.ListItems[item_index][field_index]
            property_name = "Name" if projection == "name" else "Value"
            return {projection: _scalar(_property(field, property_name), property_name)}
        property_name = {
            "alias": "Alias",
            "tag": "Tag",
            "tab_index": "TabIndex",
        }.get(projection)
        if property_name is None:
            raise IntentObservationError(
                f"unsupported content-control projection: {projection}"
            )
        return {projection: _scalar(_property(control, property_name), property_name)}
    if observer in {"inspect_text_frame", "inspect_text_frames"}:
        text_frame, missing = _text_frame_or_missing(
            document, arguments, projection
        )
        if missing is not None:
            return missing
        if projection == "size.width_mm100":
            size = _property(text_frame, "Size")
            return {projection: int(_property(size, "Width"))}
        if projection == "border.line_width":
            side = str(arguments.get("border_side", "left")).lower()
            border_name = {
                "left": "LeftBorder",
                "right": "RightBorder",
                "top": "TopBorder",
                "bottom": "BottomBorder",
            }.get(side)
            if border_name is None:
                raise IntentObservationError(f"unsupported frame border side: {side}")
            border = _property(text_frame, border_name)
            return {projection: int(_property(border, "LineWidth"))}
        raise IntentObservationError(
            f"unsupported text-frame projection: {projection}"
        )
    if observer == "inspect_document_model":
        if projection != "value":
            raise IntentObservationError(
                f"unsupported document-model projection: {projection}"
            )
        target = str(arguments.get("object", ""))
        property_name = str(arguments.get("property", ""))
        if target != "first_text_frame" or not property_name:
            raise IntentObservationError(
                "document-model value requires a supported object and property"
            )
        uno_property = {
            "is_split_allowed": "IsSplitAllowed",
        }.get(property_name, property_name)
        text_frame, missing = _text_frame_or_missing(document, {}, projection)
        if missing is not None:
            return missing
        return {"value": _scalar(_property(text_frame, uno_property), uno_property)}
    if observer in {"document_model", "inspect_document_objects"}:
        if projection != "count":
            raise IntentObservationError(
                f"unsupported document-model projection: {projection}"
            )
        target_document = _document_argument(frame, document, arguments)
        collection_name = str(
            arguments.get("collection", arguments.get("object_type", ""))
        )
        uno_collection = {
            "embedded_objects": "EmbeddedObjects",
            "graphic_objects": "GraphicObjects",
            "text_frames": "TextFrames",
            "text_frame": "TextFrames",
            "document_indexes": "DocumentIndexes",
            "draw_page_objects": "DrawPage",
        }.get(collection_name)
        if uno_collection is None:
            raise IntentObservationError(
                f"unsupported document-model collection: {collection_name}"
            )
        if uno_collection == "DrawPage" and hasattr(target_document, "DrawPages"):
            page_index = int(arguments.get("page_index", 0))
            return {"count": _count(_item(target_document.DrawPages, page_index))}
        return {
            "count": _count(_collection_attribute(target_document, uno_collection))
        }
    if observer in {"inspect_draw_page", "writer_document_model"}:
        if projection == "object_count":
            draw_pages = getattr(document, "DrawPages", None)
            if draw_pages is not None:
                page_index = int(
                    arguments.get("page", arguments.get("page_index", 0))
                )
                if page_index < 0 or page_index >= _count(draw_pages):
                    raise IntentObservationError(
                        f"draw-page index {page_index} does not exist"
                    )
                return {"object_count": _count(_item(draw_pages, page_index))}
            return {
                "object_count": _count(_collection_attribute(document, "DrawPage"))
            }
        if projection == "anchor_type":
            index = int(
                arguments.get("shape_index", arguments.get("object_index", 0))
            )
            draw_page = _collection_attribute(document, "DrawPage")
            if index < 0 or index >= _count(draw_page):
                return _missing_index_state("object_index", index, projection)
            shape = _item(draw_page, index)
            if not hasattr(shape, "AnchorType"):
                raise IntentObservationError(
                    f"draw-page object {index} has no anchor type"
                )
            anchor_type = shape.AnchorType
            semantic_value = getattr(anchor_type, "value", anchor_type)
            if not isinstance(
                semantic_value, (str, int, float, bool, type(None))
            ):
                semantic_value = str(semantic_value)
            return {"object_index": index, "anchor_type": semantic_value}
        if projection == "graphic_objects.count":
            return {
                projection: _count(_collection_attribute(document, "GraphicObjects"))
            }
        if projection == "text_frames.count":
            return {
                projection: _count(_collection_attribute(document, "TextFrames"))
            }
        if projection == "text":
            if "frame_index" in arguments or "text_frame_index" in arguments:
                value = str(_text_frame(document, arguments).Text.String)
            elif "paragraph_index" in arguments:
                index = int(arguments["paragraph_index"])
                paragraphs = _paragraphs_live(document)
                if index < 0 or index >= len(paragraphs):
                    raise IntentObservationError(
                        f"paragraph index {index} does not exist"
                    )
                value = str(paragraphs[index].String)
            else:
                value = str(document.Text.String)
            if arguments.get("line_ending_normalization") in {
                "crlf_to_lf",
                "replace_crlf_with_lf",
            }:
                value = value.replace("\r\n", "\n")
            return {"text": value}
        if projection == "text_frames[0].text.string":
            frame_object, missing = _text_frame_or_missing(
                document, arguments, projection
            )
            if missing is not None:
                return missing
            return {projection: str(frame_object.Text.String)}
        if projection == "list_label":
            selection = _selection(document, arguments)
            return {projection: str(_property(selection, "ListLabelString"))}
        raise IntentObservationError(
            f"unsupported draw-page projection: {projection}"
        )
    if observer in {"inspect_document_redlines", "observe_tracked_changes"}:
        redlines = _collection_attribute(document, "Redlines")
        if projection not in {"count", "change_count"}:
            raise IntentObservationError(
                f"unsupported redline projection: {projection}"
            )
        return {projection: _count(redlines)}
    if observer == "inspect_chart_model":
        if projection != "data_sequence_count":
            raise IntentObservationError(
                f"unsupported chart-model projection: {projection}"
            )
        chart = _chart_document_from_frame(frame, document)
        if chart is None:
            return {"exists": False, "data_sequence_count": None}
        diagram = _chart_member(chart, "FirstDiagram")
        coordinate_system = _item(
            _chart_member(diagram, "CoordinateSystems"),
            int(arguments.get("coordinate_system_index", 0)),
        )
        chart_type = _item(
            _chart_member(coordinate_system, "ChartTypes"),
            int(arguments.get("chart_type_index", 0)),
        )
        data_series = _item(
            _chart_member(chart_type, "DataSeries"),
            int(arguments.get("data_series_index", 0)),
        )
        return {
            "data_sequence_count": _count(
                _chart_member(data_series, "DataSequences")
            )
        }
    if observer == "inspect_document_indexes":
        if projection != "count":
            raise IntentObservationError(
                f"unsupported document-indexes projection: {projection}"
            )
        return {"count": _count(_collection_attribute(document, "DocumentIndexes"))}
    if observer == "inspect_document_outline":
        tree = _writer_outline_tree(document)
        if projection == "child_count":
            path = arguments.get("path", ["Headings"])
            if not isinstance(path, list) or not path or path[0] != "Headings":
                raise IntentObservationError(
                    "outline child-count path must start at Headings"
                )
            children = tree
            for label in path[1:]:
                node = next(
                    (item for item in children if item["label"] == label),
                    None,
                )
                if node is None:
                    return {"child_count": 0}
                children = node["children"]
            return {"child_count": len(children)}
        if projection == "label":
            index_path = arguments.get("index_path")
            if not isinstance(index_path, list) or len(index_path) < 2:
                raise IntentObservationError(
                    "outline label requires Navigator index_path"
                )
            children = tree
            node = None
            for index in index_path[1:]:
                if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                    raise IntentObservationError("outline index_path is invalid")
                if index >= len(children):
                    return {"label": None}
                node = children[index]
                children = node["children"]
            return {"label": None if node is None else node["label"]}
        raise IntentObservationError(
            f"unsupported document-outline projection: {projection}"
        )
    if observer == "inspect_text_sections":
        if projection != "count":
            raise IntentObservationError(
                f"unsupported text-sections projection: {projection}"
            )
        return {"count": _count(document.TextSections)}
    if observer == "inspect_text_section":
        section_name = str(
            arguments.get("section_name", arguments.get("section", ""))
        )
        if not section_name:
            raise IntentObservationError(
                "text-section observation requires section_name"
            )
        property_name = {
            "is_visible": "IsVisible",
            "footnotes_collect_at_text_end": "FootnoteIsCollectAtTextEnd",
            "endnotes_collect_at_text_end": "EndnoteIsCollectAtTextEnd",
        }.get(projection)
        if property_name is None:
            raise IntentObservationError(
                f"text-section projection is unavailable: {projection}"
            )
        section = _named_item_or_none(document.TextSections, section_name)
        if section is None:
            return {
                "section_name": section_name,
                "exists": False,
                projection: None,
            }
        if not hasattr(section, property_name):
            raise IntentObservationError(
                f"text-section projection is unavailable: {projection}"
            )
        return {
            "section_name": section_name,
            "exists": True,
            projection: bool(getattr(section, property_name)),
        }
    if observer == "document_index_end_paragraph_text":
        if projection != "contains_text":
            raise IntentObservationError(
                f"unsupported document-index projection: {projection}"
            )
        index_name = str(arguments.get("index_name", ""))
        expected = str(arguments.get("text", ""))
        index = _named_item(document.DocumentIndexes, index_name)
        anchor = index.getAnchor()
        cursor = document.Text.createTextCursor()
        cursor.gotoRange(anchor.getEnd(), False)
        cursor.gotoStartOfParagraph(True)
        return {
            "index_name": index_name,
            "contains_text": expected in str(cursor.getString()),
        }
    if observer == "writer_controller":
        infobar_id = str(arguments.get("infobar_id", ""))
        controller = document.getCurrentController()
        return {"has_infobar": bool(controller.hasInfobar(infobar_id))}
    if observer == "parse_draw_page":
        return {"shape_count": _count(document.DrawPage)}
    if observer == "parse_document":
        if projection != "first_text_element":
            raise IntentObservationError(
                f"unsupported document projection: {projection}"
            )
        elements = _enumeration_items(document.Text)
        if not elements:
            return {"exists": False, "first_text_element": None}
        return {
            "exists": True,
            "first_text_element": str(_property(elements[0], "String")),
        }
    if observer == "parse_paragraphs":
        paragraph_objects = _paragraphs_live(document)
        paragraphs = [str(paragraph.String) for paragraph in paragraph_objects]
        requested = arguments.get("paragraph_index")
        if requested is not None:
            index = int(requested)
            if index < 1 or index > len(paragraph_objects):
                return {
                    "paragraph_index": index,
                    "exists": False,
                    projection: None,
                }
            paragraph = paragraph_objects[index - 1]
            if projection == "text":
                return {"paragraph_index": index, "text": str(paragraph.String)}
            if projection == "page_style_name":
                return {
                    "paragraph_index": index,
                    "page_style_name": str(getattr(paragraph, "PageDescName", "")),
                }
        if projection == "count":
            return {"count": len(paragraphs)}
        if projection in {"text", "paragraphs"}:
            return {"paragraphs": paragraphs}
        if projection == "page_style_name":
            return {
                "page_style_name": [
                    str(getattr(paragraph, "PageDescName", ""))
                    for paragraph in paragraph_objects
                ]
            }
        return {"count": len(paragraphs), "paragraphs": paragraphs}
    if observer == "read_paragraph_numbering_level":
        if projection != "bullet_char":
            raise IntentObservationError(
                f"unsupported numbering-level projection: {projection}"
            )
        level_index = int(arguments.get("level_index", 0))
        selection = _selection(document, arguments)
        rules = _property(selection, "NumberingRules")
        if rules is None or level_index >= _count(rules):
            return _missing_index_state("level_index", level_index, projection)
        level = _item(rules, level_index)
        properties = {
            str(item.Name): item.Value for item in level
        }
        if "BulletChar" not in properties:
            return _missing_index_state("level_index", level_index, projection)
        return {"bullet_char": str(properties["BulletChar"])}
    if observer == "writer_document_state":
        if projection != "current_page":
            raise IntentObservationError(
                f"unsupported Writer state projection: {projection}"
            )
        controller = _current_controller(document)
        view_cursor = getattr(controller, "ViewCursor", None)
        if view_cursor is None:
            getter = getattr(controller, "getViewCursor", None)
            view_cursor = getter() if callable(getter) else None
        page = getattr(view_cursor, "Page", None) if view_cursor is not None else None
        if page is None:
            raise IntentObservationError("Writer view cursor has no current page")
        return {"current_page": str(int(page))}
    if observer == "inspect_document_qr_code":
        index = int(arguments.get("draw_object_index", 0))
        property_name = {
            "payload": "Payload",
            "error_correction": "ErrorCorrection",
            "border": "Border",
        }.get(projection)
        if property_name is None:
            raise IntentObservationError(
                f"unsupported QR-code projection: {projection}"
            )
        if index < 0:
            raise IntentObservationError("QR-code object index must be non-negative")
        draw_page = _collection_attribute(document, "DrawPage")
        if index >= _count(draw_page):
            return {"draw_object_index": index, "exists": False, projection: None}
        barcode = _property(_item(draw_page, index), "BarCodeProperties")
        return {projection: _scalar(_property(barcode, property_name), property_name)}
    if observer in {"inspect_document_shape", "inspect_draw_page_shape"}:
        shape_index = int(arguments.get("shape_index", 0))
        shape = _draw_page_object(document, shape_index)
        if projection in {"size.width", "size.height"}:
            size = shape.getSize()
            property_name = "Width" if projection.endswith("width") else "Height"
            return {projection: int(_property(size, property_name))}
        if projection == "line_width":
            return {"line_width": int(_property(shape, "LineWidth"))}
        raise IntentObservationError(
            f"unsupported document-shape projection: {projection}"
        )
    if observer in {
        "compare_shape_text_frame_geometry",
        "inspect_shape_text_frame",
        "inspect_drawing_shape",
        "inspect_shape_text_geometry",
    }:
        shape = _draw_shape(document, arguments)
        frame_object = _shape_text_frame(shape)
        if observer == "inspect_shape_text_frame":
            if projection != "horizontal_orientation_position":
                raise IntentObservationError(
                    f"unsupported shape-text-frame projection: {projection}"
                )
            return {projection: int(_property(frame_object, "HoriOrientPosition"))}
        if observer == "inspect_drawing_shape":
            if projection != "left_margin":
                raise IntentObservationError(
                    f"unsupported drawing-shape projection: {projection}"
                )
            return {projection: int(_property(shape, "LeftMargin"))}
        if observer == "compare_shape_text_frame_geometry":
            expected_projection = (
                "text_frame_horizontal_position_minus_shape_left_margin"
            )
            if projection != expected_projection:
                raise IntentObservationError(
                    f"unsupported shape/frame comparison: {projection}"
                )
            return {
                projection: int(_property(frame_object, "HoriOrientPosition"))
                - int(_property(shape, "LeftMargin"))
            }
        expected_projection = "text_frame_top_is_above_shape_bottom"
        if projection != expected_projection:
            raise IntentObservationError(
                f"unsupported shape/text geometry projection: {projection}"
            )
        frame_top = int(_property(frame_object, "VertOrientPosition"))
        shape_top = int(_property(shape, "VertOrientPosition"))
        shape_height = int(_property(shape.getSize(), "Height"))
        return {projection: frame_top < shape_top + shape_height}
    if observer == "spreadsheet_document_model":
        expected_projection = (
            "sheets[0].draw_page[0].anchor.implementation_name"
        )
        if projection != expected_projection:
            raise IntentObservationError(
                f"unsupported spreadsheet-model projection: {projection}"
            )
        sheet_index = int(arguments.get("sheet_index", 0))
        shape_index = int(arguments.get("shape_index", 0))
        sheets = _collection_attribute(document, "Sheets")
        sheet = _item(sheets, sheet_index)
        draw_page = _collection_attribute(sheet, "DrawPage")
        if shape_index < 0:
            raise IntentObservationError(
                "spreadsheet shape index must be non-negative"
            )
        if shape_index >= _count(draw_page):
            return {"shape_index": shape_index, "exists": False, projection: None}
        shape = _item(draw_page, shape_index)
        anchor = _property(shape, "Anchor")
        return {projection: _implementation_name(anchor)}
    if observer == "resolve_script":
        return {"script": frame.f_locals.get("xScript") is not None}
    if observer == "inspect_draw_page_object":
        return observe_document_object_properties(
            document,
            collection="draw_page",
            object_index=int(arguments.get("object_index", 0)),
            property_paths=[projection],
        )
    raise IntentObservationError(f"unsupported GUI observer: {observer}")


def observe_gui_state_vector(
    frame: FrameType, channels: list[dict[str, Any]]
) -> dict[str, Any]:
    document = _document_from_frame(frame)
    grouped_paths: dict[tuple[str, int], list[str]] = {}
    for channel in channels:
        if channel.get("observer") != "inspect_draw_page_object":
            continue
        arguments = _typed_arguments(channel)
        key = ("draw_page", int(arguments.get("object_index", 0)))
        paths = grouped_paths.setdefault(key, [])
        projection = str(channel.get("projection", ""))
        if projection not in paths:
            paths.append(projection)
    cache: dict[tuple[str, int], dict[str, Any]] = {}

    def observe(channel: dict[str, Any]) -> dict[str, Any]:
        if channel.get("observer") != "inspect_draw_page_object":
            return observe_gui_channel(frame, channel)
        arguments = _typed_arguments(channel)
        key = ("draw_page", int(arguments.get("object_index", 0)))
        if key not in cache:
            cache[key] = observe_document_object_properties(
                document,
                collection=key[0],
                object_index=key[1],
                property_paths=grouped_paths[key],
            )
        return deepcopy(cache[key])

    return observe_state_vector(channels, observe)


def _odt_roots(artifact: Path) -> tuple[ET.Element, ET.Element | None]:
    if not artifact.is_file():
        raise IntentObservationError(f"ODT artifact is missing: {artifact}")
    try:
        with ZipFile(artifact) as archive:
            content = ET.fromstring(archive.read("content.xml"))
            styles = (
                ET.fromstring(archive.read("styles.xml"))
                if "styles.xml" in archive.namelist()
                else None
            )
    except (KeyError, OSError, ET.ParseError) as error:
        raise IntentObservationError(f"invalid ODT artifact: {error}") from error
    return content, styles


def _odt_paragraphs(content: ET.Element) -> list[str]:
    tags = {
        f"{{{ODF_NS['text']}}}p",
        f"{{{ODF_NS['text']}}}h",
    }
    return ["".join(node.itertext()) for node in content.iter() if node.tag in tags]


def _odt_list_labels(
    content: ET.Element, styles: ET.Element | None
) -> dict[int, str]:
    text = ODF_NS["text"]
    style = ODF_NS["style"]
    list_tag = f"{{{text}}}list"
    item_tag = f"{{{text}}}list-item"
    header_tag = f"{{{text}}}list-header"
    paragraph_tags = {f"{{{text}}}p", f"{{{text}}}h"}
    style_tag = f"{{{text}}}list-style"
    number_tag = f"{{{text}}}list-level-style-number"
    style_name_key = f"{{{text}}}style-name"
    name_key = f"{{{style}}}name"
    level_key = f"{{{text}}}level"
    display_key = f"{{{text}}}display-levels"
    start_key = f"{{{text}}}start-value"
    format_key = f"{{{style}}}num-format"
    prefix_key = f"{{{style}}}num-prefix"
    suffix_key = f"{{{style}}}num-suffix"

    definitions: dict[tuple[str, int], dict[str, Any]] = {}
    for root in (content, styles):
        if root is None:
            continue
        for list_style in root.iter(style_tag):
            style_name = str(list_style.get(name_key, ""))
            for level in list_style:
                if level.tag != number_tag:
                    continue
                level_number = int(level.get(level_key, "1"))
                number_format = level.get(format_key, "1")
                if number_format not in {"1", ""}:
                    continue
                definitions[(style_name, level_number)] = {
                    "display_levels": int(level.get(display_key, "1")),
                    "start": int(level.get(start_key, "1")),
                    "prefix": level.get(prefix_key, ""),
                    "suffix": level.get(suffix_key, "."),
                }

    paragraph_nodes = [
        node for node in content.iter() if node.tag in paragraph_tags
    ]
    paragraph_index = {id(node): index for index, node in enumerate(paragraph_nodes)}
    labels: dict[int, str] = {}

    def visit_list(
        node: ET.Element,
        ancestors: list[int],
        inherited_style: str,
    ) -> None:
        style_name = str(node.get(style_name_key, inherited_style))
        level_number = len(ancestors) + 1
        definition = definitions.get(
            (style_name, level_number),
            {"display_levels": 1, "start": 1, "prefix": "", "suffix": "."},
        )
        current = int(definition["start"])
        for child in node:
            if child.tag == header_tag:
                continue
            if child.tag != item_tag:
                continue
            if child.get(start_key) is not None:
                current = int(child.get(start_key, str(current)))
            values = [*ancestors, current]
            display_levels = min(int(definition["display_levels"]), len(values))
            label_values = values[-display_levels:]
            label = (
                str(definition["prefix"])
                + ".".join(str(value) for value in label_values)
                + str(definition["suffix"])
            )
            for item_child in child:
                if item_child.tag in paragraph_tags:
                    labels[paragraph_index[id(item_child)]] = label
                elif item_child.tag == list_tag:
                    visit_list(item_child, values, style_name)
            current += 1

    def visit(node: ET.Element) -> None:
        for child in node:
            if child.tag == list_tag:
                visit_list(child, [], "")
            else:
                visit(child)

    visit(content)
    return labels


def _repeated_count(node: ET.Element, attribute: str) -> int:
    raw = node.get(f"{{{ODF_NS['table']}}}{attribute}", "1")
    try:
        value = int(raw)
    except ValueError as error:
        raise IntentObservationError(
            f"invalid ODT table repetition count: {raw!r}"
        ) from error
    if value < 1:
        raise IntentObservationError(
            f"invalid ODT table repetition count: {value}"
        )
    return value


def _column_name(index: int) -> str:
    result = ""
    current = index + 1
    while current:
        current, remainder = divmod(current - 1, 26)
        result = chr(ord("A") + remainder) + result
    return result


def _odt_table_state(
    content: ET.Element,
    *,
    table_index: int | None = None,
    cell_names: list[str] | None = None,
) -> dict[str, Any]:
    table_tag = f"{{{ODF_NS['table']}}}table"
    row_tag = f"{{{ODF_NS['table']}}}table-row"
    cell_tags = {
        f"{{{ODF_NS['table']}}}table-cell",
        f"{{{ODF_NS['table']}}}covered-table-cell",
    }
    tables = []
    requested = set(cell_names or [])
    selected_cells: dict[str, str] = {}
    for index, table in enumerate(content.iter(table_tag)):
        rows = list(table.iter(row_tag))
        row_count = sum(
            _repeated_count(row, "number-rows-repeated") for row in rows
        )
        column_count = max(
            (
                sum(
                    _repeated_count(cell, "number-columns-repeated")
                    for cell in row
                    if cell.tag in cell_tags
                )
                for row in rows
            ),
            default=0,
        )
        tables.append(
            {
                "index": index,
                "rows": row_count,
                "columns": column_count,
            }
        )
        if requested and index == (table_index if table_index is not None else 0):
            logical_row = 0
            for row in rows:
                row_repeat = _repeated_count(row, "number-rows-repeated")
                logical_cells: list[str] = []
                for cell in row:
                    if cell.tag not in cell_tags:
                        continue
                    logical_cells.extend(
                        ["".join(cell.itertext())]
                        * _repeated_count(cell, "number-columns-repeated")
                    )
                for repeated_row in range(row_repeat):
                    row_number = logical_row + repeated_row + 1
                    for column, value in enumerate(logical_cells):
                        name = f"{_column_name(column)}{row_number}"
                        if name in requested:
                            selected_cells[name] = value
                logical_row += row_repeat
    state: dict[str, Any] = {"count": len(tables), "tables": tables}
    if requested:
        selected_index = table_index if table_index is not None else 0
        if selected_index < 0 or selected_index >= len(tables):
            raise IntentObservationError(
                f"table_index {selected_index} does not exist"
            )
        state["table_index"] = selected_index
        state["cells"] = {
            name: selected_cells.get(name, "") for name in cell_names or []
        }
    return state


def _odt_header_enabled(styles: ET.Element | None, style_name: str) -> bool:
    if styles is None:
        return False
    name_key = f"{{{ODF_NS['style']}}}name"
    header_tag = f"{{{ODF_NS['style']}}}header"
    master_tag = f"{{{ODF_NS['style']}}}master-page"
    for node in styles.iter(master_tag):
        if node.get(name_key) == style_name:
            return any(child.tag == header_tag for child in node)
    return False


def _odt_page_style_text(
    styles: ET.Element | None, style_name: str, projection: str
) -> str:
    if styles is None:
        return ""
    local_name = _ODT_PAGE_STYLE_TEXT_ELEMENTS[projection]
    name_key = f"{{{ODF_NS['style']}}}name"
    region_tag = f"{{{ODF_NS['style']}}}{local_name}"
    master_tag = f"{{{ODF_NS['style']}}}master-page"
    paragraph_tags = {
        f"{{{ODF_NS['text']}}}p",
        f"{{{ODF_NS['text']}}}h",
    }
    for master in styles.iter(master_tag):
        if master.get(name_key) != style_name:
            continue
        region = next(
            (child for child in master if child.tag == region_tag), None
        )
        if region is None:
            return ""
        paragraphs = [
            "".join(node.itertext())
            for node in region.iter()
            if node.tag in paragraph_tags
        ]
        return "\n".join(paragraphs)
    return ""


def _odt_page_style_text_object(
    styles: ET.Element | None, style_name: str, projection: str
) -> str | None:
    if styles is None:
        return None
    property_name = {
        "header": "header",
        "footer": "footer",
    }.get(projection)
    if property_name is None:
        raise IntentObservationError(
            f"unsupported page-style text object region: {projection}"
        )
    name_key = f"{{{ODF_NS['style']}}}name"
    region_tag = f"{{{ODF_NS['style']}}}{property_name}"
    master_tag = f"{{{ODF_NS['style']}}}master-page"
    paragraph_tags = {
        f"{{{ODF_NS['text']}}}p",
        f"{{{ODF_NS['text']}}}h",
    }
    for master in styles.iter(master_tag):
        if master.get(name_key) != style_name:
            continue
        region = next(
            (child for child in master if child.tag == region_tag), None
        )
        if region is None:
            return None
        paragraphs = [
            "".join(node.itertext())
            for node in region.iter()
            if node.tag in paragraph_tags
        ]
        return "\n".join(paragraphs)
    raise IntentObservationError(f"ODT page style does not exist: {style_name}")


def _odt_page_style_first_element_text(
    styles: ET.Element | None, style_name: str, area: str
) -> tuple[bool, str | None]:
    if styles is None:
        return False, None
    region_tag = f"{{{ODF_NS['style']}}}{area}"
    name_key = f"{{{ODF_NS['style']}}}name"
    master_tag = f"{{{ODF_NS['style']}}}master-page"
    paragraph_tags = {
        f"{{{ODF_NS['text']}}}p",
        f"{{{ODF_NS['text']}}}h",
    }
    for master in styles.iter(master_tag):
        if master.get(name_key) != style_name:
            continue
        region = next(
            (child for child in master if child.tag == region_tag), None
        )
        if region is None:
            return False, None
        first = next(
            (node for node in region.iter() if node.tag in paragraph_tags),
            None,
        )
        if first is None:
            return False, None
        return True, "".join(first.itertext())
    raise IntentObservationError(f"ODT page style does not exist: {style_name}")


def _odt_page_style_is_landscape(
    styles: ET.Element | None, style_name: str
) -> bool:
    if styles is None:
        raise IntentObservationError("ODT artifact has no styles.xml")
    name_key = f"{{{ODF_NS['style']}}}name"
    layout_key = f"{{{ODF_NS['style']}}}page-layout-name"
    orientation_key = f"{{{ODF_NS['style']}}}print-orientation"
    master_tag = f"{{{ODF_NS['style']}}}master-page"
    layout_tag = f"{{{ODF_NS['style']}}}page-layout"
    properties_tag = f"{{{ODF_NS['style']}}}page-layout-properties"
    master = next(
        (node for node in styles.iter(master_tag) if node.get(name_key) == style_name),
        None,
    )
    if master is None:
        raise IntentObservationError(f"ODT page style does not exist: {style_name}")
    layout_name = master.get(layout_key)
    layout = next(
        (
            node
            for node in styles.iter(layout_tag)
            if node.get(name_key) == layout_name
        ),
        None,
    )
    properties = (
        next((node for node in layout if node.tag == properties_tag), None)
        if layout is not None
        else None
    )
    if properties is None:
        raise IntentObservationError(
            f"ODT page style has no page-layout properties: {style_name}"
        )
    return properties.get(orientation_key, "portrait") == "landscape"


def _odt_page_style_grid_display(
    styles: ET.Element | None, style_name: str
) -> bool:
    if styles is None:
        raise IntentObservationError("ODT artifact has no styles.xml")
    name_key = f"{{{ODF_NS['style']}}}name"
    layout_key = f"{{{ODF_NS['style']}}}page-layout-name"
    grid_display_key = f"{{{ODF_NS['style']}}}layout-grid-display"
    master_tag = f"{{{ODF_NS['style']}}}master-page"
    layout_tag = f"{{{ODF_NS['style']}}}page-layout"
    properties_tag = f"{{{ODF_NS['style']}}}page-layout-properties"
    master = next(
        (node for node in styles.iter(master_tag) if node.get(name_key) == style_name),
        None,
    )
    if master is None:
        raise IntentObservationError(f"ODT page style does not exist: {style_name}")
    layout_name = master.get(layout_key)
    layout = next(
        (node for node in styles.iter(layout_tag) if node.get(name_key) == layout_name),
        None,
    )
    properties = (
        next((node for node in layout if node.tag == properties_tag), None)
        if layout is not None
        else None
    )
    if properties is None:
        raise IntentObservationError(
            f"ODT page style has no page-layout properties: {style_name}"
        )
    return properties.get(grid_display_key, "false").lower() == "true"


def _odt_page_style_background_hex(
    styles: ET.Element | None, style_name: str
) -> str:
    if styles is None:
        raise IntentObservationError("ODT artifact has no styles.xml")
    name_key = f"{{{ODF_NS['style']}}}name"
    layout_key = f"{{{ODF_NS['style']}}}page-layout-name"
    master_tag = f"{{{ODF_NS['style']}}}master-page"
    layout_tag = f"{{{ODF_NS['style']}}}page-layout"
    properties_tag = f"{{{ODF_NS['style']}}}page-layout-properties"
    master = next(
        (node for node in styles.iter(master_tag) if node.get(name_key) == style_name),
        None,
    )
    if master is None:
        raise IntentObservationError(f"ODT page style does not exist: {style_name}")
    layout_name = master.get(layout_key)
    layout = next(
        (node for node in styles.iter(layout_tag) if node.get(name_key) == layout_name),
        None,
    )
    properties = (
        next((node for node in layout if node.tag == properties_tag), None)
        if layout is not None
        else None
    )
    if properties is None:
        raise IntentObservationError(
            f"ODT page style has no page-layout properties: {style_name}"
        )
    color_keys = (
        f"{{{ODF_NS['draw']}}}fill-color",
        f"{{{ODF_NS['fo']}}}background-color",
    )
    raw = next((properties.get(key) for key in color_keys if properties.get(key)), None)
    if not isinstance(raw, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", raw):
        raise IntentObservationError(
            f"ODT page style has no concrete background color: {style_name}"
        )
    return raw[1:].upper()


def _odt_text_fields(content: ET.Element) -> list[tuple[ET.Element, str]]:
    fields: list[tuple[ET.Element, str]] = []
    text_prefix = "{" + ODF_NS["text"] + "}"
    annotation_tag = f"{{{ODF_NS['office']}}}annotation"
    for node in content.iter():
        if node.tag == annotation_tag:
            service = "com.sun.star.text.TextField.Annotation"
        elif node.tag.startswith(text_prefix):
            service = _ODT_TEXT_FIELD_SERVICES.get(
                node.tag[len(text_prefix) :]
            )
        else:
            service = None
        if service is not None:
            fields.append((node, service))
    return fields


def _odt_bullet_character(
    content: ET.Element, styles: ET.Element | None, level_index: int
) -> str | None:
    tag = f"{{{ODF_NS['text']}}}list-level-style-bullet"
    level_key = f"{{{ODF_NS['text']}}}level"
    bullet_key = f"{{{ODF_NS['text']}}}bullet-char"
    target_level = level_index + 1
    for root in (content, styles):
        if root is None:
            continue
        for node in root.iter(tag):
            if int(node.get(level_key, "1")) == target_level:
                return node.get(bullet_key)
    return None


def _odt_content_controls(content: ET.Element) -> list[ET.Element]:
    return list(
        content.iter(f"{{{ODF_NS['loext']}}}content-control")
    )


def _odt_length_mm100(value: str | None) -> int:
    if value is None:
        return 0
    match = re.fullmatch(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))(cm|mm|in|pt)", value)
    if match is None:
        raise IntentObservationError(f"unsupported ODF length: {value!r}")
    factor = {"cm": 1000.0, "mm": 100.0, "in": 2540.0, "pt": 2540.0 / 72.0}[
        match.group(2)
    ]
    return int(round(float(match.group(1)) * factor))


def _odt_paragraph_metric_state(
    content: ET.Element, styles: ET.Element | None, paragraph_index: int
) -> dict[str, Any]:
    paragraph_tags = {f"{{{ODF_NS['text']}}}p", f"{{{ODF_NS['text']}}}h"}
    paragraphs = [node for node in content.iter() if node.tag in paragraph_tags]
    if paragraph_index < 0 or paragraph_index >= len(paragraphs):
        raise IntentObservationError("paragraph index does not exist")
    paragraph = paragraphs[paragraph_index]
    style_name = paragraph.get(f"{{{ODF_NS['text']}}}style-name", "")
    style_tag = f"{{{ODF_NS['style']}}}style"
    name_key = f"{{{ODF_NS['style']}}}name"
    properties_tag = f"{{{ODF_NS['style']}}}paragraph-properties"
    properties = None
    for root in (content, styles):
        if root is None:
            continue
        style_node = next(
            (node for node in root.iter(style_tag) if node.get(name_key) == style_name),
            None,
        )
        if style_node is not None:
            properties = next(
                (node for node in style_node if node.tag == properties_tag),
                None,
            )
            if properties is not None:
                break
    def length(name: str) -> int:
        return _odt_length_mm100(
            None if properties is None else properties.get(f"{{{ODF_NS['fo']}}}{name}")
        )
    return {
        "text": "".join(paragraph.itertext()),
        "paragraph.left_margin": length("margin-left"),
        "paragraph.right_margin": length("margin-right"),
        "paragraph.top_margin": length("margin-top"),
        "paragraph.bottom_margin": length("margin-bottom"),
        "paragraph.first_line_indent": length("text-indent"),
    }


def _odt_paragraph_style_parent(
    content: ET.Element,
    styles: ET.Element | None,
    style_name: str,
) -> str:
    style_tag = f"{{{ODF_NS['style']}}}style"
    name_key = f"{{{ODF_NS['style']}}}name"
    display_key = f"{{{ODF_NS['style']}}}display-name"
    family_key = f"{{{ODF_NS['style']}}}family"
    parent_key = f"{{{ODF_NS['style']}}}parent-style-name"
    nodes = [
        node
        for root in (content, styles)
        if root is not None
        for node in root.iter(style_tag)
        if node.get(family_key) == "paragraph"
    ]
    style = next(
        (
            node
            for node in nodes
            if node.get(display_key, node.get(name_key, "")) == style_name
            or node.get(name_key) == style_name
        ),
        None,
    )
    if style is None:
        raise IntentObservationError(f"ODT paragraph style does not exist: {style_name}")
    parent_name = str(style.get(parent_key, ""))
    parent = next(
        (node for node in nodes if node.get(name_key) == parent_name),
        None,
    )
    return str(
        parent.get(display_key, parent_name) if parent is not None else parent_name
    )


def _odt_notes(content: ET.Element, note_type: str) -> list[str]:
    normalized_type = note_type.lower().removesuffix("s")
    if normalized_type not in {"footnote", "endnote"}:
        raise IntentObservationError(
            "ODF note collection must be footnotes or endnotes"
        )
    note_tag = f"{{{ODF_NS['text']}}}note"
    note_class = f"{{{ODF_NS['text']}}}note-class"
    note_body = f"{{{ODF_NS['text']}}}note-body"
    paragraph_tags = {
        f"{{{ODF_NS['text']}}}p",
        f"{{{ODF_NS['text']}}}h",
    }
    values: list[str] = []
    for note in content.iter(note_tag):
        if note.get(note_class) != normalized_type:
            continue
        body = next((child for child in note if child.tag == note_body), None)
        if body is None:
            values.append("")
            continue
        paragraphs = [
            "".join(node.itertext())
            for node in body.iter()
            if node.tag in paragraph_tags
        ]
        values.append("\n".join(paragraphs) if paragraphs else "".join(body.itertext()))
    return values


def _odt_shape_count(content: ET.Element) -> int:
    shape_names = {
        "connector",
        "custom-shape",
        "ellipse",
        "frame",
        "g",
        "line",
        "measure",
        "path",
        "polygon",
        "polyline",
        "rect",
    }
    prefix = "{" + ODF_NS["draw"] + "}"
    return sum(
        1
        for node in content.iter()
        if node.tag.startswith(prefix) and node.tag[len(prefix) :] in shape_names
    )


def _odt_embedded_object_count(content: ET.Element) -> int:
    object_tags = {
        f"{{{ODF_NS['draw']}}}object",
        f"{{{ODF_NS['draw']}}}object-ole",
        f"{{{ODF_NS['draw']}}}plugin",
    }
    return sum(1 for node in content.iter() if node.tag in object_tags)


def _odt_qr_code_state(content: ET.Element, index: int) -> dict[str, Any]:
    if index < 0:
        raise IntentObservationError("QR-code index must be non-negative")
    tag = f"{{{ODF_NS['loext']}}}qrcode"
    nodes = list(content.iter(tag))
    if index >= len(nodes):
        raise IntentObservationError(f"QR-code object {index} does not exist")
    node = nodes[index]
    error_name = node.get(
        f"{{{ODF_NS['loext']}}}qrcode-errorcorrection", "high"
    )
    error_value = {"low": 1, "medium": 2, "quartile": 3, "high": 4}.get(
        error_name
    )
    if error_value is None:
        raise IntentObservationError(
            f"unsupported persisted QR error correction: {error_name}"
        )
    return {
        "payload": node.get(f"{{{ODF_NS['office']}}}string-value", ""),
        "error_correction": error_value,
        "border": int(node.get(f"{{{ODF_NS['loext']}}}qrcode-border", "0")),
    }


def _odt_signature_line_state(content: ET.Element, index: int) -> dict[str, Any]:
    if index < 0:
        raise IntentObservationError("signature-line index must be non-negative")
    tag = f"{{{ODF_NS['loext']}}}signatureline"
    nodes = list(content.iter(tag))
    if index >= len(nodes):
        raise IntentObservationError(f"signature line {index} does not exist")
    node = nodes[index]
    attr = lambda name: node.get(f"{{{ODF_NS['loext']}}}{name}", "")
    return {
        "SignatureLineSuggestedSignerName": attr("suggested-signer-name"),
        "SignatureLineSuggestedSignerTitle": attr("suggested-signer-title"),
        "SignatureLineSuggestedSignerEmail": attr("suggested-signer-email"),
        "SignatureLineSigningInstructions": attr("signing-instructions"),
        "SignatureLineShowSignDate": attr("show-sign-date") == "true",
        "SignatureLineCanAddComment": attr("can-add-comment") == "true",
    }


def _odt_document_index_count(content: ET.Element) -> int:
    index_names = {
        "alphabetical-index",
        "bibliography",
        "illustration-index",
        "object-index",
        "table-index",
        "table-of-content",
        "user-index",
    }
    prefix = "{" + ODF_NS["text"] + "}"
    return sum(
        1
        for node in content.iter()
        if node.tag.startswith(prefix) and node.tag[len(prefix) :] in index_names
    )


def _odt_tracked_change_count(content: ET.Element) -> int:
    changed_region = f"{{{ODF_NS['text']}}}changed-region"
    return sum(1 for _ in content.iter(changed_region))


def _odt_text_frames(content: ET.Element) -> list[str]:
    text_box_tag = f"{{{ODF_NS['draw']}}}text-box"
    paragraph_tags = {
        f"{{{ODF_NS['text']}}}p",
        f"{{{ODF_NS['text']}}}h",
    }
    frames: list[str] = []
    for text_box in content.iter(text_box_tag):
        paragraphs = [
            "".join(node.itertext())
            for node in text_box.iter()
            if node.tag in paragraph_tags
        ]
        frames.append("\n".join(paragraphs))
    return frames


def observe_artifact_channel(
    artifact: Path, channel: dict[str, Any]
) -> dict[str, Any]:
    channel = normalize_gui_observer_channel(channel)
    observer = channel["observer"]
    projection = channel["projection"]
    arguments = _typed_arguments(channel)
    if not artifact_channel_supported(channel):
        raise IntentObservationError(
            f"observer has no ODT representation: {observer}.{projection}"
        )
    if observer in {
        "document_layout",
        "document_properties",
        "inspect_document_layout",
        "inspect_writer_document",
        "inspect_document",
    } and projection == "page_count":
        return {"page_count": _odt_page_count(artifact)}
    if observer == "inspect_document" and projection == "is_read_only":
        return {"is_read_only": _odt_load_readonly(artifact)}
    content, styles = _odt_roots(artifact)
    paragraphs = _odt_paragraphs(content)
    if observer == "inspect_document_links":
        links = _odp_external_image_links(artifact)
        if projection == "link_count":
            return {"link_count": len(links)}
        index = int(arguments.get("link_index", 0))
        if index < 0 or index >= len(links):
            return {"link_index": index, "exists": False, "target_path": None}
        return {
            "link_index": index,
            "exists": True,
            "target_path": links[index],
        }
    if observer == "inspect_document_properties" and projection == "is_readonly":
        return {"is_readonly": _odt_load_readonly(artifact)}
    if observer == "document_endnotes":
        return {"count": len(_odt_notes(content, "endnote"))}
    if observer in {"document_footnotes", "parse_footnotes"}:
        notes = _odt_notes(content, "footnote")
        if projection in {"count", "has_elements"}:
            return {
                projection: len(notes) if projection == "count" else bool(notes)
            }
        index = int(arguments.get("index", 0))
        if index < 0:
            raise IntentObservationError("footnote index must be non-negative")
        if index >= len(notes):
            return {"index": index, "exists": False, projection: None}
        return {projection: notes[index]}
    if observer == "parse_writer_notes":
        note_type = str(arguments.get("note_type", ""))
        return {"count": len(_odt_notes(content, note_type))}
    if observer == "inspect_writer_document" and projection == "text":
        collection = str(arguments.get("collection", "")).lower()
        notes = _odt_notes(content, collection)
        index = int(arguments.get("index", 0))
        if index < 0:
            raise IntentObservationError("Writer note index must be non-negative")
        if index >= len(notes):
            return {
                "collection": collection,
                "index": index,
                "exists": False,
                "text": None,
            }
        return {
            "collection": collection,
            "index": index,
            "exists": True,
            "text": notes[index],
        }
    if observer == "writer_document_model" and projection == "text" and (
        "paragraph_index" in arguments
    ):
        index = int(arguments["paragraph_index"])
        if index < 0 or index >= len(paragraphs):
            return {"paragraph_index": index, "exists": False, "text": None}
        return {"paragraph_index": index, "exists": True, "text": paragraphs[index]}
    if observer == "writer_document_model" and projection == "list_label":
        index = int(arguments.get("paragraph_index", 0))
        labels = _odt_list_labels(content, styles)
        return {
            "paragraph_index": index,
            "exists": index in labels,
            "list_label": labels.get(index),
        }
    if observer == "writer_document_model" and projection in {
        "text",
        "text_frames[0].text.string",
    }:
        frames = _odt_text_frames(content)
        index = int(
            arguments.get(
                "frame_index",
                arguments.get("text_frame_index", 0),
            )
        )
        if index < 0:
            raise IntentObservationError("text-frame index must be non-negative")
        if index >= len(frames):
            return {"frame_index": index, "exists": False, projection: None}
        value = frames[index]
        if arguments.get("line_ending_normalization") in {
            "crlf_to_lf",
            "replace_crlf_with_lf",
        }:
            value = value.replace("\r\n", "\n")
        return {"frame_index": index, "exists": True, projection: value}
    if observer == "inspect_draw_page" and projection == "object_count":
        page_index = int(arguments.get("page", arguments.get("page_index", 0)))
        if page_index != 0:
            raise IntentObservationError(
                "Writer ODT artifacts expose exactly one draw page"
            )
        return {"object_count": _odt_shape_count(content)}
    if observer == "inspect_document_embedded_objects" and projection == "count":
        return {"count": _odt_embedded_object_count(content)}
    if observer == "inspect_document_qr_code":
        index = int(arguments.get("draw_object_index", 0))
        state = _odt_qr_code_state(content, index)
        return {projection: state[projection]}
    if observer == "inspect_draw_page_object":
        index = int(arguments.get("object_index", 0))
        state = _odt_signature_line_state(content, index)
        if projection not in state:
            raise IntentObservationError(
                f"unsupported persisted signature-line projection: {projection}"
            )
        return {projection: state[projection]}
    if observer == "inspect_document_indexes" and projection == "count":
        return {"count": _odt_document_index_count(content)}
    if observer in {"inspect_document_redlines", "observe_tracked_changes"}:
        return {projection: _odt_tracked_change_count(content)}
    if observer == "parse_tables":
        cell_names = arguments.get("cell_names", [])
        if not isinstance(cell_names, list) or not all(
            isinstance(name, str) and name for name in cell_names
        ):
            raise IntentObservationError(
                "parse_tables cell_names must be a list of non-empty strings"
            )
        table_index = int(
            arguments.get("table", arguments.get("table_index", 0))
        )
        state = _odt_table_state(content)
        if projection == "count":
            return {"count": state["count"]}
        if projection == "table":
            if table_index < 0:
                raise IntentObservationError("table index must be non-negative")
            if table_index >= state["count"]:
                return _missing_index_state("table", table_index, projection)
            return _odt_table_state(
                content,
                table_index=table_index,
                cell_names=cell_names,
            )
        if projection in {"rows.count", "columns.count"}:
            requested_index = int(
                arguments.get("table", arguments.get("table_index", 0))
            )
            if requested_index < 0 or requested_index >= state["count"]:
                if requested_index < 0:
                    raise IntentObservationError(
                        "table index must be non-negative"
                    )
                return _missing_index_state(
                    "table", requested_index, projection
                )
            dimension = projection.split(".", 1)[0]
            return {
                "table": requested_index,
                projection: int(state["tables"][requested_index][dimension]),
            }
        if projection in {"cells", "name", "background_color_hex"}:
            if table_index < 0:
                raise IntentObservationError("table index must be non-negative")
            if table_index >= state["count"]:
                return _missing_index_state("table", table_index, projection)
        raise IntentObservationError(
            f"unsupported table projection: {projection}"
        )
    if observer in {"writer_document_text", "parse_document_text"}:
        text = "\n".join(paragraphs)
        if observer == "parse_document_text" and arguments.get(
            "line_ending_normalization"
        ) == "replace_crlf_with_lf":
            text = text.replace("\r\n", "\n")
        key = "normalized_text" if observer == "parse_document_text" else "text"
        return {key: text}
    if observer in {"get_document_text", "read_document_text"}:
        text = "\n".join(paragraphs)
        if arguments.get("normalize_line_endings") is True:
            text = text.replace("\r\n", "\n")
        return {projection: text}
    if observer == "document_text":
        text = "\n".join(paragraphs)
        start = int(arguments.get("start", arguments.get("start_offset", 0)))
        end = int(arguments.get("end", arguments.get("end_offset", len(text))))
        return {"substring": text[start:end]}
    if observer == "read_paragraph_numbering_level":
        level_index = int(arguments.get("level_index", 0))
        if level_index < 0:
            raise IntentObservationError("numbering level must be non-negative")
        return {
            "bullet_char": _odt_bullet_character(
                content, styles, level_index
            )
        }
    if observer == "parse_comments":
        if projection != "resolved":
            raise IntentObservationError(
                f"unsupported persisted comment projection: {projection}"
            )
        comments = [
            field
            for field, service in _odt_text_fields(content)
            if service == "com.sun.star.text.TextField.Annotation"
        ]
        raw_index = arguments.get("comment_index", arguments.get("index"))
        if raw_index is None:
            comment_id = str(arguments.get("comment_id", ""))
            match = re.fullmatch(r"Comment([1-9][0-9]*)", comment_id)
            raw_index = int(match.group(1)) - 1 if match is not None else 0
        index = int(raw_index)
        if index < 0 or index >= len(comments):
            return {"index": index, "exists": False, "resolved": None}
        resolved_key = f"{{{ODF_NS['loext']}}}resolved"
        return {
            "index": index,
            "exists": True,
            "resolved": (
                "true"
                if comments[index].get(resolved_key, "false").lower() == "true"
                else "false"
            ),
        }
    if observer in {"inspect_text_field", "inspect_text_fields", "parse_text_fields"}:
        if projection == "each_matching_field.value":
            property_name = str(arguments.get("field_name", ""))
            if property_name != "LocalURL":
                raise IntentObservationError(
                    "persisted matching-field observation supports LocalURL"
                )
            tag = f"{{{ODF_NS['text']}}}bibliography-mark"
            attribute = f"{{{ODF_NS['loext']}}}local-url"
            return {
                "each_matching_field.value": [
                    node.get(attribute, "") for node in content.iter(tag)
                ]
            }
        fields = _odt_text_fields(content)
        service_filter = arguments.get("service")
        if service_filter is not None:
            fields = [item for item in fields if item[1] == service_filter]
        if projection in {"count", "has_elements", "has_more_elements"}:
            return {
                projection: (
                    len(fields) if projection == "count" else bool(fields)
                )
            }
        index = int(arguments.get("index", 0))
        if index < 0:
            raise IntentObservationError("text-field index must be non-negative")
        if index >= len(fields):
            return {"index": index, "exists": False, projection: None}
        field, service = fields[index]
        if projection in {"content", "text", "value"}:
            if service == "com.sun.star.text.TextField.Annotation":
                paragraph_tag = f"{{{ODF_NS['text']}}}p"
                value = "\n".join(
                    "".join(node.itertext())
                    for node in field.iter(paragraph_tag)
                )
            else:
                value = "".join(field.itertext())
            return {projection: value}
        if projection == "author_trimmed":
            creator = field.find(f"{{{ODF_NS['dc']}}}creator")
            return {
                "author_trimmed": (
                    "" if creator is None else "".join(creator.itertext()).strip()
                )
            }
        if projection == "supports_service":
            return {
                "supports_service": service == str(arguments.get("service", ""))
            }
    if observer == "inspect_content_control":
        controls = _odt_content_controls(content)
        index = int(arguments.get("index", 0))
        if index < 0:
            raise IntentObservationError("content-control index must be non-negative")
        if index >= len(controls):
            return {"index": index, "exists": False, projection: None}
        attribute = {
            "alias": "alias",
            "tag": "tag",
            "tab_index": "tab-index",
        }[projection]
        raw = controls[index].get(f"{{{ODF_NS['loext']}}}{attribute}")
        return {
            "index": index,
            "exists": True,
            projection: (
                int(raw) if projection == "tab_index" and raw is not None else raw
            ),
        }
    if observer == "inspect_paragraph_style_properties":
        style_name = str(arguments.get("style_name", ""))
        if not style_name or projection != "parent_style":
            raise IntentObservationError(
                "persisted paragraph-style parent requires style_name"
            )
        return {
            "style_name": style_name,
            "parent_style": _odt_paragraph_style_parent(
                content, styles, style_name
            ),
        }
    if observer == "inspect_current_selection":
        state = _odt_paragraph_metric_state(
            content, styles, int(arguments.get("paragraph_index", 0))
        )
        return {projection: state[projection]}
    if observer == "parse_document":
        if not paragraphs:
            return {"exists": False, "first_text_element": None}
        return {"exists": True, "first_text_element": paragraphs[0]}
    if observer == "writer_tracked_changes":
        if projection != "pending_count":
            raise IntentObservationError(
                f"unsupported tracked-changes projection: {projection}"
            )
        changed_region = f"{{{ODF_NS['text']}}}changed-region"
        return {
            "pending_count": sum(
                1 for _ in content.iter(changed_region)
            )
        }
    if observer == "writer_page_style":
        style_name = str(arguments.get("style", "Standard"))
        if projection == "HeaderIsOn":
            return {
                "style": style_name,
                "HeaderIsOn": _odt_header_enabled(styles, style_name),
            }
        if projection in _ODT_PAGE_STYLE_TEXT_ELEMENTS:
            return {
                "style": style_name,
                projection: _odt_page_style_text(styles, style_name, projection),
            }
        raise IntentObservationError(
            f"unsupported persisted page-style projection: {projection}"
        )
    if observer == "page_style_header":
        side = str(arguments.get("page_side", "default")).lower()
        if side not in {"default", "first", "left", "right"}:
            raise IntentObservationError("unsupported page header side")
        style_name = str(arguments.get("page_style", "Standard"))
        exists, value = _odt_page_style_text(
            styles, style_name, f"header.{side}.text"
        )
        return {"exists": exists, "text": value}
    if observer == "inspect_page_style":
        style_name = str(
            arguments.get("style", arguments.get("page_style", "Standard"))
        )
        if projection == "value":
            property_name = str(arguments.get("property", ""))
            property_name = {
                "header_text": "HeaderText",
                "footer_text": "FooterText",
            }.get(property_name, property_name)
            if property_name == "GridDisplay":
                return {
                    "page_style": style_name,
                    "property": property_name,
                    "value": _odt_page_style_grid_display(styles, style_name),
                }
            if property_name not in {"HeaderText", "FooterText"}:
                raise IntentObservationError(
                    f"unsupported persisted page-style property: {property_name}"
                )
            area = "header" if property_name == "HeaderText" else "footer"
            return {
                "page_style": style_name,
                "property": property_name,
                "value": _odt_page_style_text_object(styles, style_name, area),
            }
        if projection in {"text", "text_object"}:
            region = str(arguments.get("region", "header")).lower()
            variant = str(arguments.get("variant", "default")).lower()
            projection_name = f"{region}.{variant}.text"
            if projection_name not in _ODT_PAGE_STYLE_TEXT_ELEMENTS:
                raise IntentObservationError(
                    f"unsupported persisted page-style text region: {projection_name}"
                )
            value = _odt_page_style_text(styles, style_name, projection_name)
            return {"page_style": style_name, projection: value}
        raise IntentObservationError(
            f"unsupported persisted page-style projection: {projection}"
        )
    if observer == "inspect_page_style_field_content":
        if projection != "first_element.text":
            raise IntentObservationError(
                f"unsupported persisted page-style-field projection: {projection}"
            )
        style_name = str(arguments.get("style", arguments.get("page_style", "Standard")))
        area = str(arguments.get("area", "")).lower()
        if area not in {"header", "footer"}:
            raise IntentObservationError(
                f"unsupported persisted page-style area: {area}"
            )
        exists, value = _odt_page_style_first_element_text(
            styles, style_name, area
        )
        return {
            "page_style": style_name,
            "exists": exists,
            "first_element.text": value,
        }
    if observer == "inspect_document_style_properties":
        if projection != "IsLandscape":
            raise IntentObservationError(
                f"unsupported persisted style projection: {projection}"
            )
        family_name = str(arguments.get("style_family", ""))
        style_name = str(arguments.get("style_name", ""))
        if family_name != "PageStyles" or not style_name:
            raise IntentObservationError(
                "persisted page-style observation requires PageStyles and a style name"
            )
        return {
            "style_family": family_name,
            "style_name": style_name,
            "IsLandscape": _odt_page_style_is_landscape(styles, style_name),
        }
    if observer == "document_style_properties":
        family_name = str(arguments.get("style_family", ""))
        style_name = str(arguments.get("style_name", ""))
        property_name = str(arguments.get("property", ""))
        if (
            projection != "hex_value"
            or family_name != "PageStyles"
            or property_name not in {"BackColor", "FillColor"}
            or not style_name
        ):
            raise IntentObservationError(
                "unsupported persisted document-style property observation"
            )
        return {
            "hex_value": _odt_page_style_background_hex(styles, style_name)
        }
    if observer == "parse_draw_page":
        return {"shape_count": _odt_shape_count(content)}
    if observer == "parse_paragraphs":
        return {"count": len(paragraphs), "paragraphs": paragraphs}
    raise IntentObservationError(f"unsupported artifact observer: {observer}")


def observe_state_vector(
    channels: list[dict[str, Any]],
    observer: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    results = []
    for channel in channels:
        base = {
            "checkpoint_id": channel["checkpoint_id"],
            "observer": channel["observer"],
            "projection": channel["projection"],
            "arguments": deepcopy(channel.get("arguments", [])),
        }
        try:
            state = observer(channel)
        except Exception as error:
            results.append(
                {
                    **base,
                    "status": "observation_failed",
                    "state": None,
                    "failure_kind": getattr(
                        error, "kind", "channel_observation_failed"
                    ),
                    "error": f"{type(error).__name__}: {error}",
                }
            )
        else:
            results.append(
                {
                    **base,
                    "status": "observed",
                    "state": state,
                    "error": "",
                }
            )
    return {"schema_version": 1, "channels": results}


def state_vector_delta(
    before: dict[str, Any], after: dict[str, Any]
) -> dict[str, Any]:
    before_channels = before["channels"]
    after_channels = after["channels"]
    if [item["checkpoint_id"] for item in before_channels] != [
        item["checkpoint_id"] for item in after_channels
    ]:
        raise IntentObservationError("state vectors changed checkpoint order")
    channels = []
    all_observed = True
    for old, new in zip(before_channels, after_channels, strict=True):
        observed = old["status"] == new["status"] == "observed"
        all_observed = all_observed and observed
        semantic_delta = None
        if (
            observed
            and is_document_object_state(old["state"])
            and is_document_object_state(new["state"])
        ):
            semantic_delta = document_object_state_delta(
                old["state"], new["state"]
            )
        channels.append(
            {
                "checkpoint_id": old["checkpoint_id"],
                "status": "compared" if observed else "not_compared",
                "changed": (old["state"] != new["state"]) if observed else None,
                "before": deepcopy(old["state"]),
                "after": deepcopy(new["state"]),
                "semantic_delta": semantic_delta,
            }
        )
    return {
        "schema_version": 1,
        "status": "complete" if all_observed else "incomplete",
        "identity_transition": (
            all(not item["changed"] for item in channels) if all_observed else None
        ),
        "channels": channels,
    }


def _frame_symbol(frame: FrameType) -> str:
    owner = frame.f_locals.get("self")
    class_name = type(owner).__name__ if owner is not None else ""
    return f"{class_name}.{frame.f_code.co_name}" if class_name else frame.f_code.co_name


class RestrictedLineObserver:
    def __init__(
        self,
        materialized_plan: dict[str, Any],
        snapshotter: Callable[[FrameType, list[dict[str, Any]]], dict[str, Any]]
        | None = None,
        journal_path: Path | None = None,
        artifact_directory: Path | None = None,
        artifact_exporter: Callable[[FrameType, Path], None] | None = None,
        artifact_phases: Iterable[str] = ("pre", "post"),
    ) -> None:
        self.plan = deepcopy(materialized_plan)
        self.source_path = Path(self.plan["source_path"]).resolve()
        digest = hashlib.sha256(self.source_path.read_bytes()).hexdigest()
        if digest != self.plan.get("source_sha256"):
            raise IntentObservationError("materialized observation source hash changed")
        self.snapshotter = snapshotter or (
            lambda frame, channels: observe_gui_state_vector(frame, channels)
        )
        self.journal_path = journal_path
        self.artifact_directory = (
            artifact_directory.resolve()
            if artifact_directory is not None
            else None
        )
        self.artifact_exporter = (
            artifact_exporter or export_gui_document_snapshot
        )
        self._uses_default_artifact_exporter = artifact_exporter is None
        self.artifact_phases = frozenset(artifact_phases)
        unsupported_phases = self.artifact_phases - {"pre", "post"}
        if unsupported_phases:
            raise ValueError(
                f"unsupported artifact phases: {sorted(unsupported_phases)}"
            )
        self.events: list[dict[str, Any]] = []
        self._captured: set[tuple[str, str]] = set()
        self._entered_post_ranges: set[tuple[str, str]] = set()
        self._unhandled_exception_frames: set[int] = set()
        self._previous_trace: Any = None
        self._code_is_source: dict[CodeType, bool] = {}
        self._target_symbols = {self.plan.get("selected_test_symbol", "")}
        for item in self.plan["plans"]:
            if item["status"] != "planned":
                continue
            self._target_symbols.update(
                {
                    item["pre_anchor"]["symbol"],
                    item["post_anchor"]["symbol"],
                }
            )
        self._target_symbols.discard("")
        self._progress: dict[str, dict[str, Any]] = {
            symbol: {
                "call_events": 0,
                "line_events": 0,
                "return_events": 0,
                "exception_events": 0,
                "first_line": None,
                "last_line": None,
                "returned": False,
            }
            for symbol in sorted(self._target_symbols)
        }
        self.persistence_errors: list[str] = []

    @staticmethod
    def _matches(frame: FrameType, anchor: dict[str, Any], source_path: Path) -> bool:
        try:
            frame_path = Path(frame.f_code.co_filename).resolve()
        except OSError:
            return False
        return (
            frame_path == source_path
            and anchor["start_line"] <= frame.f_lineno <= anchor["end_line"]
            and _frame_symbol(frame) == anchor["symbol"]
        )

    def _is_source_code(self, code: CodeType) -> bool:
        cached = self._code_is_source.get(code)
        if cached is not None:
            return cached
        try:
            matched = Path(code.co_filename).resolve() == self.source_path
        except OSError:
            matched = False
        self._code_is_source[code] = matched
        return matched

    def _is_target_frame(self, frame: FrameType) -> bool:
        return self._is_source_code(frame.f_code) and _frame_symbol(
            frame
        ) in self._target_symbols

    def _record_progress(self, frame: FrameType, event: str) -> None:
        symbol = _frame_symbol(frame)
        progress = self._progress.setdefault(
            symbol,
            {
                "call_events": 0,
                "line_events": 0,
                "return_events": 0,
                "exception_events": 0,
                "first_line": None,
                "last_line": None,
                "returned": False,
            },
        )
        key = event + "_events"
        if key in progress:
            progress[key] += 1
        if event == "line":
            if progress["first_line"] is None:
                progress["first_line"] = frame.f_lineno
            progress["last_line"] = frame.f_lineno
        elif event == "return":
            progress["returned"] = True

    def _capture(
        self,
        frame: FrameType,
        item: dict[str, Any],
        phase: str,
        key: str,
        *,
        match_mode: str,
    ) -> None:
        identity = (item["intent_id"], phase)
        self._captured.add(identity)
        try:
            state = self.snapshotter(frame, item["observer_channels"])
            status = "captured"
            error = ""
        except Exception as exc:
            state = None
            status = "capture_failed"
            error = f"{type(exc).__name__}: {exc}"
        artifact = None
        artifact_error = ""
        if (
            status == "captured"
            and self.artifact_directory is not None
            and phase in self.artifact_phases
        ):
            safe_intent = _SAFE_ARTIFACT_COMPONENT.sub(
                "_", item["intent_id"]
            ).strip("_")
            try:
                suffix = (
                    gui_document_snapshot_suffix(frame)
                    if self._uses_default_artifact_exporter
                    else ".odt"
                )
                target = self.artifact_directory / f"{safe_intent}_{phase}{suffix}"
                self.artifact_exporter(frame, target)
                artifact = str(target.resolve())
            except Exception as exc:
                artifact_error = f"{type(exc).__name__}: {exc}"
        self.events.append(
            {
                "intent_id": item["intent_id"],
                "phase": phase,
                "status": status,
                "source_line": frame.f_lineno,
                "source_symbol": _frame_symbol(frame),
                "anchor": {
                    "symbol": item[key]["symbol"],
                    "start_line": item[key]["start_line"],
                    "end_line": item[key]["end_line"],
                    "match_mode": match_mode,
                },
                "state_vector": state,
                "error": error,
                "artifact": artifact,
                "artifact_error": artifact_error,
            }
        )
        self._flush_best_effort()

    def _capture_line(self, frame: FrameType) -> None:
        for item in self.plan["plans"]:
            if item["status"] != "planned":
                continue
            for phase, key in (("pre", "pre_anchor"), ("post", "post_anchor")):
                identity = (item["intent_id"], phase)
                if identity in self._captured:
                    continue
                matches = self._matches(frame, item[key], self.source_path)
                if phase == "post" and item[key].get("event") == "after_range":
                    if matches:
                        self._entered_post_ranges.add(identity)
                        continue
                    if (
                        identity in self._entered_post_ranges
                        and self._is_source_code(frame.f_code)
                        and _frame_symbol(frame) == item[key]["symbol"]
                    ):
                        self._capture(
                            frame,
                            item,
                            phase,
                            key,
                            match_mode="first_executed_line_after_range",
                        )
                    continue
                if phase == "post" and item[key].get("event") == "before_assertion":
                    anchor = item[key]
                    if (
                        self._is_source_code(frame.f_code)
                        and _frame_symbol(frame) == anchor["symbol"]
                        and frame.f_lineno == anchor.get("capture_line")
                    ):
                        self._capture(
                            frame,
                            item,
                            phase,
                            key,
                            match_mode="before_final_assertion",
                        )
                    continue
                if matches:
                    self._capture(
                        frame,
                        item,
                        phase,
                        key,
                        match_mode="first_executed_line_in_range",
                    )

    def _capture_normal_return(self, frame: FrameType) -> None:
        symbol = _frame_symbol(frame)
        for item in self.plan["plans"]:
            if item["status"] != "planned":
                continue
            pre_identity = (item["intent_id"], "pre")
            post_identity = (item["intent_id"], "post")
            if pre_identity not in self._captured or post_identity in self._captured:
                continue
            if (
                item["pre_anchor"]["symbol"] == symbol
                and item["post_anchor"]["symbol"] == symbol
            ):
                self._capture(
                    frame,
                    item,
                    "post",
                    "post_anchor",
                    match_mode="normal_function_return_after_pre_anchor",
                )

    def _trace_target_frame(self, frame: FrameType, event: str, arg: Any) -> Any:
        del arg
        if not self._is_target_frame(frame):
            return None
        self._record_progress(frame, event)
        frame_id = id(frame)
        if event == "exception":
            self._unhandled_exception_frames.add(frame_id)
        elif event == "line":
            self._unhandled_exception_frames.discard(frame_id)
            self._capture_line(frame)
        elif event == "return":
            if frame_id not in self._unhandled_exception_frames:
                self._capture_normal_return(frame)
            self._unhandled_exception_frames.discard(frame_id)
        return self._trace_target_frame

    def trace(self, frame: FrameType, event: str, arg: Any) -> Any:
        del arg
        if event != "call" or not self._is_target_frame(frame):
            return None
        self._record_progress(frame, event)
        return self._trace_target_frame

    def install(self) -> None:
        self._previous_trace = sys.gettrace()
        self._flush_best_effort()
        sys.settrace(self.trace)

    def uninstall(self) -> None:
        sys.settrace(self._previous_trace)

    @staticmethod
    def _anchor_diagnostic(
        item: dict[str, Any], phase: str, event: dict[str, Any] | None
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        anchor = item[phase + "_anchor"]
        base = {
            "phase": phase,
            "symbol": anchor["symbol"],
            "start_line": anchor["start_line"],
            "end_line": anchor["end_line"],
            "match_mode": (
                event.get("anchor", {}).get(
                    "match_mode", "first_executed_line_in_range"
                )
                if event
                else "first_executed_line_in_range"
            ),
            "matched_line": event.get("source_line") if event else None,
        }
        if event is None:
            detail = (
                f"{phase} anchor not reached: {anchor['symbol']} "
                f"lines {anchor['start_line']}-{anchor['end_line']}"
            )
            return (
                {**base, "status": "anchor_not_reached", "detail": detail},
                [{"phase": phase, "kind": "anchor_not_reached", "detail": detail}],
            )
        if event["status"] != "captured":
            detail = event.get("error") or f"{phase} snapshot failed"
            return (
                {**base, "status": "snapshot_failed", "detail": detail},
                [{"phase": phase, "kind": "snapshot_failed", "detail": detail}],
            )
        vector = event.get("state_vector")
        channels = vector.get("channels", []) if isinstance(vector, dict) else []
        failed_channels = [
            channel for channel in channels if channel.get("status") != "observed"
        ]
        failed = [
            channel.get("checkpoint_id", "unknown")
            for channel in failed_channels
        ]
        if not isinstance(vector, dict) or not channels or failed:
            detail = (
                f"{phase} channel observation failed: "
                + ", ".join(failed or ["missing state vector"])
            )
            return (
                {
                    **base,
                    "status": "channel_observation_failed",
                    "detail": detail,
                },
                (
                    [
                        {
                            "phase": phase,
                            "kind": str(
                                channel.get(
                                    "failure_kind",
                                    "channel_observation_failed",
                                )
                            ),
                            "checkpoint_id": channel.get(
                                "checkpoint_id", "unknown"
                            ),
                            "detail": channel.get("error") or detail,
                        }
                        for channel in failed_channels
                    ]
                    if failed_channels
                    else [
                        {
                            "phase": phase,
                            "kind": "channel_observation_failed",
                            "detail": detail,
                        }
                    ]
                ),
            )
        return ({**base, "status": "captured", "detail": ""}, [])

    def result(self) -> dict[str, Any]:
        indexed = {
            (event["intent_id"], event["phase"]): event for event in self.events
        }
        intents = []
        for item in self.plan["plans"]:
            if item["status"] != "planned":
                intents.append(
                    {
                        "intent_id": item["intent_id"],
                        "status": item["status"],
                        "failure_reason": item["failure_reason"],
                        "pre_state": None,
                        "post_state": None,
                        "pre_artifact": None,
                        "post_artifact": None,
                        "artifact_errors": [],
                        "delta": None,
                        "anchor_diagnostics": None,
                        "evidence_gaps": [],
                    }
                )
                continue
            pre = indexed.get((item["intent_id"], "pre"))
            post = indexed.get((item["intent_id"], "post"))
            pre_diagnostic, pre_gaps = self._anchor_diagnostic(item, "pre", pre)
            post_diagnostic, post_gaps = self._anchor_diagnostic(
                item, "post", post
            )
            gaps = [*pre_gaps, *post_gaps]
            complete = not gaps
            delta = (
                state_vector_delta(pre["state_vector"], post["state_vector"])
                if complete
                else None
            )
            if delta is not None and delta["status"] != "complete":
                complete = False
                gaps.append(
                    {
                        "phase": "comparison",
                        "kind": "state_comparison_incomplete",
                        "detail": "pre/post state vectors could not be fully compared",
                    }
                )
            intents.append(
                {
                    "intent_id": item["intent_id"],
                    "status": "evidence_complete" if complete else "evidence_incomplete",
                    "failure_reason": "" if complete else "; ".join(
                        gap["detail"] for gap in gaps
                    ),
                    "pre_state": deepcopy(pre["state_vector"]) if pre else None,
                    "post_state": deepcopy(post["state_vector"]) if post else None,
                    "pre_artifact": pre.get("artifact") if pre else None,
                    "post_artifact": post.get("artifact") if post else None,
                    "artifact_errors": [
                        event["artifact_error"]
                        for event in (pre, post)
                        if event and event.get("artifact_error")
                    ],
                    "delta": delta,
                    "anchor_diagnostics": {
                        "pre": pre_diagnostic,
                        "post": post_diagnostic,
                    },
                    "evidence_gaps": gaps,
                }
            )
        planned = [
            item
            for item in intents
            if item["status"] in {"evidence_complete", "evidence_incomplete"}
        ]
        gap_counts: dict[str, int] = {}
        for item in planned:
            for gap in item["evidence_gaps"]:
                kind = gap["kind"]
                gap_counts[kind] = gap_counts.get(kind, 0) + 1
        diagnostics = [
            diagnostic
            for item in planned
            for diagnostic in (item["anchor_diagnostics"] or {}).values()
        ]
        return {
            "schema_version": 2,
            "task_id": self.plan["task_id"],
            "source_path": str(self.source_path),
            "source_sha256": self.plan["source_sha256"],
            "source_test_unchanged": True,
            "artifact_policy": {
                "exported_phases": sorted(self.artifact_phases),
                "pre_artifact_role": "cli_seed",
                "post_state_role": "semantic_equivalence",
            },
            "intents": intents,
            "events": deepcopy(self.events),
            "trace_summary": {
                "mode": "target_source_symbols_only",
                "target_symbols": sorted(self._target_symbols),
                "symbols": deepcopy(self._progress),
            },
            "metrics": {
                "intents": len(intents),
                "planned_intents": len(planned),
                "complete_intents": sum(
                    item["status"] == "evidence_complete" for item in planned
                ),
                "incomplete_intents": sum(
                    item["status"] == "evidence_incomplete" for item in planned
                ),
                "anchors": len(diagnostics),
                "anchors_reached": sum(
                    item["matched_line"] is not None for item in diagnostics
                ),
                "anchors_fully_observed": sum(
                    item["status"] == "captured" for item in diagnostics
                ),
                "gap_counts": gap_counts,
            },
            "persistence_errors": list(self.persistence_errors),
        }

    def _write_result_atomic(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(
            json.dumps(self.result(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)

    def _flush_best_effort(self) -> None:
        if self.journal_path is None:
            return
        try:
            self._write_result_atomic(self.journal_path)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            if message not in self.persistence_errors:
                self.persistence_errors.append(message)

    def write_result(self, path: Path) -> bool:
        try:
            self._write_result_atomic(path)
        except Exception as exc:
            message = f"{type(exc).__name__}: {exc}"
            if message not in self.persistence_errors:
                self.persistence_errors.append(message)
            return False
        return True
