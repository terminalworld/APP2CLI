from __future__ import annotations

import hashlib
from html import escape
import math
import os
from pathlib import Path
from pathlib import PurePosixPath
import re
import shutil
import tempfile
import uuid
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Callable, Mapping

from generation_pipeline.app_connectors import (
    AppConnector,
    ConnectorError,
    ConnectorRecord,
    SAME_APP_BACKEND,
)
from generation_pipeline.barcode_svg import BarcodeGenerationError, generate_barcode_svg
from generation_pipeline.document_object_state import observe_document_object_properties
from generation_pipeline.uno_property_plan import (
    GENERIC_CAPABILITY,
    GENERIC_OBSERVER,
    execute_uno_property_plan,
    observe_uno_property_plan,
    reflect_uno_properties,
)


SCRIPT_URI = (
    "vnd.sun.star.script:LibreLogo|LibreLogo.py$%s"
    "?language=Python&location=share"
)
ALIGNMENTS = {"left": 0, "right": 1, "justify": 2, "center": 3}
ALIGNMENT_NAMES = {value: key for key, value in ALIGNMENTS.items()}
ORDINAL_INDICES = {
    "first": 0,
    "second": 1,
    "third": 2,
    "fourth": 3,
    "fifth": 4,
    "sixth": 5,
    "seventh": 6,
    "eighth": 7,
    "ninth": 8,
    "tenth": 9,
}
NUMBERING_TYPE_CHAR_SPECIAL = 6
DEFAULT_SHAPE_FILL_COLOR = 0x729FCF
EMBEDDED_OBJECT_CLSIDS = {
    "chart": "12dcae26-281f-416f-a234-c3086127382e",
    "spreadsheet": "47bbb4cb-ce4c-4e80-a591-42d9ae74950f",
}
CLASSIFICATION_META_TYPE = "urn:bails"
CLASSIFICATION_META_FILE = "tscp/bails.rdf"
CLASSIFICATION_PREFIX = "urn:bails:IntellectualProperty:"
PARAGRAPH_CLASSIFICATION_NAME = (
    "urn:bails:loext:paragraph:classification:name"
)
PARAGRAPH_CLASSIFICATION_VALUE = (
    "urn:bails:loext:paragraph:classification:value"
)
PARAGRAPH_CLASSIFICATION_ABBREVIATION = (
    "urn:bails:loext:paragraph:classification:abbreviation"
)
PARAGRAPH_CLASSIFICATION_FIELDS = (
    "urn:bails:loext:paragraph:classification:fields"
)
ODF_FORMDATE = "vnd.oasis.opendocument.field.FORMDATE"
ODF_FORMDATE_DATEFORMAT = "DateField_DateFormat"
ODF_FORMDATE_DATEFORMAT_LANGUAGE = "DateField_DateFormat_Language"
ODF_FORMDATE_CURRENTDATE = "DateField_CurrentDate"
ODF_FORMDATE_CURRENTDATE_FORMAT = "YYYY-MM-DD"
ODF_FORMDROPDOWN = "vnd.oasis.opendocument.field.FORMDROPDOWN"
ODF_FORMDROPDOWN_LISTENTRY = "Dropdown_ListEntry"
ODF_FORMDROPDOWN_RESULT = "Dropdown_Selected"
DATE_FORMAT_INDEX_START = 20
DATE_FORMAT_INDEX_END = 38
DATE_FORMAT_PREVIEW_VALUE = 36495.5678935185
PAGE_WRITING_MODES = {
    "left-to-right (horizontal)": 0,
    "right-to-left (horizontal)": 1,
}
PAGE_STYLE_TEXT_PROPERTIES = {
    "header.default.text": "HeaderText",
    "header.first.text": "HeaderTextFirst",
    "header.left.text": "HeaderTextLeft",
    "header.right.text": "HeaderTextRight",
    "footer.default.text": "FooterText",
    "footer.first.text": "FooterTextFirst",
    "footer.left.text": "FooterTextLeft",
    "footer.right.text": "FooterTextRight",
}
PAGE_STYLE_SHARED_CONTENT_PROPERTIES = {
    "writer.page_style.header.same_left_right.set": "HeaderIsShared",
    "writer.page_style.footer.same_left_right.set": "FooterIsShared",
}
PAGE_NUMBER_FORMATS = {
    "1, 2, 3, ...": "ARABIC",
    "A, B, C, ...": "CHARS_UPPER_LETTER",
    "a, b, c, ...": "CHARS_LOWER_LETTER",
    "1st, 2nd, 3rd, ...": "TEXT_NUMBER",
    "क, ख, ग, ...": "CHARS_NEPALI",
    "१, २, ३, ...": "NUMBER_INDIC_DEVANAGARI",
}
NUMBERING_STYLE_DISPLAY_NAMES = {
    "Outline": "Heading Numbering",
    "List 1": "Bullet •",
}
DOCUMENT_TEXT_SLICE_CHECKPOINT_ROUTES = {
    "extract_document_text:slice": {
        "observer": "writer.document.text_slice",
        "semantic_projection_map": {"slice": "substring"},
    },
    "document_text:substring": {
        "observer": "writer.document.text_slice",
        "semantic_projection_map": {"substring": "substring"},
    },
}
PAGE_STYLE_TEXT_CHECKPOINT_ROUTES = {
    f"writer_page_style:{projection}": {
        "observer": "writer.page_style.text",
        "observer_arguments": {"projection": projection},
        "semantic_projection_map": {projection: "text"},
    }
    for projection in PAGE_STYLE_TEXT_PROPERTIES
}
PAGE_NUMBER_CHECKPOINT_ROUTES = {
    "inspect_page_style:value": {
        "observer": "writer.page_style.text",
        "observer_arguments": {"projection": "value"},
        "semantic_projection_map": {"value": "text"},
    },
    "inspect_page_style:text": {
        "observer": "writer.page_style.text",
        "observer_arguments": {"projection": "text"},
        "semantic_projection_map": {"text": "text"},
    },
    "inspect_page_style:text_object": {
        "observer": "writer.page_style.text",
        "observer_arguments": {"projection": "text_object"},
        "semantic_projection_map": {"text_object": "text"},
    },
    "inspect_page_style_field_content:first_element.text": {
        "observer": "writer.page_style.text",
        "observer_arguments": {"projection": "first_element.text"},
        "semantic_projection_map": {"first_element.text": "text"},
    },
}
PARAGRAPH_METRIC_PROPERTIES = {
    "left_margin": "ParaLeftMargin",
    "right_margin": "ParaRightMargin",
    "top_margin": "ParaTopMargin",
    "bottom_margin": "ParaBottomMargin",
    "first_line_indent": "ParaFirstLineIndent",
}
PARAGRAPH_METRIC_CHECKPOINT_ROUTES = {
    f"inspect_current_selection:paragraph.{metric}": {
        "observer": "writer.paragraph.metrics",
        "observer_arguments": {"metric": metric},
        "semantic_projection_map": {f"paragraph.{metric}": "value"},
    }
    for metric in PARAGRAPH_METRIC_PROPERTIES
}
PARAGRAPH_METRIC_CHECKPOINT_ROUTES["inspect_paragraph_format_dialog:text"] = {
    "observer": "writer.paragraph.metric_display",
    "semantic_projection_map": {"text": "text"},
}
PARAGRAPH_OPTION_CHECKPOINT_ROUTES = {
    "inspect_paragraph_format_dialog:selected": {
        "observer": "writer.paragraph.format_option",
        "semantic_projection_map": {"selected": "value"},
    },
    "inspect_paragraph_format_dialog:selected_entry_text": {
        "observer": "writer.paragraph.format_option",
        "semantic_projection_map": {"selected_entry_text": "value"},
    },
}
ASIAN_TYPOGRAPHY_CHECKPOINT_ROUTES = {
    "inspect_paragraph_asian_typography_setting:selected": {
        "observer": "writer.paragraph.asian_typography",
        "semantic_projection_map": {"selected": "selected"},
    },
}
PARAGRAPH_ALIGNMENT_CHECKPOINT_ROUTES = {
    "inspect_paragraph_format:value": {
        "observer": "writer.paragraph.alignment_properties",
        "semantic_projection_map": {"value": "value"},
    },
}
PARAGRAPH_TAB_CHECKPOINT_ROUTES = {
    f"inspect_paragraph_tab_settings:{projection}": {
        "observer": "writer.paragraph.tab_stop",
        "semantic_projection_map": {projection: projection},
    }
    for projection in ("selected", "value", "display_text")
}
LIST_CUSTOMIZATION_CHECKPOINT_ROUTES = {
    f"inspect_list_customization:{projection}": {
        "observer": "writer.paragraph.list_rule",
        "observer_arguments": {"projection": projection},
        "semantic_projection_map": {projection: "value"},
    }
    for projection in (
        "number_format",
        "start_at",
        "character_style",
        "prefix",
        "suffix",
        "all_levels_same",
    )
}
LIST_POSITION_CHECKPOINT_ROUTES = {
    f"inspect_list_position:{projection}": {
        "observer": "writer.paragraph.list_rule",
        "observer_arguments": {"projection": projection},
        "semantic_projection_map": {projection: "value"},
    }
    for projection in (
        "aligned_at",
        "numbering_alignment",
        "at",
        "indent_at",
    )
}
SESSION_PAGE_CHECKPOINT_ROUTES = {
    "writer_document_state:current_page": {
        "observer": "writer.document.current_page",
        "semantic_projection_map": {"current_page": "current_page"},
    }
}
PARAGRAPH_BREAK_CHECKPOINT_ROUTES = {
    **SESSION_PAGE_CHECKPOINT_ROUTES,
    **{
        f"{observer}:page_count": {
            "observer": "writer.document.page_count",
            "semantic_projection_map": {"page_count": "page_count"},
        }
        for observer in (
            "observe_document",
            "document_layout",
            "inspect_document",
            "inspect_document_layout",
        )
    },
}
CONTENT_CONTROL_CHECKPOINT_ROUTES = {
    f"inspect_content_control:{projection}": {
        "observer": "writer.content_control.list_items",
        "observer_arguments": {"projection": projection},
        "semantic_projection_map": {projection: "value"},
    }
    for projection in ("list_items.count", "name", "value")
}
CONTENT_CONTROL_PROPERTY_ROUTES = {
    f"inspect_content_control:{projection}": {
        "observer": "writer.content_control.properties",
        "observer_arguments": {"projection": projection},
        "semantic_projection_map": {projection: "value"},
    }
    for projection in ("alias", "tag", "tab_index")
}
FORM_FIELD_DROPDOWN_CHECKPOINT_ROUTES = {
    "observe_dropdown_items:count": {
        "observer": "writer.form_field.dropdown_items",
        "observer_arguments": {"projection": "count", "representation": "integer"},
        "semantic_projection_map": {"count": "value"},
    },
    "observe_dropdown_items:text": {
        "observer": "writer.form_field.dropdown_items",
        "observer_arguments": {"projection": "text"},
        "semantic_projection_map": {"text": "value"},
    },
    "inspect_form_field_properties_dialog:item_count": {
        "observer": "writer.form_field.dropdown_items",
        "observer_arguments": {"projection": "count", "representation": "integer"},
        "semantic_projection_map": {"item_count": "value"},
    },
    "inspect_form_field_properties_dialog:item_text": {
        "observer": "writer.form_field.dropdown_items",
        "observer_arguments": {"projection": "text"},
        "semantic_projection_map": {"item_text": "value"},
    },
    "inspect_choice_list:item_count": {
        "observer": "writer.form_field.dropdown_items",
        "observer_arguments": {"projection": "count", "representation": "string"},
        "semantic_projection_map": {"item_count": "value"},
    },
    "inspect_choice_list_item:text": {
        "observer": "writer.form_field.dropdown_items",
        "observer_arguments": {"projection": "text"},
        "semantic_projection_map": {"text": "value"},
    },
}
PARAGRAPH_STYLE_OUTLINE_LIST_ROUTES = {
    f"inspect_paragraph_style_properties:{projection}": {
        "observer": "writer.paragraph_style.outline_list",
        "observer_arguments": {"projection": projection},
        "semantic_projection_map": {projection: "value"},
    }
    for projection in (
        "outline_level",
        "list_style",
        "restart_line_numbering_at_paragraph",
        "line_numbering_restart_start",
    )
}
CHARACTER_FORMAT_CHECKPOINT_ROUTES = {
    f"inspect_character_format:{projection}": {
        "observer": "writer.character_format",
        "observer_arguments": {"projection": projection},
        "semantic_projection_map": {projection: "value"},
    }
    for projection in (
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
    )
}
WATERMARK_CHECKPOINT_ROUTES = {
    f"parse_watermark_settings:{projection}": {
        "observer": "writer.document.watermark",
        "observer_arguments": {"projection": projection},
        "semantic_projection_map": {projection: "value"},
    }
    for projection in ("text", "angle_display", "transparency_display")
}
FIND_SELECTION_CHECKPOINT_ROUTES = {
    "inspect_writer_selection:selected_text": {
        "observer": "writer.selection.text",
        "semantic_projection_map": {"selected_text": "selected_text"},
    }
}
REFERENCE_MARK_CHECKPOINT_ROUTES = {
    "inspect_dialog_control:children_count": {
        "observer": "writer.document.reference_marks",
        "observer_arguments": {"projection": "count"},
        "semantic_projection_map": {"children_count": "value"},
    },
    "inspect_dialog_control:text": {
        "observer": "writer.document.reference_marks",
        "observer_arguments": {"projection": "text"},
        "semantic_projection_map": {"text": "value"},
    },
}
WORD_COUNT_CHECKPOINT_ROUTES = {
    **{
        f"word_count_dialog:{projection}": {
            "observer": "writer.word_count",
            "observer_arguments": {"projection": projection},
            "semantic_projection_map": {projection: "value"},
        }
        for projection in (
            "selection.words",
            "document.words",
            "selection.characters_including_spaces",
            "document.characters_including_spaces",
            "selection.characters_excluding_spaces",
            "document.characters_excluding_spaces",
            "selection.cjk_characters",
            "document.cjk_characters",
        )
    },
    **{
        f"document_statistics:{projection}": {
            "observer": "writer.word_count",
            "observer_arguments": {"projection": projection},
            "semantic_projection_map": {projection: "value"},
        }
        for projection in (
            "selection.word_count",
            "document.word_count",
            "selection.character_count_including_spaces",
            "document.character_count_including_spaces",
            "selection.character_count_excluding_spaces",
            "document.character_count_excluding_spaces",
            "selection.cjk_character_count",
            "document.cjk_character_count",
        )
    },
}
SECTION_CHECKPOINT_ROUTES = {
    "inspect_writer_document:count": {
        "observer": "writer.document.sections",
        "observer_arguments": {},
        "semantic_projection_map": {"count": "count"},
    },
    "inspect_text_sections:count": {
        "observer": "writer.document.sections",
        "observer_arguments": {},
        "semantic_projection_map": {"count": "count"},
    },
    "inspect_text_section:is_visible": {
        "observer": "writer.document.section",
        "observer_arguments": {},
        "semantic_projection_map": {"is_visible": "is_visible"},
    },
}
FRAME_SPLIT_CHECKPOINT_ROUTES = {
    "inspect_document_model:value": {
        "observer": "writer.frame.property",
        "observer_arguments": {},
        "semantic_projection_map": {"value": "value"},
    },
    "inspect_document_objects:count": {
        "observer": "writer.document.object_count",
        "observer_arguments": {},
        "semantic_projection_map": {"count": "count"},
    },
}
TEXT_FRAME_CHECKPOINT_ROUTES = {
    "inspect_text_frame:border.line_width": {
        "observer": "writer.document.text_frame",
        "observer_arguments": {"projection": "border.line_width"},
        "semantic_projection_map": {"border.line_width": "border_line_width"},
    },
    "inspect_text_frames:size.width_mm100": {
        "observer": "writer.document.text_frame",
        "observer_arguments": {"projection": "size.width_mm100"},
        "semantic_projection_map": {"size.width_mm100": "width_mm100"},
    },
    "writer_document_model:text_frames.count": {
        "observer": "writer.document.object_count",
        "observer_arguments": {"object_type": "text_frame"},
        "semantic_projection_map": {"text_frames.count": "count"},
    },
}
CAPTION_CHECKPOINT_ROUTES = {
    "writer_document_model:text": {
        "observer": "writer.document.text_frame",
        "semantic_projection_map": {"text": "text"},
    },
    "writer_document_model:text_frames[0].text.string": {
        "observer": "writer.document.text_frame",
        "semantic_projection_map": {
            "text_frames[0].text.string": "text"
        },
    },
    "writer_document_model:graphic_objects.count": {
        "observer": "writer.document.object_count",
        "observer_arguments": {"object_type": "graphic_object"},
        "semantic_projection_map": {"graphic_objects.count": "count"},
    },
}
COMMENT_CHECKPOINT_ROUTES = {
    "parse_comments:text": {
        "observer": "writer.document.comment_state",
        "semantic_projection_map": {"text": "text"},
    },
    "parse_comments:resolved": {
        "observer": "writer.document.comment_state",
        "semantic_projection_map": {"resolved": "resolved"},
    },
    "parse_comments:identifiers": {
        "observer": "writer.document.comment_state",
        "semantic_projection_map": {"identifiers": "identifiers"},
    },
    "parse_comments:author": {
        "observer": "writer.document.comment_state",
        "semantic_projection_map": {"author": "author"},
    },
    "parse_comments:read_only": {
        "observer": "writer.document.comment_state",
        "semantic_projection_map": {"read_only": "read_only"},
    },
    "parse_tracked_changes:count": {
        "observer": "writer.document.tracked_changes",
        "semantic_projection_map": {"count": "pending_count"},
    },
    "parse_navigator_tree:child_count": {
        "observer": "writer.document.comment_state",
        "semantic_projection_map": {"child_count": "count"},
    },
    "parse_navigator_tree:label": {
        "observer": "writer.document.comment_state",
        "semantic_projection_map": {"label": "text"},
    },
    "inspect_text_fields:author_trimmed": {
        "observer": "writer.document.text_field",
        "observer_arguments": {"projection": "author_trimmed"},
        "semantic_projection_map": {"author_trimmed": "author_trimmed"},
    },
    "inspect_text_fields:has_more_elements": {
        "observer": "writer.document.text_field",
        "observer_arguments": {"projection": "has_more_elements"},
        "semantic_projection_map": {"has_more_elements": "has_more_elements"},
    },
}
TABLE_STRUCTURE_FONT_ROUTES = {
    "character_format_dialog:font_style": {
        "observer": "writer.document.table_structure_format",
        "semantic_projection_map": {"font_style": "font_style"},
    },
    "inspect_current_character_formatting:font_style": {
        "observer": "writer.document.table_structure_format",
        "semantic_projection_map": {"font_style": "font_style"},
    },
}
TABLE_STYLE_CHECKPOINT_ROUTES = {
    "inspect_table_properties:page_break_enabled": {
        "observer": "writer.document.table_pagination",
        "semantic_projection_map": {
            "page_break_enabled": "page_break_enabled",
        },
    },
    "inspect_table_properties:page_style_enabled": {
        "observer": "writer.document.table_pagination",
        "semantic_projection_map": {
            "page_style_enabled": "page_style_enabled",
        },
    },
}
TABLE_BACKGROUND_RGB_ROUTES = {
    f"inspect_table_properties:background.color.{channel}": {
        "observer": "writer.document.table_background_rgb",
        "semantic_projection_map": {
            f"background.color.{channel}": channel,
        },
    }
    for channel in ("red", "green", "blue")
}
TABLE_GENERAL_PROPERTY_ROUTES = {
    f"inspect_table_properties:{projection}": {
        "observer": "writer.document.table_general_properties",
        "semantic_projection_map": {projection: projection},
    }
    for projection in (
        "name",
        "alignment.free.checked",
        "width",
        "spacing.left",
        "spacing.right",
        "spacing.above",
        "spacing.below",
    )
}
TABLE_TEXT_FLOW_ROUTES = {
    f"inspect_table_properties:{projection}": {
        "observer": "writer.document.table_text_flow",
        "semantic_projection_map": {projection: projection},
    }
    for projection in (
        "text_flow.break.selected",
        "text_flow.break.column.checked",
        "text_flow.keep_with_next.selected",
        "text_flow.repeat_heading.selected",
        "text_flow.text_orientation",
        "text_flow.vertical_alignment",
    )
}
COLUMNS_CHECKPOINT_ROUTES = {
    "get_state_as_dict:Text": {
        "observer": "writer.page_style.columns",
        "semantic_projection_map": {"Text": "value"},
    },
    "get_state_as_dict:Selected": {
        "observer": "writer.page_style.columns",
        "semantic_projection_map": {"Selected": "value"},
    },
}
PARAGRAPH_OUTLINE_NUMBERING_ROUTES = {
    f"inspect_paragraph_settings:{projection}": {
        "observer": "writer.paragraph.outline_numbering",
        "observer_arguments": {"projection": projection},
        "semantic_projection_map": {projection: "value"},
    }
    for projection in ("selected_value", "selected", "text")
}
OUTLINE_CHECKPOINT_ROUTES = {
    "parse_navigator_tree:child_count": {
        "observer": "writer.document.outline",
        "semantic_projection_map": {"child_count": "child_count"},
    },
    "parse_navigator_tree:label": {
        "observer": "writer.document.outline",
        "semantic_projection_map": {"label": "label"},
    },
}
LIST_CHECKPOINT_ROUTES = {
    "writer_document_model:text": {
        "observer": "writer.paragraph.model",
        "semantic_projection_map": {"text": "text"},
    },
    "writer_document_model:list_label": {
        "observer": "writer.paragraph.model",
        "semantic_projection_map": {"list_label": "list_label"},
    },
}
HISTORY_CHECKPOINT_ROUTES = {
    "observe_tracked_changes:change_count": {
        "observer": "writer.document.tracked_changes",
        "semantic_projection_map": {"change_count": "pending_count"},
    },
    "observe_document:page_count": {
        "observer": "writer.document.page_count",
        "semantic_projection_map": {"page_count": "page_count"},
    },
    "document_layout:page_count": {
        "observer": "writer.document.page_count",
        "semantic_projection_map": {"page_count": "page_count"},
    },
    "inspect_document:page_count": {
        "observer": "writer.document.page_count",
        "semantic_projection_map": {"page_count": "page_count"},
    },
    "inspect_draw_page:object_count": {
        "observer": "writer.document.draw_page",
        "semantic_projection_map": {"object_count": "object_count"},
    },
    "inspect_draw_page:anchor_type": {
        "observer": "writer.document.draw_page",
        "semantic_projection_map": {"anchor_type": "anchor_type"},
    },
    "document_text:full_text": {
        "observer": "writer.document.text",
        "semantic_projection_map": {"full_text": "full_text"},
    },
    "document_text:substring": {
        "observer": "writer.document.text_slice",
        "semantic_projection_map": {"substring": "substring"},
    },
    "parse_document_text:text": {
        "observer": "writer.document.text_slice",
        "semantic_projection_map": {"text": "substring"},
    },
    "parse_document_text:text_range": {
        "observer": "writer.document.text_slice",
        "semantic_projection_map": {"text_range": "substring"},
    },
    "parse_writer_notes:count": {
        "observer": "writer.document.note_count",
        "semantic_projection_map": {"count": "count"},
    },
    "parse_footnotes:count": {
        "observer": "writer.document.note_state",
        "observer_arguments": {"note_type": "footnote"},
        "semantic_projection_map": {"count": "count"},
    },
    "parse_footnotes:text": {
        "observer": "writer.document.note_state",
        "observer_arguments": {"note_type": "footnote"},
        "semantic_projection_map": {"text": "text"},
    },
    "inspect_writer_document:count": {
        "observer": "writer.document.note_state",
        "semantic_projection_map": {"count": "count"},
    },
    "inspect_writer_document:text": {
        "observer": "writer.document.note_state",
        "semantic_projection_map": {"text": "text"},
    },
    "parse_tables:count": {
        "observer": "writer.document.table_count",
        "semantic_projection_map": {"count": "count"},
    },
    "parse_tables:cells": {
        "observer": "writer.document.table_cell_list",
        "semantic_projection_map": {"cells": "cells"},
    },
    "inspect_document_objects:count": {
        "observer": "writer.document.object_count",
        "semantic_projection_map": {"count": "count"},
    },
    "inspect_current_selection:text": {
        "observer": "writer.paragraph.model",
        "semantic_projection_map": {"text": "text"},
    },
    "inspect_current_paragraph_style:style_name": {
        "observer": "writer.paragraph.style_name",
        "semantic_projection_map": {"style_name": "style_name"},
    },
    **CAPTION_CHECKPOINT_ROUTES,
    **COMMENT_CHECKPOINT_ROUTES,
    **TEXT_FRAME_CHECKPOINT_ROUTES,
    **PAGE_NUMBER_CHECKPOINT_ROUTES,
    **PARAGRAPH_METRIC_CHECKPOINT_ROUTES,
}


class LibreOfficeUNOConnector(AppConnector):
    backend = SAME_APP_BACKEND
    app_id = "libreoffice_writer"
    capability_catalog = {
        GENERIC_CAPABILITY: {
            "command": "libreoffice-uno-property-apply",
            "observer": GENERIC_OBSERVER,
            "arguments": ["plan", "bindings"],
            "semantic_projection_map": {},
            "artifact_observer": "connector_reopen",
            "externally_validated_request": True,
        },
        "libreoffice.uno.property.reflect": {
            "command": "libreoffice-uno-property-reflect",
            "observer": None,
            "arguments": ["target", "properties"],
            "semantic_projection_map": {},
            "result_projection_map": {"reflection": "reflection"},
            "verification_mode": "operation_result",
            "artifact_observer": None,
        },
        "writer.paragraph.set_alignment": {
            "command": "writer-set-paragraph-alignment",
            "observer": "writer.paragraph.alignment",
            "arguments": ["paragraph_index", "alignment"],
            "semantic_projection_map": {
                "text": "text",
                "alignment": "alignment",
            },
            "artifact_observer": "odt_paragraph_alignment",
        },
        "writer.paragraph_style.apply": {
            "command": "writer-apply-paragraph-style",
            "observer": None,
            "arguments": ["style_name"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_current_paragraph_style:style_name": {
                    "observer": "writer.paragraph.style_name",
                    "semantic_projection_map": {"style_name": "style_name"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.paragraph_style.set_parent": {
            "command": "writer-set-paragraph-style-parent",
            "observer": "writer.paragraph_style.parent",
            "arguments": ["style_name", "parent_style"],
            "observer_argument_map": {"style_name": "style_name"},
            "semantic_projection_map": {"parent_style": "parent_style"},
            "checkpoint_observer_routes": {
                "inspect_paragraph_style_properties:parent_style": {
                    "observer": "writer.paragraph_style.parent",
                    "semantic_projection_map": {
                        "parent_style": "parent_style",
                    },
                },
            },
            "checkpoint_observer_argument_map": {
                "writer.paragraph_style.parent": {
                    "style_name": "style_name",
                },
            },
            "effect_constraints": [
                {
                    "field": "parent_style",
                    "operator": "equals_argument",
                    "argument": "parent_style",
                },
            ],
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph_style.set_outline_level": {
            "command": "writer-configure-paragraph-style-outline-list",
            "observer": None,
            "arguments": ["style_name", "outline_level"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PARAGRAPH_STYLE_OUTLINE_LIST_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph_style.set_list_style": {
            "command": "writer-configure-paragraph-style-outline-list",
            "observer": None,
            "arguments": ["style_name", "list_style"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PARAGRAPH_STYLE_OUTLINE_LIST_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph_style.configure_line_numbering": {
            "command": "writer-configure-paragraph-style-outline-list",
            "observer": None,
            "arguments": ["operation", "style_name"],
            "optional_arguments": ["increment"],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PARAGRAPH_STYLE_OUTLINE_LIST_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph_style.reset_to_parent": {
            "command": "writer-reset-paragraph-style-outline-list",
            "observer": None,
            "arguments": ["style_name", "property_group"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PARAGRAPH_STYLE_OUTLINE_LIST_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.character_format.set_script_fonts": {
            "command": "writer-configure-character-format",
            "observer": None,
            "arguments": ["settings"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": CHARACTER_FORMAT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.character_format.set_font_effects": {
            "command": "writer-configure-character-format",
            "observer": None,
            "arguments": ["effects"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": CHARACTER_FORMAT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.character_format.adjust_scale_width": {
            "command": "writer-configure-character-format",
            "observer": None,
            "arguments": ["steps"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": CHARACTER_FORMAT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.character_format.adjust_position_properties": {
            "command": "writer-configure-character-format",
            "observer": None,
            "arguments": ["adjustments"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": CHARACTER_FORMAT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.watermark.set_text": {
            "command": "writer-configure-watermark",
            "observer": None,
            "arguments": ["text"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": WATERMARK_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.watermark.adjust_angle": {
            "command": "writer-configure-watermark",
            "observer": None,
            "arguments": ["steps"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": WATERMARK_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.watermark.adjust_transparency": {
            "command": "writer-configure-watermark",
            "observer": None,
            "arguments": ["steps"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": WATERMARK_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.watermark.clear_text": {
            "command": "writer-configure-watermark",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": WATERMARK_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.find_bar.find_all": {
            "command": "writer-find-and-select",
            "observer": None,
            "arguments": ["operation"],
            "optional_arguments": ["query"],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": FIND_SELECTION_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.find_bar.find_next": {
            "command": "writer-find-and-select",
            "observer": None,
            "arguments": ["operation"],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": FIND_SELECTION_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.find_bar.find_previous": {
            "command": "writer-find-and-select",
            "observer": None,
            "arguments": ["operation"],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": FIND_SELECTION_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.find.next": {
            "command": "writer-find-and-select",
            "observer": None,
            "arguments": ["operation", "text"],
            "optional_arguments": ["character_count"],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": FIND_SELECTION_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.reference.insert": {
            "command": "writer-insert-reference-mark",
            "observer": None,
            "arguments": ["reference_type", "name"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": REFERENCE_MARK_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.selection.select_previous_word": {
            "command": "writer-update-text-selection",
            "observer": None,
            "arguments": ["count"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": WORD_COUNT_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.selection.extend_to_paragraph_start": {
            "command": "writer-update-text-selection",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": WORD_COUNT_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.selection.select_text_range": {
            "command": "writer-update-text-selection",
            "observer": None,
            "arguments": ["start_position", "end_position", "selection_description"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": WORD_COUNT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.document.prepare_text_selection": {
            "command": "writer-prepare-text-selection",
            "observer": None,
            "arguments": ["text", "start_position", "end_position", "selection_description"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": WORD_COUNT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.insert_text": {
            "command": "writer-insert-text",
            "observer": None,
            "arguments": ["text"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": WORD_COUNT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.character.insert_special_space": {
            "command": "writer-insert-special-space",
            "observer": None,
            "arguments": ["start_offset", "end_offset"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": WORD_COUNT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.page_break.enabled.set": {
            "command": "writer-set-page-break-enabled",
            "observer": "writer.document.page_count",
            "arguments": ["enabled"],
            "semantic_projection_map": {"page_count": "page_count"},
            "artifact_observer": None,
        },
        "writer.page_grid.set_display": {
            "command": "writer-set-page-grid-display",
            "observer": "writer.page_style.grid_display",
            "arguments": ["enabled"],
            "semantic_projection_map": {
                "grid_display_enabled": "grid_display_enabled",
            },
            "checkpoint_observer_routes": {
                "page_style_settings:grid_display_enabled": {
                    "observer": "writer.page_style.grid_display",
                    "semantic_projection_map": {
                        "grid_display_enabled": "grid_display_enabled",
                    },
                },
            },
            "effect_constraints": [
                {
                    "field": "grid_display_enabled",
                    "operator": "equals_argument",
                    "argument": "enabled",
                },
            ],
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.adjust_format": {
            "command": "writer-adjust-paragraph-format",
            "observer": None,
            "arguments": ["metrics", "direction", "steps_per_metric"],
            "capability_aliases": [
                "writer.paragraph.indent.adjust",
                "writer.paragraph.spacing.adjust",
            ],
            "capability_alias_operations": {
                "writer.paragraph.indent.adjust": [
                    "adjust_paragraph_value_by_step"
                ],
                "writer.paragraph.spacing.adjust": [
                    "adjust_paragraph_value_by_step"
                ],
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PARAGRAPH_METRIC_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
        },
        "writer.paragraph.set_outline_level": {
            "command": "writer-set-paragraph-outline-level",
            "observer": None,
            "arguments": ["scope", "paragraphs", "level"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": OUTLINE_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.automatic_indent.toggle": {
            "command": "writer-toggle-paragraph-format-option",
            "observer": None,
            "arguments": ["option"],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": PARAGRAPH_OPTION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.contextual_spacing.toggle": {
            "command": "writer-toggle-paragraph-format-option",
            "observer": None,
            "arguments": ["option"],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": PARAGRAPH_OPTION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.register_alignment.toggle": {
            "command": "writer-toggle-paragraph-format-option",
            "observer": None,
            "arguments": ["option"],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": PARAGRAPH_OPTION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.line_spacing.select": {
            "command": "writer-select-paragraph-line-spacing",
            "observer": None,
            "arguments": ["line_spacing"],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": PARAGRAPH_OPTION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.asian_typography.toggle_forbidden_list": {
            "command": "writer-toggle-asian-typography-setting",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": ASIAN_TYPOGRAPHY_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.asian_typography.toggle_hanging_punctuation": {
            "command": "writer-toggle-asian-typography-setting",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": ASIAN_TYPOGRAPHY_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.asian_typography.toggle_spacing_application": {
            "command": "writer-toggle-asian-typography-setting",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": ASIAN_TYPOGRAPHY_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.text_direction.set": {
            "command": "writer-set-paragraph-alignment-property",
            "observer": None,
            "arguments": ["direction"],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": PARAGRAPH_ALIGNMENT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.vertical_alignment.set": {
            "command": "writer-set-paragraph-alignment-property",
            "observer": None,
            "arguments": ["alignment"],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": PARAGRAPH_ALIGNMENT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.alignment.set": {
            "command": "writer-set-paragraph-alignment-property",
            "observer": None,
            "arguments": ["alignment"],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": PARAGRAPH_ALIGNMENT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.last_line_alignment.set": {
            "command": "writer-set-paragraph-alignment-property",
            "observer": None,
            "arguments": ["alignment"],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": PARAGRAPH_ALIGNMENT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.single_word_expansion.toggle": {
            "command": "writer-toggle-paragraph-single-word-expansion",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": PARAGRAPH_ALIGNMENT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.snap_to_text.toggle": {
            "command": "writer-toggle-paragraph-snap-to-grid",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_routes": PARAGRAPH_ALIGNMENT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.tab_stop.configure": {
            "command": "writer-configure-paragraph-tab-stop",
            "observer": None,
            "arguments": [],
            "optional_arguments": [
                "position",
                "position_unit",
                "alignment",
                "decimal_character",
                "leader_style",
                "leader_character",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PARAGRAPH_TAB_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.navigation.page.go_to": {
            "command": "writer-go-to-page",
            "observer": None,
            "arguments": ["page"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": SESSION_PAGE_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.navigation.go_to_page": {
            "command": "writer-go-to-page",
            "observer": None,
            "arguments": ["page"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": SESSION_PAGE_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.customization.set_number_format": {
            "command": "writer-configure-list-rule",
            "observer": None,
            "arguments": ["number_format"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_CUSTOMIZATION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.customization.increment_start_value": {
            "command": "writer-configure-list-rule",
            "observer": None,
            "arguments": ["step_count"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_CUSTOMIZATION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.customization.set_character_style": {
            "command": "writer-configure-list-rule",
            "observer": None,
            "arguments": ["character_style"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_CUSTOMIZATION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.customization.set_prefix": {
            "command": "writer-configure-list-rule",
            "observer": None,
            "arguments": ["prefix"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_CUSTOMIZATION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.customization.set_suffix": {
            "command": "writer-configure-list-rule",
            "observer": None,
            "arguments": ["suffix"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_CUSTOMIZATION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.customization.toggle_all_levels_same": {
            "command": "writer-configure-list-rule",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_CUSTOMIZATION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.customization.reset_to_defaults": {
            "command": "writer-reset-list-rule",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_CUSTOMIZATION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.position.increment_aligned_at": {
            "command": "writer-configure-list-position",
            "observer": None,
            "arguments": ["step_count"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_POSITION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.position.set_numbering_alignment": {
            "command": "writer-configure-list-position",
            "observer": None,
            "arguments": ["alignment"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_POSITION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.position.increment_at": {
            "command": "writer-configure-list-position",
            "observer": None,
            "arguments": ["step_count"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_POSITION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.list.position.increment_indent_at": {
            "command": "writer-configure-list-position",
            "observer": None,
            "arguments": ["step_count"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_POSITION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.form_field.dropdown_item.add": {
            "command": "writer-edit-dropdown-form-field-items",
            "observer": None,
            "arguments": ["operation"],
            "optional_arguments": [
                "item_1_text",
                "item_2_text",
                "item_3_text",
                "item_4_text",
            ],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": FORM_FIELD_DROPDOWN_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.form_field.dropdown.item.add": {
            "command": "writer-edit-dropdown-form-field-items",
            "observer": None,
            "arguments": ["operation"],
            "optional_arguments": [
                "first_item_text",
                "second_item_text",
                "third_item_text",
                "fourth_item_text",
            ],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": FORM_FIELD_DROPDOWN_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.form_field.dropdown_item.remove": {
            "command": "writer-edit-dropdown-form-field-items",
            "observer": None,
            "arguments": ["operation"],
            "optional_arguments": ["index", "starting_index"],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": FORM_FIELD_DROPDOWN_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.form_field.dropdown.item.reorder": {
            "command": "writer-edit-dropdown-form-field-items",
            "observer": None,
            "arguments": ["operation"],
            "optional_arguments": [
                "item_index",
                "steps",
                "first_move_steps",
                "second_move_steps",
                "third_move_steps",
            ],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": FORM_FIELD_DROPDOWN_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.content_control.insert": {
            "command": "writer-insert-dropdown-content-control",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": CONTENT_CONTROL_CHECKPOINT_ROUTES,
            "artifact_observer": None,
        },
        "writer.content_control.list_items.add": {
            "command": "writer-add-content-control-list-item",
            "observer": None,
            "arguments": ["display_text", "value"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": CONTENT_CONTROL_CHECKPOINT_ROUTES,
            "artifact_observer": None,
        },
        "writer.content_control.properties.configure": {
            "command": "writer-configure-content-control-properties",
            "observer": None,
            "arguments": [
                "initial_alias",
                "initial_tag",
                "initial_tab_index",
                "alias_edit_text",
                "tag_edit_text",
                "tab_index_edit_text",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": CONTENT_CONTROL_PROPERTY_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.frame.insert": {
            "command": "writer-insert-frame",
            "observer": None,
            "arguments": [],
            "optional_arguments": ["columns", "rows", "anchor_type", "selection"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                **FRAME_SPLIT_CHECKPOINT_ROUTES,
                **TEXT_FRAME_CHECKPOINT_ROUTES,
            },
            "artifact_observer": None,
        },
        "writer.frame.split_across_pages.set": {
            "command": "writer-set-frame-split-across-pages",
            "observer": None,
            "arguments": ["allowed"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": FRAME_SPLIT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
        },
        "writer.page_break.delete": {
            "command": "writer-delete-page-break",
            "observer": "writer.document.page_count",
            "arguments": ["target"],
            "semantic_projection_map": {"page_count": "page_count"},
            "artifact_observer": None,
        },
        "writer.title_page.insert": {
            "command": "writer-insert-title-page",
            "observer": "writer.document.page_count",
            "arguments": [],
            "argument_defaults": {"mode": "insert_new_pages"},
            "optional_arguments": ["page_count", "starting_page"],
            "semantic_projection_map": {"page_count": "page_count"},
            "artifact_observer": None,
        },
        "writer.title_pages.configure": {
            "command": "writer-configure-title-pages",
            "observer": None,
            "capability_aliases": [
                "writer.title_pages.convert",
                "writer.title_pages.insert",
            ],
            "arguments": ["operation"],
            "optional_arguments": [
                "page_count",
                "starting_page",
                "position",
                "restart_page_number",
            ],
            "intent_argument_map": {
                "start_page": "starting_page",
                "title_page_number": "restart_page_number",
            },
            "intent_operation_argument": "operation",
            "identity_operations": ["reapply_current_settings"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "document_layout:page_count": {
                    "observer": "writer.document.page_count",
                    "semantic_projection_map": {"page_count": "page_count"},
                },
                "document_controller:page_count": {
                    "observer": "writer.document.page_count",
                    "semantic_projection_map": {"page_count": "page_count"},
                },
                "inspect_document:page_count": {
                    "observer": "writer.document.page_count",
                    "semantic_projection_map": {"page_count": "page_count"},
                },
                "document_paragraphs:text": {
                    "observer": "writer.paragraph.snapshot",
                    "semantic_projection_map": {"text": "text"},
                },
                "parse_paragraphs:text": {
                    "observer": "writer.paragraph.snapshot",
                    "semantic_projection_map": {"text": "text"},
                },
                "document_paragraphs:page_style": {
                    "observer": "writer.paragraph.snapshot",
                    "semantic_projection_map": {"page_style": "page_style"},
                },
                "parse_paragraphs:page_style_name": {
                    "observer": "writer.paragraph.snapshot",
                    "semantic_projection_map": {
                        "page_style_name": "page_style"
                    },
                },
                "document_text:substring": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"substring": "substring"},
                },
            },
            "artifact_observer": None,
        },
        "writer.date_form_field.date_format.select": {
            "command": "writer-select-date-form-field-format",
            "observer": "writer.document.date_form_field",
            "arguments": ["format_sample"],
            "semantic_projection_map": {"text": "text"},
            "effect_constraints": [
                {
                    "field": "selected_format_sample",
                    "operator": "equals_argument",
                    "argument": "format_sample",
                }
            ],
            "artifact_observer": None,
        },
        "writer.form_field.date_format.select": {
            "command": "writer-select-date-form-field-format-option",
            "observer": "writer.document.date_form_field",
            "arguments": ["option_index"],
            "semantic_projection_map": {"full_text": "text"},
            "effect_constraints": [
                {
                    "field": "selected_option_index",
                    "operator": "equals_argument",
                    "argument": "option_index",
                }
            ],
            "artifact_observer": None,
        },
        "writer.document.protection.provide_password": {
            "command": "writer-provide-modify-password",
            "observer": "writer.document.read_only",
            "observer_arguments": {},
            "seed_policy": "original_fixture",
            "history_policy": "contiguous_prior_intents",
            "arguments": ["password"],
            "capability_aliases": ["writer.document.unlock_editing"],
            "capability_alias_operations": {
                "writer.document.unlock_editing": ["enter_edit_password"],
            },
            "semantic_projection_map": {"is_read_only": "is_read_only"},
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.file.read_only_protection": {
            "command": "writer-save-and-reopen-read-only-protected",
            "observer": "writer.document.read_only",
            "observer_arguments": {},
            "arguments": [
                "destination_path",
                "read_only_password",
                "read_only_password_confirmation",
                "reopen_path",
            ],
            "optional_arguments": ["format", "format_confirmation"],
            "semantic_projection_map": {"is_read_only": "is_read_only"},
            "artifact_observer": None,
        },
        "writer.section.endnotes.collect_at_text_end": {
            "command": "writer-set-section-endnotes-at-text-end",
            "observer": None,
            "arguments": ["section_name", "enabled"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_text_sections:count": {
                    "observer": "writer.document.sections",
                    "semantic_projection_map": {"count": "count"},
                },
                "inspect_text_section:is_visible": {
                    "observer": "writer.document.section",
                    "semantic_projection_map": {"is_visible": "is_visible"},
                },
                "inspect_text_section:footnotes_collect_at_text_end": {
                    "observer": "writer.document.section",
                    "semantic_projection_map": {
                        "footnotes_collect_at_text_end": (
                            "footnotes_collect_at_text_end"
                        )
                    },
                },
                "inspect_text_section:endnotes_collect_at_text_end": {
                    "observer": "writer.document.section",
                    "semantic_projection_map": {
                        "endnotes_collect_at_text_end": (
                            "endnotes_collect_at_text_end"
                        )
                    },
                },
                "inspect_writer_document:page_count": {
                    "observer": "writer.document.page_count",
                    "semantic_projection_map": {"page_count": "page_count"},
                },
            },
            "artifact_observer": None,
        },
        "writer.section.insert": {
            "command": "writer-insert-text-section",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": SECTION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
        },
        "writer.section.visibility.set": {
            "command": "writer-set-text-section-visibility",
            "observer": None,
            "arguments": ["hidden", "section_name"],
            "checkpoint_argument_map": {"section_name": ["section"]},
            "history_policy": "contiguous_prior_intents",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": SECTION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.selection.delete": {
            "command": "writer-delete-selected-section",
            "observer": None,
            "arguments": ["confirm"],
            "history_policy": "contiguous_prior_intents",
            "identity_argument_values": {"confirm": [False]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": SECTION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.note.insert": {
            "command": "writer-insert-note",
            "observer": "writer.document.note_count",
            "arguments": ["note_type", "marker_mode"],
            "argument_defaults": {"marker": ""},
            "semantic_projection_map": {"count": "count"},
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.note.insert_text": {
            "command": "writer-insert-note-with-text",
            "observer": None,
            "capability_aliases": [
                "writer.footnote.insert_text",
                "writer.endnote.insert",
            ],
            "capability_alias_argument_defaults": {
                "writer.footnote.insert_text": {"note_type": "footnote"},
                "writer.endnote.insert": {"note_type": "endnote"},
            },
            "arguments": ["note_type", "text"],
            "argument_defaults": {"marker_mode": "automatic", "marker": ""},
            "history_step_count": 2,
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": HISTORY_CHECKPOINT_ROUTES,
            "checkpoint_observer_argument_map": {
                "writer.document.note_state": {"note_type": "note_type"},
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.page_style.set_writing_direction": {
            "command": "writer-set-page-style-writing-direction",
            "observer": None,
            "arguments": ["page_style", "writing_direction"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_page_style:value": {
                    "observer": "writer.page_style.property",
                    "semantic_projection_map": {"value": "value"},
                },
                "get_command_status:status": {
                    "observer": "writer.command.status",
                    "semantic_projection_map": {"status": "status"},
                },
            },
            "artifact_observer": None,
        },
        "writer.page_style.set_orientation": {
            "command": "writer-set-page-style-orientation",
            "observer": None,
            "arguments": ["page_style", "orientation"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_document_style_properties:IsLandscape": {
                    "observer": "writer.page_style.property",
                    "observer_arguments": {"property": "IsLandscape"},
                    "observer_argument_map": {"page_style": "page_style"},
                    "semantic_projection_map": {"IsLandscape": "value"},
                },
            },
            "checkpoint_observer_argument_map": {
                "writer.page_style.property": {"page_style": "page_style"},
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.page_style.background.default_solid.set": {
            "command": "writer-set-page-style-default-solid-background",
            "observer": None,
            "arguments": [],
            "argument_defaults": {"page_style": "Standard"},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "document_style_properties:hex_value": {
                    "observer": "writer.page_style.property",
                    "observer_arguments": {
                        "page_style": "Standard",
                    },
                    "semantic_projection_map": {"hex_value": "hex_value"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.page_style.header.same_left_right.set": {
            "command": "writer-set-page-style-header-same-left-right",
            "observer": None,
            "capability_aliases": ["writer.header.same_content_left_right.set"],
            "capability_alias_operations": {
                "writer.header.same_content_left_right.set": [
                    "set_same_header_content_left_right"
                ]
            },
            "intent_argument_map": {"enabled": "same_left_right"},
            "arguments": ["same_left_right"],
            "argument_defaults": {"page_style": "Standard"},
            "seed_policy": "original_fixture",
            "history_policy": "contiguous_prior_intents",
            "checkpoint_argument_map": {"page_style": ["style_name", "page_style"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                **PAGE_STYLE_TEXT_CHECKPOINT_ROUTES,
                "page_style_header:text": {
                    "observer": "writer.page_style.header_side",
                    "observer_arguments": {"page_style": "Standard"},
                    "semantic_projection_map": {"text": "text"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.page_style.footer.same_left_right.set": {
            "command": "writer-set-page-style-footer-same-left-right",
            "observer": None,
            "arguments": ["page_style", "same_left_right"],
            "seed_policy": "original_fixture",
            "history_policy": "contiguous_prior_intents",
            "checkpoint_argument_map": {"page_style": ["style_name", "page_style"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PAGE_STYLE_TEXT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.embedded_object.insert": {
            "command": "writer-insert-embedded-object",
            "observer": None,
            "arguments": ["object_type"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "document_embedded_objects:count": {
                    "observer": "writer.document.embedded_objects",
                    "semantic_projection_map": {"count": "count"},
                },
                "inspect_document_embedded_objects:count": {
                    "observer": "writer.document.embedded_objects",
                    "semantic_projection_map": {"count": "count"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.table.delete": {
            "command": "writer-delete-current-table",
            "observer": "writer.document.embedded_objects",
            "arguments": ["count"],
            "semantic_projection_map": {"count": "count"},
            "effect_constraints": [
                {
                    "field": "table_count",
                    "operator": "decrease_by",
                    "value": 1,
                }
            ],
            "artifact_observer": None,
        },
        "writer.drawing.anchor.set": {
            "command": "writer-set-drawing-anchor",
            "observer": None,
            "capability_aliases": ["writer.frame.anchor.set"],
            "arguments": ["anchor_type"],
            "argument_defaults": {"shape_index": 0},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "writer_document_model:anchor_type": {
                    "observer": "writer.document.draw_page",
                    "semantic_projection_map": {"anchor_type": "anchor_type"},
                },
                "inspect_draw_page:anchor_type": {
                    "observer": "writer.document.draw_page",
                    "semantic_projection_map": {"anchor_type": "anchor_type"},
                },
                "inspect_draw_page:object_count": {
                    "observer": "writer.document.draw_page",
                    "semantic_projection_map": {"object_count": "object_count"},
                },
            },
            "artifact_observer": None,
        },
        "writer.drawing.delete": {
            "command": "writer-delete-unique-drawing",
            "observer": "writer.document.draw_page",
            "arguments": [],
            "semantic_projection_map": {"object_count": "object_count"},
            "effect_constraints": [
                {
                    "field": "object_count",
                    "operator": "decrease_by",
                    "value": 1,
                }
            ],
            "artifact_observer": None,
        },
        "writer.shape.insert": {
            "command": "writer-insert-basic-shape",
            "observer": None,
            "arguments": [],
            "argument_defaults": {
                "shape": "rectangle",
                "key_modifier": 0,
            },
            "optional_arguments": ["modifier_name"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "document_model:count": {
                    "observer": "writer.document.draw_page",
                    "semantic_projection_map": {"count": "object_count"},
                },
                "inspect_draw_page:object_count": {
                    "observer": "writer.document.draw_page",
                    "semantic_projection_map": {
                        "object_count": "object_count"
                    },
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.form_control.size.set_width": {
            "command": "writer-set-shape-width",
            "observer": None,
            "arguments": ["value"],
            "argument_defaults": {"draw_page_index": 0, "shape_index": 0},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_document_shape:size.width": {
                    "observer": "writer.document.shape",
                    "observer_arguments": {"projection": "size.width"},
                    "semantic_projection_map": {"size.width": "width"},
                },
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.form_control.size.set_height": {
            "command": "writer-set-shape-height",
            "observer": None,
            "arguments": ["value"],
            "argument_defaults": {"draw_page_index": 0, "shape_index": 0},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_document_shape:size.height": {
                    "observer": "writer.document.shape",
                    "observer_arguments": {"projection": "size.height"},
                    "semantic_projection_map": {"size.height": "height"},
                },
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.shape.text.auto_grow.set": {
            "command": "writer-set-shape-text-auto-grow",
            "observer": None,
            "arguments": ["enabled"],
            "argument_defaults": {"draw_page_index": 0, "shape_index": 0},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_shape_text_geometry:text_frame_top_is_above_shape_bottom": {
                    "observer": "writer.document.shape_text_geometry",
                    "semantic_projection_map": {
                        "text_frame_top_is_above_shape_bottom": (
                            "text_frame_top_is_above_shape_bottom"
                        )
                    },
                },
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.caption.insert": {
            "command": "writer-insert-caption",
            "observer": None,
            "arguments": ["caption_text"],
            "argument_defaults": {"number_separator": ": "},
            "optional_arguments": [
                "asset",
                "replace_at_cursor",
                "draw_page_index",
                "category",
                "separator_text_input",
                "position_choice",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": CAPTION_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.comment.thread.create": {
            "command": "writer-create-comment-thread",
            "observer": None,
            "arguments": ["comment_text", "author_name", "reply_text"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": COMMENT_CHECKPOINT_ROUTES,
            "history_step_count": 4,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.comment.insert": {
            "command": "writer-insert-comment",
            "observer": None,
            "arguments": [],
            "argument_defaults": {"text": ""},
            "optional_arguments": ["comment_id"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": COMMENT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.comment.create_after_text": {
            "command": "writer-create-comment-after-text",
            "observer": None,
            "arguments": ["preceding_text", "comment_id", "comment_text"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": COMMENT_CHECKPOINT_ROUTES,
            "checkpoint_observer_argument_map": {
                "writer.document.comment_state": {
                    "comment_text": "comment_text",
                },
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.comment.insert_text": {
            "command": "writer-set-unique-comment-text",
            "observer": None,
            "arguments": ["comment_id", "text"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": COMMENT_CHECKPOINT_ROUTES,
            "checkpoint_observer_argument_map": {
                "writer.document.comment_state": {"comment_text": "text"},
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.comment.resolve": {
            "command": "writer-resolve-unique-comment",
            "observer": None,
            "arguments": ["comment_id"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": COMMENT_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.comment.delete": {
            "command": "writer-delete-comments",
            "observer": None,
            "arguments": ["comment_id"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": COMMENT_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.comment.resolve_multiple": {
            "command": "writer-resolve-comments",
            "observer": None,
            "arguments": ["comment_ids"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": COMMENT_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.comment.delete_multiple": {
            "command": "writer-delete-comments",
            "observer": None,
            "arguments": ["comment_ids"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": COMMENT_CHECKPOINT_ROUTES,
            "history_policy": "contiguous_prior_intents",
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.comment.delete_all": {
            "command": "writer-delete-comments",
            "observer": None,
            "arguments": [],
            "optional_arguments": ["document_text", "first_comment_text", "operation"],
            "intent_operation_argument": "operation",
            "allowed_argument_values": {"operation": ["delete_all_comments"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                **COMMENT_CHECKPOINT_ROUTES,
                **HISTORY_CHECKPOINT_ROUTES,
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.delete": {
            "command": "writer-delete-paragraph",
            "observer": "writer.document.draw_page",
            "arguments": ["paragraph"],
            "semantic_projection_map": {"object_count": "object_count"},
            "observer_arguments": {},
            "artifact_observer": None,
        },
        "writer.paragraph.insert_break": {
            "command": "writer-insert-paragraph-break",
            "observer": None,
            "arguments": [],
            "optional_arguments": ["count", "break_type", "while_current_page"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PARAGRAPH_BREAK_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.insert_text_with_font_size": {
            "command": "writer-insert-text-with-font-size",
            "observer": "writer.document.font_size",
            "arguments": ["font_size", "text"],
            "semantic_projection_map": {"Text": "font_size_display"},
            "checkpoint_observer_routes": {
                "inspect_ui_control:Text": {
                    "observer": "writer.document.font_size",
                    "semantic_projection_map": {
                        "Text": "font_size_display",
                    },
                },
            },
            "effect_constraints": [
                {
                    "field": "font_size_display",
                    "operator": "equals_argument",
                    "argument": "font_size",
                },
            ],
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.document.insert_page_break": {
            "command": "writer-add-page-break",
            "observer": "writer.document.page_count",
            "arguments": [],
            "capability_aliases": ["writer.page_break.insert"],
            "capability_alias_operations": {
                "writer.page_break.insert": ["insert_page_break"],
            },
            "semantic_projection_map": {"page_count": "page_count"},
            "checkpoint_observer_routes": {
                "inspect_document:page_count": {
                    "observer": "writer.document.page_count",
                    "semantic_projection_map": {"page_count": "page_count"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.index.update_all": {
            "command": "writer-update-all-indexes",
            "observer": "writer.document_index.end_paragraph_text",
            "semantic_observer": "document_index_end_paragraph_text",
            "observer_arguments_from_checkpoint": True,
            "arguments": [],
            "semantic_projection_map": {"contains_text": "contains_text"},
            "checkpoint_observer_routes": {
                "document_index_end_paragraph_text:contains_text": {
                    "observer": "writer.document_index.end_paragraph_text",
                    "semantic_projection_map": {
                        "contains_text": "contains_text"
                    },
                },
                "inspect_document_indexes:count": {
                    "observer": "writer.document.index_count",
                    "semantic_projection_map": {"count": "count"},
                },
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
        },
        "writer.history.undo": {
            "command": "writer-undo",
            "observer": None,
            "capability_aliases": [
                "writer.edit.undo",
                "document.history.undo",
                "editor.history.undo",
                "writer.document.undo",
                "writer.document.history",
            ],
            "capability_alias_operations": {
                "writer.edit.undo": ["undo_last_action"],
                "writer.document.undo": ["undo"],
                "writer.document.history": ["undo", "undo_last_change"],
            },
            "arguments": [],
            "argument_defaults": {"count": 1},
            "optional_arguments": ["style_name"],
            "history_preparation": {
                "argument": "style_name",
                "kind": "frame_style_new_by_example",
                "step_count": 2,
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": HISTORY_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.history.redo": {
            "command": "writer-redo",
            "observer": None,
            "capability_aliases": ["editor.history.redo"],
            "arguments": [],
            "argument_defaults": {"count": 1, "prepare_undo_count": 0},
            "history_policy": "contiguous_prior_intents",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": HISTORY_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "document.script.resolve": {
            "command": "resolve-script",
            "observer": None,
            "arguments": ["document_type", "command"],
            "semantic_projection_map": {"script": "resolved"},
            "result_projection_map": {"script": "resolved"},
            "verification_mode": "operation_result",
            "artifact_observer": None,
        },
        "writer.spelling.discover": {
            "command": "writer-discover-spelling-errors",
            "observer": None,
            "arguments": ["locale"],
            "argument_defaults": {"max_errors": 16},
            "optional_arguments": ["words"],
            "semantic_projection_map": {},
            "verification_mode": "operation_result",
            "artifact_observer": None,
            "experimental": True,
        },
        "writer.paragraph_classification.apply_level": {
            "command": "writer-apply-paragraph-classification",
            "observer": "writer.paragraph.classification",
            "capability_aliases": ["writer.classification.paragraph.select_level"],
            "capability_alias_operations": {
                "writer.classification.paragraph.select_level": [
                    "select_classification"
                ]
            },
            "arguments": ["classification"],
            "optional_arguments": ["intellectual_property_part"],
            "semantic_projection_map": {
                "text_slice": "text_slice",
                "HeaderIsOn": "HeaderIsOn",
            },
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "observe_document_text:substring": {
                    "observer": "writer.paragraph.classification",
                    "semantic_projection_map": {"substring": "text_slice"},
                },
                "writer_document_text:text_slice": {
                    "observer": "writer.paragraph.classification",
                    "semantic_projection_map": {"text_slice": "text_slice"},
                },
                "observe_document_page_style:header_enabled": {
                    "observer": "writer.paragraph.classification",
                    "semantic_projection_map": {
                        "header_enabled": "HeaderIsOn"
                    },
                },
                "writer_page_style:HeaderIsOn": {
                    "observer": "writer.paragraph.classification",
                    "semantic_projection_map": {"HeaderIsOn": "HeaderIsOn"},
                },
            },
            "checkpoint_observer_argument_map": {
                "writer.paragraph.classification": {
                    "classification": "classification",
                    "intellectual_property_part": "intellectual_property_part"
                }
            },
            "artifact_observer": None,
        },
        "writer.classification.document.select_level": {
            "command": "writer-apply-document-classification",
            "observer": None,
            "arguments": ["classification"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "observe_document_header:text": {
                    "observer": "writer.page_style.text",
                    "observer_arguments": {
                        "projection": "header.default.text",
                    },
                    "semantic_projection_map": {"text": "text"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.classification.document_and_paragraph.apply": {
            "command": "writer-apply-document-and-paragraph-classification",
            "observer": None,
            "arguments": ["document_classification", "paragraph_classification"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "observe_document_text:substring": {
                    "observer": "writer.paragraph.classification",
                    "semantic_projection_map": {"substring": "text_slice"},
                },
                "observe_document_header:text": {
                    "observer": "writer.page_style.text",
                    "observer_arguments": {
                        "projection": "header.default.text",
                    },
                    "semantic_projection_map": {"text": "text"},
                },
            },
            "checkpoint_observer_argument_map": {
                "writer.paragraph.classification": {
                    "classification": "paragraph_classification"
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.document.identity_noop.table_count": {
            "command": None,
            "observer": "writer.document.table_count",
            "arguments": [],
            "semantic_projection_map": {"count": "count"},
            "artifact_observer": None,
            "execution_mode": "identity_zero_action",
        },
        "writer.document.identity_noop.table_state": {
            "command": None,
            "observer": "writer.document.table_state",
            "arguments": [],
            "semantic_projection_map": {
                "table.count": "table_count",
                "table.rows": "rows",
                "table.columns": "columns",
                "table.cell.text": "cells",
            },
            "artifact_observer": None,
            "execution_mode": "identity_zero_action",
        },
        "writer.barcode.insert": {
            "command": "writer-insert-barcode",
            "observer": "writer.document.draw_object_properties",
            "arguments": ["payload", "type"],
            "argument_defaults": {
                "error_correction": 1,
                "border": 1,
            },
            "observer_arguments": {
                "object_index": 0,
                "property_paths": [
                    "BarCodeProperties.Payload",
                    "BarCodeProperties.ErrorCorrection",
                    "BarCodeProperties.Border",
                    "BarCodeProperties.Type",
                ],
            },
            "semantic_projection_map": {
                "BarCodeProperties.Payload": "BarCodeProperties.Payload",
                "BarCodeProperties.ErrorCorrection": (
                    "BarCodeProperties.ErrorCorrection"
                ),
                "BarCodeProperties.Border": "BarCodeProperties.Border",
                "BarCodeProperties.Type": "BarCodeProperties.Type",
            },
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_document_qr_code:payload": {
                    "observer": "writer.document.barcode",
                    "semantic_projection_map": {"payload": "payload"},
                },
                "inspect_document_qr_code:error_correction": {
                    "observer": "writer.document.barcode",
                    "semantic_projection_map": {
                        "error_correction": "error_correction"
                    },
                },
                "inspect_document_qr_code:border": {
                    "observer": "writer.document.barcode",
                    "semantic_projection_map": {"border": "border"},
                },
            },
            "artifact_observer": None,
        },
        "writer.signature_line.insert": {
            "command": "writer-insert-signature-line",
            "observer": None,
            "arguments": [
                "suggested_signer_name",
                "suggested_signer_title",
                "suggested_signer_email",
                "can_add_comments",
                "signing_instructions",
            ],
            "argument_defaults": {"show_sign_date": True},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                f"inspect_draw_page_object:{projection}": {
                    "observer": "writer.document.signature_line",
                    "semantic_projection_map": {projection: projection},
                }
                for projection in (
                    "SignatureLineSuggestedSignerName",
                    "SignatureLineSuggestedSignerTitle",
                    "SignatureLineSuggestedSignerEmail",
                    "SignatureLineCanAddComment",
                    "SignatureLineShowSignDate",
                    "SignatureLineSigningInstructions",
                )
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.paragraph.set_bullet_character": {
            "command": "writer-set-paragraph-bullet-character",
            "observer": "writer.paragraph.bullet_character",
            "capability_aliases": [
                "writer.list_format.select_bullet_character",
                "writer.character_picker.select_character_by_hex",
            ],
            "capability_alias_operations": {
                "writer.character_picker.select_character_by_hex": [
                    "set_paragraph_bullet_character"
                ],
            },
            "intent_argument_map": {
                "hex_code_point": {
                    "target": "bullet_character",
                    "transform": "unicode_code_point",
                }
            },
            "arguments": ["bullet_character"],
            "optional_arguments": ["preset_position", "font_name"],
            "argument_defaults": {
                "paragraph_index": 0,
                "level_index": 0,
            },
            "observer_arguments": {
                "paragraph_index": 0,
                "level_index": 0,
            },
            "semantic_projection_map": {"BulletChar": "bullet_character"},
            "checkpoint_observer_routes": {
                "None:BulletChar": {
                    "observer": "writer.paragraph.bullet_character",
                    "semantic_projection_map": {
                        "BulletChar": "bullet_character"
                    },
                },
                "read_paragraph_numbering_level:bullet_char": {
                    "observer": "writer.paragraph.bullet_character",
                    "semantic_projection_map": {
                        "bullet_char": "bullet_character"
                    },
                },
            },
            "artifact_observer": None,
        },
        "writer.list.numbering_format.set": {
            "command": "writer-configure-hierarchical-numbered-item",
            "observer": None,
            "arguments": [
                "text",
                "level_increase",
                "numbering_format",
                "displayed_sublevel_increase",
            ],
            "argument_defaults": {"paragraph_index": 0},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.list.start_value.increase": {
            "command": "writer-increase-list-start-value",
            "observer": None,
            "arguments": ["numbering_format", "start_value_increase"],
            "argument_defaults": {"paragraph_index": 0},
            "history_policy": "contiguous_prior_intents",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": LIST_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.table.set_cells": {
            "command": "writer-set-table-cells",
            "observer": "writer.document.table_state",
            "arguments": ["table_index", "cells"],
            "observer_argument_map": {
                "table_index": "table_index",
                "cell_names": {"keys_of": "cells"},
            },
            "semantic_projection_map": {
                "table": "table",
                "cells": "cells",
            },
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"count": "table_count"},
                },
                "parse_tables:row_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"row_count": "rows"},
                },
                "parse_tables:cells": {
                    "observer": "writer.document.table_cell_list",
                    "semantic_projection_map": {"cells": "cells"},
                },
            },
            "artifact_observer": None,
        },
        "writer.table.set_cells_with_tracking": {
            "command": "writer-set-table-cells-with-tracking",
            "observer": "writer.document.table_state",
            "arguments": ["table_index", "cells"],
            "observer_argument_map": {
                "table_index": "table_index",
                "cell_names": {"keys_of": "cells"},
            },
            "semantic_projection_map": {
                "table": "table",
                "cells": "cells",
            },
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"count": "table_count"},
                },
                "parse_tables:row_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"row_count": "rows"},
                },
                "parse_tables:cells": {
                    "observer": "writer.document.table_cell_list",
                    "semantic_projection_map": {"cells": "cells"},
                },
            },
            "artifact_observer": None,
        },
        "writer.table.insert": {
            "command": "writer-insert-named-table",
            "observer": None,
            "arguments": ["name", "column_count", "row_count"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:name": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"name": "table_name"},
                },
                "parse_tables:row_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"row_count": "rows"},
                },
                "parse_tables:column_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"column_count": "columns"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.table.column.delete": {
            "command": "writer-delete-table-column",
            "observer": "writer.document.table_structure_format",
            "arguments": [
                "table_index",
                "target_cell",
                "verification_cell",
                "baseline_rows",
                "baseline_columns",
                "axis",
                "dimension_delta",
            ],
            "observer_argument_map": {
                "table_index": "table_index",
                "pre_cell": "target_cell",
                "post_cell": "verification_cell",
                "baseline_rows": "baseline_rows",
                "baseline_columns": "baseline_columns",
                "axis": "axis",
                "dimension_delta": "dimension_delta",
            },
            "semantic_projection_map": {"font_style": "font_style"},
            "checkpoint_observer_routes": TABLE_STRUCTURE_FONT_ROUTES,
            "checkpoint_observer_argument_map": {
                "writer.document.table_structure_format": {
                    "table_index": "table_index",
                    "pre_cell": "target_cell",
                    "post_cell": "verification_cell",
                    "baseline_rows": "baseline_rows",
                    "baseline_columns": "baseline_columns",
                    "axis": "axis",
                    "dimension_delta": "dimension_delta",
                },
            },
            "effect_constraints": [
                {"field": "columns", "operator": "decrease_by", "value": 1},
            ],
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.table.column.insert": {
            "command": "writer-insert-table-column",
            "observer": "writer.document.table_structure_format",
            "arguments": [
                "table_index",
                "target_cell",
                "position",
                "verification_cell",
                "baseline_rows",
                "baseline_columns",
                "axis",
                "dimension_delta",
            ],
            "observer_argument_map": {
                "table_index": "table_index",
                "pre_cell": "target_cell",
                "post_cell": "verification_cell",
                "baseline_rows": "baseline_rows",
                "baseline_columns": "baseline_columns",
                "axis": "axis",
                "dimension_delta": "dimension_delta",
            },
            "semantic_projection_map": {"font_style": "font_style"},
            "checkpoint_observer_routes": TABLE_STRUCTURE_FONT_ROUTES,
            "checkpoint_observer_argument_map": {
                "writer.document.table_structure_format": {
                    "table_index": "table_index",
                    "pre_cell": "target_cell",
                    "post_cell": "verification_cell",
                    "baseline_rows": "baseline_rows",
                    "baseline_columns": "baseline_columns",
                    "axis": "axis",
                    "dimension_delta": "dimension_delta",
                },
            },
            "effect_constraints": [
                {"field": "columns", "operator": "increase_by", "value": 1},
            ],
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.table.row.insert": {
            "command": "writer-insert-table-row",
            "observer": "writer.document.table_structure_format",
            "arguments": [
                "table_index",
                "target_cell",
                "position",
                "verification_cell",
                "baseline_rows",
                "baseline_columns",
                "axis",
                "dimension_delta",
            ],
            "observer_argument_map": {
                "table_index": "table_index",
                "pre_cell": "target_cell",
                "post_cell": "verification_cell",
                "baseline_rows": "baseline_rows",
                "baseline_columns": "baseline_columns",
                "axis": "axis",
                "dimension_delta": "dimension_delta",
            },
            "semantic_projection_map": {"font_style": "font_style"},
            "checkpoint_observer_routes": TABLE_STRUCTURE_FONT_ROUTES,
            "checkpoint_observer_argument_map": {
                "writer.document.table_structure_format": {
                    "table_index": "table_index",
                    "pre_cell": "target_cell",
                    "post_cell": "verification_cell",
                    "baseline_rows": "baseline_rows",
                    "baseline_columns": "baseline_columns",
                    "axis": "axis",
                    "dimension_delta": "dimension_delta",
                },
            },
            "effect_constraints": [
                {"field": "rows", "operator": "increase_by", "value": 1},
            ],
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.table.style": {
            "command": "writer-apply-table-style",
            "observer": None,
            "arguments": ["table_index", "style_name"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": TABLE_STYLE_CHECKPOINT_ROUTES,
            "checkpoint_observer_argument_map": {
                "writer.document.table_pagination": {
                    "table_index": "table_index",
                },
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.table.convert_selected_text": {
            "command": "writer-convert-document-text-to-table",
            "observer": None,
            "arguments": ["delimiter", "first_row_as_heading"],
            "optional_arguments": ["source_text", "start_offset", "end_offset"],
            "argument_defaults": {"first_row_as_heading": False},
            "capability_aliases": ["writer.table.convert_text"],
            "capability_alias_operations": {
                "writer.table.convert_text": ["convert_selected_text_to_table"],
            },
            "intent_argument_map": {"text": "source_text"},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"count": "table_count"},
                },
                "parse_tables:row_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"row_count": "rows"},
                },
                "parse_tables:column_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"column_count": "columns"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.table.split": {
            "command": "writer-split-unique-table",
            "observer": None,
            "arguments": ["row", "heading_mode"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:count": {
                    "observer": "writer.document.table_count",
                    "semantic_projection_map": {"count": "count"},
                },
                "parse_tables:row_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"row_count": "rows"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.table.sort_unique": {
            "command": "writer-sort-unique-table",
            "observer": None,
            "arguments": [],
            "optional_arguments": ["direction"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:cells": {
                    "observer": "writer.document.table_cell_list",
                    "semantic_projection_map": {"cells": "cells"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.text.sort_source_records": {
            "command": "writer-sort-source-records",
            "observer": None,
            "arguments": [
                "source_text",
                "direction",
                "comparison_type",
                "separator",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": DOCUMENT_TEXT_SLICE_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.table.import_visible_calc_used_range": {
            "command": "writer-import-visible-calc-used-range",
            "observer": None,
            "arguments": ["source_asset"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:count": {
                    "observer": "writer.document.table_count",
                    "semantic_projection_map": {"count": "count"},
                },
                "parse_tables:row_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"row_count": "rows"},
                },
                "parse_tables:cells": {
                    "observer": "writer.document.table_cell_list",
                    "semantic_projection_map": {"cells": "cells"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.dde.paste_source_cells": {
            "command": "writer-paste-calc-cells-as-dde",
            "observer": None,
            "arguments": ["cells", "source_range", "selected_format"],
            "optional_arguments": ["destination_scope"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:count": {
                    "observer": "writer.document.table_count",
                    "semantic_projection_map": {"count": "count"},
                },
                "parse_tables:cells": {
                    "observer": "writer.document.table_cell_list",
                    "semantic_projection_map": {"cells": "cells"},
                },
                "document_footnotes:string": {
                    "observer": "writer.document.note_state",
                    "observer_arguments": {"note_type": "footnote"},
                    "semantic_projection_map": {"string": "text"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.dde.update_source_cells": {
            "command": "writer-update-dde-source-cells",
            "observer": None,
            "arguments": ["cells"],
            "history_policy": "contiguous_prior_intents",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:cells": {
                    "observer": "writer.document.table_cell_list",
                    "semantic_projection_map": {"cells": "cells"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.dde.materialize_unique_table": {
            "command": "writer-materialize-unique-dde-table",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:count": {
                    "observer": "writer.document.table_count",
                    "semantic_projection_map": {"count": "count"},
                },
                "parse_tables:row_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"row_count": "rows"},
                },
                "parse_tables:cells": {
                    "observer": "writer.document.table_cell_list",
                    "semantic_projection_map": {"cells": "cells"},
                },
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.table.background.set_all_cells": {
            "command": "writer-set-all-table-cell-backgrounds",
            "observer": None,
            "arguments": ["hex_rgb", "table_index"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:background_color_hex": {
                    "observer": "writer.document.table_cell_background",
                    "semantic_projection_map": {
                        "background_color_hex": "background_color_hex"
                    },
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.table.background.configure": {
            "command": "writer-configure-table-background-rgb",
            "observer": None,
            "arguments": ["table", "red", "green", "blue"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": TABLE_BACKGROUND_RGB_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.table.properties.configure": {
            "command": "writer-configure-table-general-properties",
            "observer": None,
            "arguments": ["table", "properties"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": TABLE_GENERAL_PROPERTY_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.table.text_flow.configure": {
            "command": "writer-configure-table-text-flow",
            "observer": None,
            "arguments": ["table", "properties"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": TABLE_TEXT_FLOW_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.columns.apply_settings": {
            "command": "writer-configure-page-columns",
            "observer": None,
            "arguments": ["count", "spacing", "unit", "enabled"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": COLUMNS_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.paragraph.settings.apply": {
            "command": "writer-configure-paragraph-outline-numbering",
            "observer": None,
            "arguments": [
                "outline_level",
                "numbering_style",
                "restart_enabled",
                "restart_increment_count",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PARAGRAPH_OUTLINE_NUMBERING_ROUTES,
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.table.borders.configure": {
            "command": "writer-configure-table-border-options",
            "observer": "writer.document.table_border_options",
            "arguments": ["table", "options"],
            "semantic_projection_map": {
                "borders.merge_adjacent_line_styles.selected": (
                    "merge_adjacent_line_styles_selected"
                ),
            },
            "checkpoint_observer_routes": {
                "inspect_table_properties:borders.merge_adjacent_line_styles.selected": {
                    "observer": "writer.document.table_border_options",
                    "semantic_projection_map": {
                        "borders.merge_adjacent_line_styles.selected": (
                            "merge_adjacent_line_styles_selected"
                        ),
                    },
                },
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.table.delete_row": {
            "command": "writer-delete-and-accept-table-row",
            "observer": None,
            "arguments": ["row"],
            "optional_arguments": ["table_index"],
            "checkpoint_argument_map": {"table_index": ["table"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:row_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"row_count": "rows"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.table.column.modify": {
            "command": "writer-insert-and-delete-tracked-column",
            "observer": None,
            "arguments": ["insert_count", "delete_count"],
            "optional_arguments": ["table_index"],
            "checkpoint_argument_map": {"table_index": ["table", "table_index"]},
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:column_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"column_count": "columns"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.table.paste_spreadsheet_selection": {
            "command": "writer-materialize-spreadsheet-cells-as-table",
            "observer": None,
            "arguments": ["cells"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:count": {
                    "observer": "writer.document.table_projection",
                    "semantic_projection_map": {"count": "count"},
                },
                "parse_tables:row_count": {
                    "observer": "writer.document.table_projection",
                    "semantic_projection_map": {"row_count": "row_count"},
                },
                "parse_tables:cells": {
                    "observer": "writer.document.table_projection",
                    "semantic_projection_map": {"cells": "cells"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.find_replace.replace_all": {
            "command": "writer-replace-all",
            "observer": "writer.document.endnote_count",
            "capability_aliases": [
                "writer.search_replace.replace_all",
                "writer.search.replace_all",
            ],
            "intent_argument_map": {
                "find_text": "search_term",
                "search_text": "search_term",
                "query": "search_term",
                "replacement": "replacement_term",
                "replacement_text": "replacement_term",
                "match_case_enabled": "case_sensitive",
                "regular_expressions_enabled": "regular_expression_enabled",
            },
            "inherited_intent_arguments": {
                "find_text": ["find_text", "search_term"]
            },
            "arguments": ["search_term"],
            "argument_defaults": {
                "replacement_term": "",
                "case_sensitive": False,
                "similarity_enabled": False,
                "regular_expression_enabled": False,
            },
            "optional_arguments": ["include_diacritics"],
            "history_policy": "contiguous_prior_intents",
            "observer_arguments": {},
            "semantic_projection_map": {"count": "count"},
            "checkpoint_observer_routes": {
                "document_text:full_text": {
                    "observer": "writer.document.text",
                    "semantic_projection_map": {"full_text": "full_text"},
                },
                "document_text:substring": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"substring": "substring"},
                },
                "writer_document:text_range": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"text_range": "substring"},
                },
                "inspect_document:text": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"text": "substring"},
                },
                "document_endnotes:count": {
                    "observer": "writer.document.endnote_count",
                    "semantic_projection_map": {"count": "count"},
                },
            },
            "artifact_observer": "source_checkpoint_channels",
            "externally_validated_request": True,
        },
        "writer.document.insert_text": {
            "command": "writer-insert-text",
            "observer": "writer.document.text",
            "arguments": ["text"],
            "semantic_projection_map": {"full_text": "full_text"},
            "checkpoint_observer_routes": {
                "document_text:full_text": {
                    "observer": "writer.document.text",
                    "semantic_projection_map": {"full_text": "full_text"},
                }
            },
            "artifact_observer": None,
        },
        "writer.text_field.insert": {
            "command": "writer-insert-input-text-field",
            "observer": None,
            "arguments": ["text"],
            "optional_arguments": ["field_type"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_text_field:content": {
                    "observer": "writer.document.text_field",
                    "semantic_projection_map": {"content": "content"},
                },
                "inspect_text_field:supports_service": {
                    "observer": "writer.document.text_field",
                    "semantic_projection_map": {
                        "supports_service": "supports_service"
                    },
                },
            },
            "artifact_observer": None,
        },
        "writer.field.set_variable.insert": {
            "command": "writer-insert-set-variable-field",
            "observer": None,
            "arguments": ["name", "value"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_document:first_text_element": {
                    "observer": "writer.document.text",
                    "semantic_projection_map": {
                        "first_text_element": "full_text"
                    },
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.field.statistics.page_count.insert": {
            "command": "writer-insert-page-count-statistics-field",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_document:first_text_element": {
                    "observer": "writer.document.text",
                    "semantic_projection_map": {
                        "first_text_element": "full_text"
                    },
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.bibliography.entry_field.insert": {
            "command": "writer-insert-local-page-bibliography-field",
            "observer": None,
            "arguments": ["identifier", "position", "type_description"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_text_fields:each_matching_field.value": {
                    "observer": "writer.document.bibliography_field",
                    "semantic_projection_map": {
                        "each_matching_field.value": "values"
                    },
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.bookmark.edit_text": {
            "command": "writer-replace-bookmark-text",
            "observer": None,
            "arguments": ["bookmark_index", "replacement_text", "commit"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "document_text:full_text": {
                    "observer": "writer.document.text",
                    "semantic_projection_map": {"full_text": "full_text"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.search_replace.replace_next": {
            "command": "writer-replace-next-matches",
            "observer": None,
            "arguments": [
                "find_text",
                "match_case_enabled",
                "replacement_text",
                "count",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "document_text:substring": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"substring": "substring"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.text.delete": {
            "command": "writer-delete-before-search-match",
            "observer": None,
            "arguments": [
                "find_text",
                "caret_direction",
                "caret_move_count",
                "delete_count",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_writer_document:text_range": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"text_range": "substring"},
                }
            },
            "artifact_observer": "connector_reopen",
            "externally_validated_request": True,
        },
        "writer.field.convert_to_text": {
            "command": "writer-convert-unique-field-to-text",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_text_fields:has_elements": {
                    "observer": "writer.document.text_field",
                    "observer_arguments": {"projection": "has_elements"},
                    "semantic_projection_map": {"has_elements": "has_elements"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.text_field.insert_input_user_field": {
            "command": "writer-insert-input-user-text-field",
            "observer": None,
            "arguments": [
                "user_field_name",
                "user_field_value",
                "input_field_reference",
            ],
            "optional_arguments": [
                "user_field_type",
                "user_field_number_format",
                "input_field_type",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_text_field:content": {
                    "observer": "writer.document.text_field",
                    "semantic_projection_map": {"content": "content"},
                },
                "inspect_text_field:supports_service": {
                    "observer": "writer.document.text_field",
                    "semantic_projection_map": {
                        "supports_service": "supports_service"
                    },
                },
            },
            "artifact_observer": None,
        },
        "writer.page_number.insert": {
            "command": "writer-insert-page-number",
            "observer": None,
            "arguments": [
                "position",
                "number_format",
            ],
            "argument_defaults": {
                "alignment": "Center",
                "mirror_on_even_pages": True,
                "include_page_total": False,
                "include_page_range_total": False,
                "fit_into_existing_margins": False,
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PAGE_NUMBER_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.field.insert_page_number": {
            "command": "writer-insert-page-number-fields",
            "observer": None,
            "arguments": ["operation"],
            "intent_operation_argument": "operation",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": DOCUMENT_TEXT_SLICE_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.page_style.set_numbering_format": {
            "command": "writer-set-page-numbering-format",
            "observer": None,
            "arguments": ["format"],
            "argument_defaults": {"page_style": "Standard"},
            "history_policy": "contiguous_prior_intents",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": DOCUMENT_TEXT_SLICE_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.page_numbering.configure": {
            "command": "writer-configure-page-numbering",
            "observer": None,
            "arguments": ["alignment"],
            "argument_defaults": {
                "position": "Bottom of page (Footer)",
                "mirror_on_even_pages": True,
                "include_page_total": False,
                "include_page_range_total": False,
                "fit_into_existing_margins": False,
                "number_format": "1, 2, 3, ...",
            },
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": PAGE_NUMBER_CHECKPOINT_ROUTES,
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.table.heading.repeat.set": {
            "command": "writer-set-table-repeat-heading",
            "observer": "writer.document.table_layout",
            "arguments": ["enabled"],
            "argument_defaults": {
                "table_index": 0,
                "header_row_count": 1,
            },
            "observer_argument_map": {"table_index": "table_index"},
            "semantic_projection_map": {
                "rows.count": "rows_count",
                "columns.count": "columns_count",
                "page_count": "page_count",
            },
            "artifact_observer": "source_checkpoint_channels",
        },
        "writer.table.convert_to_text": {
            "command": "writer-convert-table-to-text",
            "arguments": ["separator_mode"],
            "optional_arguments": ["separator"],
            "seed_policy": "original_fixture",
            "history_policy": "contiguous_prior_intents",
            "observer": None,
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_document_text:text_slice": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"text_slice": "substring"},
                },
                "parse_tables:count": {
                    "observer": "writer.document.table_count",
                    "semantic_projection_map": {"count": "count"},
                },
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.tracked_changes.accept_all": {
            "command": "writer-accept-all-tracked-changes",
            "observer": "writer.document.tracked_changes",
            "capability_aliases": [
                "writer.tracked_changes.accept",
                "writer.change_tracking.accept_all",
            ],
            "arguments": [],
            "optional_arguments": ["text"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_document_redlines:count": {
                    "observer": "writer.document.tracked_changes",
                    "semantic_projection_map": {"count": "pending_count"},
                },
                "observe_tracked_changes:change_count": {
                    "observer": "writer.document.tracked_changes",
                    "semantic_projection_map": {
                        "change_count": "pending_count"
                    },
                },
                "document_text:substring": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"substring": "substring"},
                },
                "writer_document:text_range": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"text_range": "substring"},
                },
                "parse_tables:count": {
                    "observer": "writer.document.table_count",
                    "semantic_projection_map": {"count": "count"},
                },
                "parse_tables:column_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"column_count": "columns"},
                },
            },
            "artifact_observer": None,
        },
        "writer.tracked_changes.change.accept": {
            "command": "writer-accept-unique-tracked-change",
            "observer": None,
            "arguments": ["text"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_document_text:substring": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"substring": "substring"},
                }
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.change_tracking.reject_selected": {
            "command": "writer-reject-unique-tracked-change",
            "observer": None,
            "arguments": ["text", "index"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "writer_document:text_range": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"text_range": "substring"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.tracked_changes.construct_and_reject_previous": {
            "command": "writer-construct-and-reject-previous-change",
            "observer": None,
            "arguments": [
                "first_text",
                "second_text",
                "third_text",
                "fourth_text",
                "fifth_text",
            ],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "writer_document:text_range": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"text_range": "substring"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.tracked_changes.accept_previous_twice": {
            "command": "writer-accept-change-after-two-previous",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "writer_document:text_range": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"text_range": "substring"},
                }
            },
            "artifact_observer": None,
            "mutation_requires_command_execution": True,
            "externally_validated_request": True,
        },
        "writer.tracked_changes.reject_next": {
            "command": "writer-reject-next-tracked-change",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "writer_document:text_range": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"text_range": "substring"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.tracked_changes.column_deletion.accept": {
            "command": "writer-accept-tracked-column-deletion",
            "observer": None,
            "arguments": ["change_index"],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:column_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"column_count": "columns"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.tracked_changes.column_insertion.reject": {
            "command": "writer-reject-tracked-column-insertion",
            "observer": None,
            "arguments": [],
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "parse_tables:column_count": {
                    "observer": "writer.document.table_state",
                    "semantic_projection_map": {"column_count": "columns"},
                }
            },
            "artifact_observer": None,
            "externally_validated_request": True,
        },
        "writer.tracked_changes.reject_all": {
            "command": "writer-reject-all-tracked-changes",
            "observer": None,
            "capability_aliases": ["writer.change_tracking.reject_all"],
            "arguments": [],
            "argument_defaults": {"repeat_count": 1},
            "optional_arguments": ["text"],
            "source_action_count_argument": "repeat_count",
            "semantic_projection_map": {},
            "checkpoint_observer_bundle": True,
            "checkpoint_observer_routes": {
                "inspect_document_redlines:count": {
                    "observer": "writer.document.tracked_changes",
                    "semantic_projection_map": {"count": "pending_count"},
                },
                "observe_tracked_changes:change_count": {
                    "observer": "writer.document.tracked_changes",
                    "semantic_projection_map": {
                        "change_count": "pending_count"
                    },
                },
                "inspect_tracked_changes:entry_count": {
                    "observer": "writer.document.tracked_changes",
                    "semantic_projection_map": {
                        "entry_count": "pending_count"
                    },
                },
                "extract_document_text:text": {
                    "observer": "writer.document.tracked_changes",
                    "semantic_projection_map": {"text": "text"},
                },
                "document_text:substring": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"substring": "substring"},
                },
                "writer_document:text_range": {
                    "observer": "writer.document.text_slice",
                    "semantic_projection_map": {"text_range": "substring"},
                },
            },
            "artifact_observer": None,
        },
    }
    identity_observer_catalog = {
        ("parse_tables", "count"): "writer.document.identity_noop.table_count",
    }

    def __init__(
        self,
        *,
        context: Any | None = None,
        uno_module: Any | None = None,
        connection_url: str | None = None,
        launcher: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self.context = context
        self.uno = uno_module
        self.connection_url = connection_url
        self.launcher = launcher
        self.desktop: Any | None = None
        self.document: Any | None = None
        self.owns_document = False
        self._seed_bundle: tempfile.TemporaryDirectory[str] | None = None
        self._operation_bundle: tempfile.TemporaryDirectory[str] | None = None
        self._dde_source_documents: list[Any] = []
        self._seed_artifact_path: Path | None = None
        self._dropdown_selection_index: int | None = None
        self._watermark_state: dict[str, Any] | None = None
        self._find_state: dict[str, Any] | None = None
        self._document_text_mutated = False

    def launch(self) -> ConnectorRecord:
        if self.launcher is None:
            details: Mapping[str, Any] = {"mode": "externally_launched"}
        else:
            details = dict(self.launcher())
            if details.get("passed") is False:
                raise ConnectorError("LibreOffice launcher reported failure")
        return ConnectorRecord("launch", True, details)

    def _load_uno(self) -> Any:
        if self.uno is None:
            try:
                import uno
            except ImportError as error:
                raise ConnectorError(
                    "UNO Python module is unavailable in this process"
                ) from error
            self.uno = uno
        return self.uno

    def connect(self) -> ConnectorRecord:
        uno = self._load_uno()
        if self.context is None:
            local_context = uno.getComponentContext()
            if self.connection_url:
                resolver = local_context.ServiceManager.createInstanceWithContext(
                    "com.sun.star.bridge.UnoUrlResolver", local_context
                )
                self.context = resolver.resolve(self.connection_url)
            else:
                self.context = local_context
        manager = self.context.ServiceManager
        self.desktop = manager.createInstanceWithContext(
            "com.sun.star.frame.Desktop", self.context
        )
        return ConnectorRecord(
            "connect",
            True,
            {
                "transport": "uno",
                "connection_url": self.connection_url or "in_process_context",
                "context_type": type(self.context).__name__,
            },
        )

    def _require_document(self) -> Any:
        if self.document is None:
            raise ConnectorError("No Writer document is attached")
        return self.document

    @staticmethod
    def _is_internal_odt_link(relative: str, members: set[str]) -> bool:
        normalized = PurePosixPath(relative).as_posix()
        if normalized in {"", ".", ".."} or normalized.startswith("../"):
            return False
        prefix = normalized.rstrip("/") + "/"
        return normalized in members or any(
            member.startswith(prefix) for member in members
        )

    @staticmethod
    def _relative_odt_links(path: Path) -> list[str]:
        if path.suffix.lower() != ".odt" or not zipfile.is_zipfile(path):
            return []
        href_attribute = "{http://www.w3.org/1999/xlink}href"
        text_hyperlink = (
            "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}a"
        )
        links: set[str] = set()
        with zipfile.ZipFile(path) as package:
            members = set(package.namelist())
            for xml_name in ("content.xml", "styles.xml"):
                if xml_name not in members:
                    continue
                root = ET.fromstring(package.read(xml_name))
                for element in root.iter():
                    if element.tag == text_hyperlink:
                        continue
                    href = element.attrib.get(href_attribute)
                    if not href or href.startswith("#"):
                        continue
                    parsed = urlsplit(href)
                    if parsed.scheme or parsed.netloc or parsed.path.startswith("/"):
                        continue
                    relative = unquote(parsed.path)
                    if not relative or LibreOfficeUNOConnector._is_internal_odt_link(
                        relative, members
                    ):
                        continue
                    links.add(relative)
        return sorted(links)

    def _step_linked_odt_resources(
        self, path: Path
    ) -> tuple[Path, dict[str, Path]]:
        links = [
            link
            for link in self._relative_odt_links(path)
            if not (path.parent / link).resolve().is_file()
        ]
        if not links:
            return path, {}
        source_root_value = os.environ.get("GUI_CLI_LO_SOURCE_ROOT")
        if not source_root_value:
            raise ConnectorError(
                "ODT has unresolved linked resources but GUI_CLI_LO_SOURCE_ROOT "
                "is not configured"
            )
        data_root = (
            Path(source_root_value).expanduser().resolve() / "sw/qa/uitest/data"
        )
        if not data_root.is_dir():
            raise ConnectorError(f"LibreOffice UITest data root does not exist: {data_root}")

        resolved_sources: dict[str, Path] = {}
        for link in links:
            name = PurePosixPath(link).name
            direct = data_root / name
            candidates = [direct] if direct.is_file() else sorted(data_root.rglob(name))
            if len(candidates) != 1:
                raise ConnectorError(
                    f"linked ODT resource {link!r} matched {len(candidates)} "
                    "official UITest assets"
                )
            resolved_sources[link] = candidates[0]

        if self._seed_bundle is not None:
            self._seed_bundle.cleanup()
        self._seed_bundle = tempfile.TemporaryDirectory(
            prefix="gui-cli-linked-odt-"
        )
        bundle_root = Path(self._seed_bundle.name).resolve()
        max_parent_depth = max(
            sum(1 for part in PurePosixPath(link).parts if part == "..")
            for link in links
        )
        document_dir = bundle_root.joinpath(
            *(f"document_{index}" for index in range(max_parent_depth))
        )
        document_dir.mkdir(parents=True, exist_ok=True)
        bundled_document = document_dir / path.name
        shutil.copy2(path, bundled_document)
        for link, source in resolved_sources.items():
            destination = (document_dir / link).resolve()
            try:
                destination.relative_to(bundle_root)
            except ValueError as error:
                raise ConnectorError(
                    f"linked ODT resource escapes temporary bundle: {link}"
                ) from error
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        return bundled_document, {
            link: (document_dir / link).resolve() for link in links
        }

    @staticmethod
    def _official_uitest_asset(asset: str) -> Path:
        relative = PurePosixPath(asset)
        if relative.is_absolute() or ".." in relative.parts or not relative.name:
            raise ConnectorError("UITest asset must be a safe relative path")
        source_root_value = os.environ.get("GUI_CLI_LO_SOURCE_ROOT")
        if not source_root_value:
            raise ConnectorError("GUI_CLI_LO_SOURCE_ROOT is not configured")
        data_root = (
            Path(source_root_value).expanduser().resolve() / "sw/qa/uitest/data"
        )
        direct = data_root.joinpath(*relative.parts)
        candidates = (
            [direct]
            if direct.is_file()
            else sorted(data_root.rglob(relative.name))
        )
        if len(candidates) != 1:
            raise ConnectorError(
                f"UITest asset {asset!r} matched {len(candidates)} official files"
            )
        return candidates[0]

    def _graphic_from_path(self, path: Path) -> Any:
        uno = self._load_uno()
        media = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
        media.Name = "URL"
        media.Value = uno.systemPathToFileUrl(str(path))
        provider = self._service("com.sun.star.graphic.GraphicProvider")
        graphic = provider.queryGraphic((media,))
        if graphic is None:
            raise ConnectorError("LibreOffice GraphicProvider rejected the asset")
        return graphic

    def _rebind_linked_odt_resources(
        self, document: Any, resources: Mapping[str, Path]
    ) -> list[str]:
        index_auto_mark_files = [
            path
            for link, path in resources.items()
            if PurePosixPath(link).suffix.lower() == ".sdi"
        ]
        if not index_auto_mark_files:
            return []
        if len(index_auto_mark_files) != 1:
            raise ConnectorError(
                "Writer document references multiple index auto-mark resources"
            )
        resource = index_auto_mark_files[0]
        if not resource.is_file():
            raise ConnectorError(
                f"prepared index auto-mark resource does not exist: {resource}"
            )
        try:
            document.IndexAutoMarkFileURL = self._load_uno().systemPathToFileUrl(
                str(resource)
            )
        except Exception as error:
            raise ConnectorError(
                "Writer document cannot bind IndexAutoMarkFileURL"
            ) from error
        return ["IndexAutoMarkFileURL"]

    @staticmethod
    def _refresh_writer_dynamic_fields(document: Any) -> bool:
        get_text_fields = getattr(document, "getTextFields", None)
        if not callable(get_text_fields):
            return False
        text_fields = get_text_fields()
        refresh = getattr(text_fields, "refresh", None)
        if not callable(refresh):
            raise ConnectorError(
                "Writer text-fields collection does not support refresh"
            )
        refresh()
        return True

    def reset(self, seed: Mapping[str, Any] | None = None) -> ConnectorRecord:
        if self.desktop is None:
            raise ConnectorError("connect must be called before reset")
        if self.document is not None and self.owns_document:
            self._close_document(self.document)
        self._dropdown_selection_index = None
        self._watermark_state = None
        self._find_state = None
        self._document_text_mutated = False
        seed = dict(seed or {})
        artifact_path = seed.get("artifact_path")
        if artifact_path is not None:
            if not isinstance(artifact_path, str) or not artifact_path:
                raise ConnectorError(
                    "Writer seed artifact_path must be a non-empty string"
                )
            path = Path(artifact_path).expanduser().resolve()
            if not path.is_file():
                raise ConnectorError(
                    f"Writer seed artifact does not exist: {path}"
                )
            if seed.get("text") not in (None, ""):
                raise ConnectorError(
                    "Writer seed cannot combine artifact_path with text"
                )
            uno = self._load_uno()
            load_path, linked_resources = self._step_linked_odt_resources(path)
            load_url = uno.systemPathToFileUrl(str(load_path))
            has_dde_sources = False
            if path.suffix.lower() == ".odt" and zipfile.is_zipfile(path):
                with zipfile.ZipFile(path) as package:
                    if "content.xml" in package.namelist():
                        root = ET.fromstring(package.read("content.xml"))
                        dde_tag = (
                            "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
                            "dde-source"
                        )
                        has_dde_sources = any(
                            item.tag == dde_tag for item in root.iter()
                        )
        else:
            path = None
            linked_resources = {}
            load_url = "private:factory/swriter"
            has_dde_sources = False
        self._seed_artifact_path = path
        load_properties = ()
        if has_dde_sources:
            update_mode = self._load_uno().createUnoStruct(
                "com.sun.star.beans.PropertyValue"
            )
            update_mode.Name = "UpdateDocMode"
            update_mode.Value = self._load_uno().Any("short", 0)
            load_properties = (update_mode,)
        self.document = self.desktop.loadComponentFromURL(
            load_url, "_blank", 0, load_properties
        )
        if self.document is None:
            raise ConnectorError("LibreOffice did not load a Writer document")
        self.owns_document = True
        rebound_link_properties = self._rebind_linked_odt_resources(
            self.document, linked_resources
        )
        dynamic_fields_refreshed = (
            False
            if has_dde_sources
            else self._refresh_writer_dynamic_fields(self.document)
        )
        if dynamic_fields_refreshed:
            self._process_events_to_idle()
        if path is None:
            text = seed.get("text", "")
            if not isinstance(text, str):
                raise ConnectorError("Writer seed text must be a string")
            self.document.Text.String = text
            details = {"document": "writer", "text": text}
            tables = seed.get("tables", [])
            if not isinstance(tables, list):
                raise ConnectorError("Writer seed tables must be a list")
            for table_index, table_seed in enumerate(tables):
                if not isinstance(table_seed, Mapping):
                    raise ConnectorError(
                        f"Writer seed table {table_index} must be an object"
                    )
                rows = table_seed.get("rows")
                columns = table_seed.get("columns")
                cells = table_seed.get("cells", {})
                if (
                    not isinstance(rows, int)
                    or rows < 1
                    or not isinstance(columns, int)
                    or columns < 1
                    or not isinstance(cells, Mapping)
                    or not all(
                        isinstance(name, str)
                        and name
                        and isinstance(value, str)
                        for name, value in cells.items()
                    )
                ):
                    raise ConnectorError(
                        f"Writer seed table {table_index} is invalid"
                    )
                table = self.document.createInstance(
                    "com.sun.star.text.TextTable"
                )
                table.initialize(rows, columns)
                self.document.Text.insertTextContent(
                    self.document.Text.End, table, False
                )
                for cell_name, value in cells.items():
                    try:
                        table.getCellByName(cell_name).String = value
                    except Exception as error:
                        raise ConnectorError(
                            f"Writer seed table cell does not exist: {cell_name}"
                        ) from error
            tracked_text = seed.get("tracked_insertion_text")
            if tracked_text is not None:
                if (
                    not isinstance(tracked_text, str)
                    or not tracked_text
                    or text
                    or tables
                ):
                    raise ConnectorError(
                        "tracked_insertion_text requires an otherwise blank seed"
                    )
                self.document.RecordChanges = True
                cursor = self.document.Text.createTextCursor()
                self.document.Text.insertString(cursor, tracked_text, False)
                self.document.RecordChanges = False
                pending = self._collection_count(self.document.Redlines)
                if pending < 1:
                    raise ConnectorError(
                        "Writer seed did not create a tracked insertion"
                    )
                details["tracked_insertion_text"] = tracked_text
                details["pending_changes"] = pending
            details["tables"] = len(tables)
        else:
            details = {
                "document": "writer",
                "artifact_path": str(path),
                "artifact_loaded": True,
                "linked_resources": sorted(linked_resources),
                "rebound_link_properties": rebound_link_properties,
            }
        details["dynamic_fields_refreshed"] = dynamic_fields_refreshed
        return ConnectorRecord(
            "reset", True, details
        )

    @staticmethod
    def _collection_count(collection: Any) -> int:
        get_count = getattr(collection, "getCount", None)
        if callable(get_count):
            return int(get_count())
        return len(collection)

    @staticmethod
    def _measurement_mm100(value: str) -> int:
        match = re.fullmatch(
            r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(mm|cm|in|pt)\s*",
            value,
            re.IGNORECASE,
        )
        if match is None:
            raise ConnectorError("shape size must include a supported unit")
        magnitude = float(match.group(1))
        if magnitude <= 0:
            raise ConnectorError("shape size must be positive")
        factor = {"mm": 100.0, "cm": 1000.0, "in": 2540.0, "pt": 2540.0 / 72.0}[
            match.group(2).lower()
        ]
        return int(round(magnitude * factor))

    def _writer_draw_shape(self, document: Any, arguments: Mapping[str, Any]) -> Any:
        page_index = int(arguments.get("draw_page_index", arguments.get("page_index", 0)))
        shape_index = int(arguments.get("shape_index", 0))
        if page_index != 0:
            raise ConnectorError("Writer exposes exactly one draw page")
        draw_page = document.DrawPage
        count = self._collection_count(draw_page)
        if shape_index < 0 or shape_index >= count:
            raise ConnectorError(f"shape_index {shape_index} does not exist")
        return draw_page.getByIndex(shape_index)

    def _discover_spelling_errors(
        self, document: Any, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        locale_name = arguments.get("locale")
        max_errors = arguments.get("max_errors", 16)
        if not isinstance(locale_name, str) or not re.fullmatch(
            r"[A-Za-z]{2,3}[_-][A-Za-z]{2}", locale_name
        ):
            raise ConnectorError("spelling locale must look like en_US")
        if (
            isinstance(max_errors, bool)
            or not isinstance(max_errors, int)
            or max_errors < 1
        ):
            raise ConnectorError("max_errors must be a positive integer")
        language, country = re.split(r"[_-]", locale_name, maxsplit=1)
        uno = self._load_uno()
        try:
            from com.sun.star.lang import Locale as UnoLocale
        except ImportError:
            locale = uno.createUnoStruct("com.sun.star.lang.Locale")
            locale.Language = language.lower()
            locale.Country = country.upper()
            locale.Variant = ""
        else:
            locale = UnoLocale(language.lower(), country.upper(), "")
        linguistic = self._service(
            "com.sun.star.linguistic2.LinguServiceManager"
        )
        spell_checker = linguistic.getSpellChecker()
        if not spell_checker.hasLocale(locale):
            raise ConnectorError(f"spell checker has no locale {locale_name}")
        break_iterator = self._service("com.sun.star.i18n.BreakIterator")
        text = str(document.Text.String)
        properties = uno.Any("[]com.sun.star.beans.PropertyValue", ())
        direct_words = arguments.get("words")

        def spell(word: str) -> Any:
            if direct_words is not None:
                return spell_checker.spell(word, locale, ())
            return uno.invoke(
                spell_checker,
                "spell",
                (word, locale, properties),
            )

        if direct_words is not None:
            if (
                not isinstance(direct_words, list)
                or not direct_words
                or not all(isinstance(word, str) and word for word in direct_words)
            ):
                raise ConnectorError("spelling words must be non-empty strings")
            errors = []
            for word in direct_words[:max_errors]:
                alternatives = spell(word)
                if alternatives is None:
                    continue
                errors.append(
                    {
                        "start": None,
                        "end": None,
                        "word": str(alternatives.getWord()),
                        "locale": {
                            "language": str(alternatives.getLocale().Language),
                            "country": str(alternatives.getLocale().Country),
                        },
                        "failure_type": int(alternatives.getFailureType()),
                        "alternatives": [
                            str(value) for value in alternatives.getAlternatives()
                        ],
                    }
                )
            return {
                "capability": "writer.spelling.discover",
                "locale": f"{locale.Language}_{locale.Country}",
                "ordering_basis": "explicit_input_words",
                "text_length": len(text),
                "errors": errors,
            }
        position = 0
        errors = []
        while position < len(text) and len(errors) < max_errors:
            boundary = uno.invoke(
                break_iterator,
                "nextWord",
                (text, position, locale, uno.Any("short", 2)),
            )
            start = int(boundary.startPos)
            end = int(boundary.endPos)
            if end <= position:
                position += 1
                continue
            position = end
            word = text[start:end]
            if not word or not any(character.isalpha() for character in word):
                continue
            alternatives = spell(word)
            if alternatives is None:
                continue
            errors.append(
                {
                    "start": start,
                    "end": end,
                    "word": str(alternatives.getWord()),
                    "locale": {
                        "language": str(alternatives.getLocale().Language),
                        "country": str(alternatives.getLocale().Country),
                    },
                    "failure_type": int(alternatives.getFailureType()),
                    "alternatives": [
                        str(value) for value in alternatives.getAlternatives()
                    ],
                }
            )
        return {
            "capability": "writer.spelling.discover",
            "locale": f"{locale.Language}_{locale.Country}",
            "ordering_basis": "document_text_break_iterator_from_start",
            "text_length": len(text),
            "errors": errors,
        }

    def _tracked_changes_ready(
        self, document: Any, tracked_text: Any
    ) -> tuple[int, bool]:
        pending = self._collection_count(document.Redlines)
        if tracked_text is None:
            if pending < 1:
                raise ConnectorError("Writer document has no tracked changes")
            return pending, False
        if not isinstance(tracked_text, str) or not tracked_text:
            raise ConnectorError("tracked-change text must be non-empty")
        current_text = str(document.Text.String)
        if pending:
            if not current_text.startswith(tracked_text):
                raise ConnectorError(
                    "Writer document does not contain the tracked input text"
                )
            return pending, False
        if current_text:
            raise ConnectorError(
                "Writer document contains text but no tracked insertion"
            )
        document.RecordChanges = True
        cursor = document.Text.createTextCursor()
        document.Text.insertString(cursor, tracked_text, False)
        pending = self._collection_count(document.Redlines)
        if pending < 1:
            raise ConnectorError("Writer did not create the tracked insertion")
        return pending, True

    @staticmethod
    def _paragraph(document: Any, index: int) -> Any:
        if index < 0:
            raise ConnectorError("paragraph_index must be non-negative")
        enumeration = document.Text.createEnumeration()
        for current in range(index + 1):
            if not enumeration.hasMoreElements():
                raise ConnectorError(f"paragraph_index {index} does not exist")
            paragraph = enumeration.nextElement()
        return paragraph

    @classmethod
    def _outline_tree(cls, document: Any) -> list[dict[str, Any]]:
        roots: list[dict[str, Any]] = []
        stack: list[tuple[int, dict[str, Any]]] = []
        for paragraph in cls._writer_paragraphs(document):
            text = str(paragraph.String)
            getter = getattr(paragraph, "getPropertyValue", None)
            level = int(
                getter("OutlineLevel")
                if callable(getter)
                else getattr(paragraph, "OutlineLevel", 0)
            )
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

    @staticmethod
    def _table(document: Any, index: int) -> Any:
        if index < 0:
            raise ConnectorError("table_index must be non-negative")
        tables = document.getTextTables()
        names = list(tables.getElementNames())
        if index >= len(names):
            raise ConnectorError(f"table_index {index} does not exist")
        return tables.getByName(names[index])

    def _script(self, command: str) -> Any:
        if not command or any(char in command for char in "?&|$ "):
            raise ConnectorError("LibreLogo command name is invalid")
        document = self._require_document()
        factory = self.context.getValueByName(
            "/singletons/com.sun.star.script.provider."
            "theMasterScriptProviderFactory"
        )
        if factory is None:
            raise ConnectorError("LibreOffice script-provider singleton is absent")
        provider = factory.createScriptProvider(document)
        script = provider.getScript(SCRIPT_URI % command)
        if script is None:
            raise ConnectorError(f"LibreLogo script did not resolve: {command}")
        return script

    def _service(self, name: str) -> Any:
        if self.context is None:
            raise ConnectorError("connect must be called before requesting services")
        return self.context.ServiceManager.createInstanceWithContext(
            name, self.context
        )

    def _process_events_to_idle(self) -> None:
        toolkit = self._service("com.sun.star.awt.Toolkit")
        process_events = getattr(toolkit, "processEventsToIdle", None)
        if callable(process_events):
            process_events()

    @staticmethod
    def _create_command_status_listener() -> Any:
        try:
            import unohelper
            from com.sun.star.frame import (
                XStatusListener,
            )
        except ImportError as error:
            raise ConnectorError(
                "UNO command-status listener interfaces are unavailable"
            ) from error

        class CommandStatusListener(XStatusListener, unohelper.Base):
            def __init__(self) -> None:
                self.state = None

            def statusChanged(self, event: Any) -> None:
                self.state = event.State

            def disposing(self, event: Any) -> None:
                del event

        return CommandStatusListener()

    def _command_status(self, document: Any, command: str) -> Any:
        if not command.startswith(".uno:") or any(
            character.isspace() for character in command
        ):
            raise ConnectorError("command status requires one .uno: command")
        uno = self._load_uno()
        url = uno.createUnoStruct("com.sun.star.util.URL")
        url.Complete = command
        transformer = self._service("com.sun.star.util.URLTransformer")
        parsed, url = transformer.parseStrict(url)
        if not parsed:
            raise ConnectorError(f"LibreOffice rejected command URL: {command}")
        dispatcher = document.getCurrentController().queryDispatch(
            url, "_self", 0
        )
        if dispatcher is None:
            raise ConnectorError(
                f"LibreOffice command dispatcher is unavailable: {command}"
            )
        listener = self._create_command_status_listener()
        dispatcher.addStatusListener(listener, url)
        dispatcher.removeStatusListener(listener, url)
        if listener.state is None:
            raise ConnectorError(
                f"LibreOffice did not report command status: {command}"
            )
        state = getattr(listener.state, "value", listener.state)
        if not isinstance(state, (str, int, float, bool, type(None))):
            raise ConnectorError(
                f"LibreOffice returned a non-scalar command status: {command}"
            )
        return state

    @staticmethod
    def _page_style(document: Any, style_name: str) -> Any:
        if not style_name:
            raise ConnectorError("page_style must be a non-empty string")
        page_styles = document.StyleFamilies.getByName("PageStyles")
        if not page_styles.hasByName(style_name):
            raise ConnectorError(f"page style does not exist: {style_name}")
        return page_styles.getByName(style_name)

    @staticmethod
    def _clear_undo_history(document: Any) -> bool:
        getter = getattr(document, "getUndoManager", None)
        manager = getter() if callable(getter) else getattr(document, "UndoManager", None)
        if manager is None:
            return False
        clear = getattr(manager, "clear", None)
        if not callable(clear):
            raise ConnectorError("Writer document undo manager cannot be cleared")
        clear()
        return True

    @staticmethod
    def _page_field_presentation(document: Any, text_object: Any) -> str:
        create_enumeration = getattr(text_object, "createEnumeration", None)
        if not callable(create_enumeration):
            return ""
        paragraphs = create_enumeration()
        while paragraphs.hasMoreElements():
            paragraph = paragraphs.nextElement()
            portions_factory = getattr(paragraph, "createEnumeration", None)
            if not callable(portions_factory):
                continue
            portions = portions_factory()
            while portions.hasMoreElements():
                portion = portions.nextElement()
                field = getattr(portion, "TextField", None)
                if field is None:
                    continue
                supports = getattr(field, "supportsService", None)
                if callable(supports) and not supports(
                    "com.sun.star.text.TextField.PageNumber"
                ):
                    continue
                presentation = getattr(field, "getPresentation", None)
                if callable(presentation):
                    value = str(presentation(False))
                else:
                    value = str(getattr(field, "String", ""))
                if value:
                    return value
        get_fields = getattr(document, "getTextFields", None)
        if not callable(get_fields):
            return ""
        fields = get_fields()
        create_field_enumeration = getattr(fields, "createEnumeration", None)
        if not callable(create_field_enumeration):
            return ""
        enumeration = create_field_enumeration()
        while enumeration.hasMoreElements():
            field = enumeration.nextElement()
            supports = getattr(field, "supportsService", None)
            if callable(supports) and not supports(
                "com.sun.star.text.TextField.PageNumber"
            ):
                continue
            get_anchor = getattr(field, "getAnchor", None)
            if not callable(get_anchor):
                continue
            anchor = get_anchor()
            get_text = getattr(anchor, "getText", None)
            if not callable(get_text):
                continue
            anchor_text = get_text()
            if anchor_text is not text_object and anchor_text != text_object:
                continue
            presentation = getattr(field, "getPresentation", None)
            value = (
                str(presentation(False))
                if callable(presentation)
                else str(getattr(field, "String", ""))
            )
            if value:
                return value
        return ""

    @staticmethod
    def _name_container_set(container: Any, name: str, value: Any) -> None:
        if container.hasByName(name):
            container.replaceByName(name, value)
        else:
            container.insertByName(name, value)

    @staticmethod
    def _locale_from_bcp47(uno: Any, language_tag: str) -> Any:
        parts = [part for part in language_tag.replace("_", "-").split("-") if part]
        if not parts or not parts[0].isalpha():
            raise ConnectorError(f"invalid date-format language tag: {language_tag!r}")
        locale = uno.createUnoStruct("com.sun.star.lang.Locale")
        locale.Language = parts[0].lower()
        country_index = next(
            (
                index
                for index, part in enumerate(parts[1:], start=1)
                if (len(part) == 2 and part.isalpha())
                or (len(part) == 3 and part.isdigit())
            ),
            None,
        )
        locale.Country = (
            parts[country_index].upper() if country_index is not None else ""
        )
        locale.Variant = "-".join(
            part
            for index, part in enumerate(parts[1:], start=1)
            if index != country_index
        )
        return locale

    @staticmethod
    def _bcp47_from_locale(locale: Any) -> str:
        parts = [str(locale.Language)]
        country = str(getattr(locale, "Country", ""))
        variant = str(getattr(locale, "Variant", ""))
        if country:
            parts.append(country)
        if variant:
            parts.append(variant)
        return "-".join(parts)

    @staticmethod
    def _unique_form_field(document: Any, field_type: str) -> Any:
        fields = document.getTextFields().createEnumeration()
        matches = []
        while fields.hasMoreElements():
            field = fields.nextElement()
            get_field_type = getattr(field, "getFieldType", None)
            if callable(get_field_type) and str(get_field_type()) == field_type:
                matches.append(field)
        if len(matches) != 1:
            raise ConnectorError(
                f"form-field operation requires exactly one {field_type} field; "
                f"found {len(matches)}"
            )
        return matches[0]

    @staticmethod
    def _dropdown_form_field_items(field: Any) -> list[str]:
        parameters = field.getParameters()
        if not parameters.hasByName(ODF_FORMDROPDOWN_LISTENTRY):
            return []
        return [
            str(item)
            for item in parameters.getByName(ODF_FORMDROPDOWN_LISTENTRY)
        ]

    def _set_dropdown_form_field_items(
        self, field: Any, items: list[str]
    ) -> None:
        parameters = field.getParameters()
        if items:
            uno = self._load_uno()
            method = (
                "replaceByName"
                if parameters.hasByName(ODF_FORMDROPDOWN_LISTENTRY)
                else "insertByName"
            )
            uno.invoke(
                parameters,
                method,
                (
                    ODF_FORMDROPDOWN_LISTENTRY,
                    uno.Any("[]string", tuple(items)),
                ),
            )
        elif parameters.hasByName(ODF_FORMDROPDOWN_LISTENTRY):
            parameters.removeByName(ODF_FORMDROPDOWN_LISTENTRY)
        if parameters.hasByName(ODF_FORMDROPDOWN_RESULT):
            parameters.removeByName(ODF_FORMDROPDOWN_RESULT)

    @staticmethod
    def _watermark_shape_state(shape: Any) -> dict[str, Any]:
        getter = getattr(shape, "getPropertyValue", None)
        if not callable(getter):
            raise ConnectorError("watermark shape has no property interface")
        get_string = getattr(shape, "getString", None)
        text = (
            str(get_string())
            if callable(get_string)
            else str(getattr(shape, "String", ""))
        )
        matrix = getter("Transformation")
        angle = int(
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
        )
        return {
            "text": text,
            "font": str(getter("CharFontName")),
            "angle": angle,
            "transparency": int(getter("FillTransparence")),
            "color": int(getter("FillColor")),
        }

    def _document_watermark_state(self, document: Any) -> dict[str, Any]:
        shapes = []
        draw_page = document.DrawPage
        for index in range(self._collection_count(draw_page)):
            shape = draw_page.getByIndex(index)
            name = str(getattr(shape, "Name", ""))
            if name.startswith("PowerPlusWaterMarkObject"):
                shapes.append(shape)
        if not shapes:
            return {
                "text": "",
                "font": "Liberation Sans",
                "angle": 45,
                "transparency": 50,
                "color": 0xC0C0C0,
            }
        states = [self._watermark_shape_state(shape) for shape in shapes]
        if any(state != states[0] for state in states[1:]):
            raise ConnectorError("document watermark shapes disagree")
        return states[0]

    @staticmethod
    def _annotation_fields(document: Any) -> list[Any]:
        fields = document.getTextFields().createEnumeration()
        annotations = []
        while fields.hasMoreElements():
            field = fields.nextElement()
            supports = getattr(field, "supportsService", None)
            if callable(supports) and supports(
                "com.sun.star.text.TextField.Annotation"
            ):
                annotations.append(field)
        return annotations

    @staticmethod
    def _text_portion_property(portion: Any, name: str) -> Any:
        getter = getattr(portion, "getPropertyValue", None)
        if not callable(getter):
            raise ConnectorError(
                f"Writer text portion does not expose {name}"
            )
        return getter(name)

    @classmethod
    def _replace_unique_form_field_result(
        cls, document: Any, field_type: str, replacement: str
    ) -> None:
        matches: list[tuple[Any, list[Any], Any]] = []
        blocks = document.Text.createEnumeration()
        while blocks.hasMoreElements():
            block = blocks.nextElement()
            create_portions = getattr(block, "createEnumeration", None)
            if not callable(create_portions):
                continue
            portions = create_portions()
            active = False
            separator = None
            result_ranges: list[Any] = []
            while portions.hasMoreElements():
                portion = portions.nextElement()
                portion_type = str(
                    cls._text_portion_property(portion, "TextPortionType")
                )
                if portion_type == "TextFieldStart":
                    if active:
                        raise ConnectorError(
                            "nested fieldmarks are not a safe form-field result target"
                        )
                    bookmark = cls._text_portion_property(portion, "Bookmark")
                    get_field_type = getattr(bookmark, "getFieldType", None)
                    active = bool(
                        callable(get_field_type)
                        and str(get_field_type()) == field_type
                    )
                    separator = None
                    result_ranges = []
                    continue
                if not active:
                    continue
                if portion_type == "TextFieldSeparator":
                    separator = portion
                    continue
                if portion_type == "TextFieldEnd":
                    if separator is None:
                        raise ConnectorError(
                            "form-field result has no TextFieldSeparator boundary"
                        )
                    matches.append((separator, list(result_ranges), block))
                    active = False
                    separator = None
                    result_ranges = []
                    continue
                if separator is not None and portion_type == "Text":
                    result_ranges.append(portion)
            if active:
                raise ConnectorError(
                    "form-field result has no TextFieldEnd boundary"
                )

        if len(matches) != 1:
            raise ConnectorError(
                f"form-field result requires exactly one {field_type} span; "
                f"found {len(matches)}"
            )
        separator, result_ranges, block = matches[0]
        if result_ranges:
            text = result_ranges[0].getText()
            cursor = text.createTextCursorByRange(result_ranges[0])
            cursor.gotoRange(result_ranges[-1].getEnd(), True)
            cursor.setString(replacement)
        else:
            text = separator.getText()
            text.insertString(separator.getEnd(), replacement, False)

    def _date_format_entries(
        self, document: Any, locale: Any
    ) -> list[dict[str, Any]]:
        formats = document.getNumberFormats()
        formatter = self._service("com.sun.star.util.NumberFormatter")
        formatter.attachNumberFormatsSupplier(document)
        entries = []
        for option_index, format_index in enumerate(
            range(DATE_FORMAT_INDEX_START, DATE_FORMAT_INDEX_END + 1)
        ):
            key = int(formats.getFormatIndex(format_index, locale))
            properties = formats.getByKey(key)
            entries.append(
                {
                    "option_index": option_index,
                    "format_index": format_index,
                    "key": key,
                    "sample": str(
                        formatter.convertNumberToString(
                            key, DATE_FORMAT_PREVIEW_VALUE
                        )
                    ),
                    "format_string": str(properties.FormatString),
                    "locale": properties.Locale,
                }
            )
        return entries

    def _date_form_field_state(self, document: Any) -> dict[str, Any]:
        field = self._unique_form_field(document, ODF_FORMDATE)
        parameters = field.getParameters()
        language_tag = str(
            parameters.getByName(ODF_FORMDATE_DATEFORMAT_LANGUAGE)
        )
        locale = self._locale_from_bcp47(self._load_uno(), language_tag)
        format_string = str(parameters.getByName(ODF_FORMDATE_DATEFORMAT))
        matches = [
            entry
            for entry in self._date_format_entries(document, locale)
            if entry["format_string"] == format_string
        ]
        selected = matches[0] if len(matches) == 1 else None
        return {
            "text": str(document.Text.String),
            "format_string": format_string,
            "format_language": language_tag,
            "selected_option_index": (
                selected["option_index"] if selected is not None else None
            ),
            "selected_format_sample": (
                selected["sample"] if selected is not None else None
            ),
        }

    def _select_date_form_field_format(
        self, document: Any, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        has_sample = "format_sample" in arguments
        has_index = "option_index" in arguments
        if has_sample == has_index:
            raise ConnectorError(
                "date format selection requires exactly one of format_sample "
                "or option_index"
            )
        field = self._unique_form_field(document, ODF_FORMDATE)
        parameters = field.getParameters()
        language_tag = str(
            parameters.getByName(ODF_FORMDATE_DATEFORMAT_LANGUAGE)
        )
        locale = self._locale_from_bcp47(self._load_uno(), language_tag)
        entries = self._date_format_entries(document, locale)
        if has_sample:
            sample = arguments.get("format_sample")
            if not isinstance(sample, str) or not sample:
                raise ConnectorError("format_sample must be a non-empty string")
            matches = [entry for entry in entries if entry["sample"] == sample]
            if len(matches) != 1:
                raise ConnectorError(
                    "format_sample must resolve to exactly one official Writer "
                    f"date format; found {len(matches)}"
                )
            selected = matches[0]
        else:
            option_index = arguments.get("option_index")
            if (
                isinstance(option_index, bool)
                or not isinstance(option_index, int)
                or option_index < 0
                or option_index >= len(entries)
            ):
                raise ConnectorError(
                    f"option_index must be between 0 and {len(entries) - 1}"
                )
            selected = entries[option_index]

        formatter = self._service("com.sun.star.util.NumberFormatter")
        formatter.attachNumberFormatsSupplier(document)
        current_format = str(parameters.getByName(ODF_FORMDATE_DATEFORMAT))
        formats = document.getNumberFormats()
        current_key = int(formats.queryKey(current_format, locale, False))
        current_date = None
        current_date_parameter = (
            str(parameters.getByName(ODF_FORMDATE_CURRENTDATE))
            if parameters.hasByName(ODF_FORMDATE_CURRENTDATE)
            else ""
        )
        try:
            if current_date_parameter:
                iso_locale = self._locale_from_bcp47(self._load_uno(), "en-US")
                iso_key = int(
                    formats.queryKey(
                        ODF_FORMDATE_CURRENTDATE_FORMAT, iso_locale, False
                    )
                )
                if iso_key < 0:
                    iso_key = int(
                        formats.addNew(
                            ODF_FORMDATE_CURRENTDATE_FORMAT, iso_locale
                        )
                    )
                current_date = float(
                    formatter.convertStringToNumber(
                        iso_key, current_date_parameter
                    )
                )
            elif current_key >= 0:
                current_date = float(
                    formatter.convertStringToNumber(
                        current_key, str(field.getPresentation(False))
                    )
                )
        except Exception:
            current_date = None

        selected_locale = selected["locale"]
        selected_language_tag = self._bcp47_from_locale(selected_locale)
        self._name_container_set(
            parameters, ODF_FORMDATE_DATEFORMAT, selected["format_string"]
        )
        self._name_container_set(
            parameters,
            ODF_FORMDATE_DATEFORMAT_LANGUAGE,
            selected_language_tag,
        )
        if current_date is not None:
            iso_locale = self._locale_from_bcp47(self._load_uno(), "en-US")
            iso_key = int(
                formats.queryKey(ODF_FORMDATE_CURRENTDATE_FORMAT, iso_locale, False)
            )
            if iso_key < 0:
                iso_key = int(
                    formats.addNew(ODF_FORMDATE_CURRENTDATE_FORMAT, iso_locale)
                )
            self._name_container_set(
                parameters,
                ODF_FORMDATE_CURRENTDATE,
                str(formatter.convertNumberToString(iso_key, current_date)),
            )
            self._replace_unique_form_field_result(
                document,
                ODF_FORMDATE,
                str(
                    formatter.convertNumberToString(
                        int(selected["key"]), current_date
                    )
                ),
            )
        self._process_events_to_idle()
        return {
            "selected_option_index": selected["option_index"],
            "selected_format_sample": selected["sample"],
            "format_string": selected["format_string"],
            "format_language": selected_language_tag,
            "current_date_parsed": current_date is not None,
            "presentation_updated": current_date is not None,
        }

    @staticmethod
    def _create_modify_password_handler(password: str) -> Any:
        try:
            import unohelper
            from com.sun.star.task import (
                XInteractionHandler,
            )
        except ImportError as error:
            raise ConnectorError(
                "UNO interaction-handler interfaces are unavailable"
            ) from error

        class ModifyPasswordHandler(unohelper.Base, XInteractionHandler):
            def __init__(self, value: str) -> None:
                self.value = value
                self.handled = 0

            def handle(self, request: Any) -> None:
                for continuation in request.getContinuations():
                    setter = getattr(
                        continuation, "setPasswordToModify", None
                    )
                    selector = getattr(continuation, "select", None)
                    if callable(setter) and callable(selector):
                        setter(self.value)
                        selector()
                        self.handled += 1
                        return

        return ModifyPasswordHandler(password)

    def _provide_modify_password(
        self, document: Any, password: str
    ) -> dict[str, Any]:
        if not password:
            raise ConnectorError("password must be a non-empty string")
        if not bool(document.isReadonly()):
            raise ConnectorError("Writer document is already editable")
        handler = self._create_modify_password_handler(password)
        uno = self._load_uno()
        arguments = [
            item
            for item in document.getArgs()
            if str(getattr(item, "Name", "")) != "InteractionHandler"
        ]
        interaction = uno.createUnoStruct(
            "com.sun.star.beans.PropertyValue"
        )
        interaction.Name = "InteractionHandler"
        interaction.Value = handler
        arguments.append(interaction)
        if not document.attachResource(document.getURL(), tuple(arguments)):
            raise ConnectorError(
                "Writer rejected the interaction handler media descriptor"
            )

        dispatcher = self._service("com.sun.star.frame.DispatchHelper")
        dispatcher.executeDispatch(
            document.getCurrentController().getFrame(),
            ".uno:EditDoc",
            "",
            0,
            (),
        )
        for _ in range(4):
            self._process_events_to_idle()
            if not bool(document.isReadonly()):
                break
        if handler.handled != 1:
            raise ConnectorError(
                "Writer did not request one password-to-modify continuation"
            )
        if bool(document.isReadonly()):
            raise ConnectorError("Writer rejected the modify password")
        return {
            "is_read_only": False,
            "interaction_requests_handled": handler.handled,
            "dispatch_command": ".uno:EditDoc",
        }

    def _save_and_reopen_read_only_protected(
        self,
        document: Any,
        *,
        destination_path: str,
        password: str,
        confirmation: str,
        reopen_path: str,
        format_hint: str | None = None,
        format_confirmation: str | None = None,
    ) -> dict[str, Any]:
        if not destination_path or not reopen_path:
            raise ConnectorError("save and reopen paths must be non-empty strings")
        if password != confirmation:
            raise ConnectorError("read-only password confirmation does not match")
        if not password:
            raise ConnectorError("read-only password must be non-empty")
        destination = PurePosixPath(destination_path)
        reopen = PurePosixPath(reopen_path)
        suffix = destination.suffix.lower()
        if suffix not in {".odt", ".docx"} or reopen.suffix.lower() != suffix:
            raise ConnectorError(
                "save and reopen paths must use the same supported Writer format"
            )
        if destination.name != reopen.name:
            raise ConnectorError("save and reopen paths must identify the same file")
        format_token = suffix.removeprefix(".")
        for name, value in (
            ("format", format_hint),
            ("format_confirmation", format_confirmation),
        ):
            if value is None:
                continue
            if not isinstance(value, str) or format_token not in value.casefold():
                raise ConnectorError(
                    f"{name} must agree with the destination Writer format"
                )

        settings = document.createInstance("com.sun.star.text.DocumentSettings")
        settings.setPropertyValue("LoadReadonly", True)
        uno = self._load_uno()
        properties = []
        for name, value in (
            ("FilterName", "writer8" if suffix == ".odt" else "Office Open XML Text"),
            ("Overwrite", True),
            ("PasswordToModify", password),
        ):
            item = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
            item.Name = name
            item.Value = value
            properties.append(item)

        if self._operation_bundle is not None:
            self._operation_bundle.cleanup()
        self._operation_bundle = tempfile.TemporaryDirectory(
            prefix="gui-cli-writer-save-"
        )
        saved_path = Path(self._operation_bundle.name) / destination.name
        saved_url = uno.systemPathToFileUrl(str(saved_path))
        document.storeAsURL(saved_url, tuple(properties))
        self._close_document(document)
        reopened = self.desktop.loadComponentFromURL(saved_url, "_blank", 0, ())
        if reopened is None:
            raise ConnectorError("LibreOffice did not reopen the protected document")
        self.document = reopened
        self.owns_document = True
        self._process_events_to_idle()
        return {
            "saved_format": suffix.removeprefix("."),
            "is_read_only": bool(reopened.isReadonly()),
        }

    def _adjust_paragraph_metrics(
        self,
        document: Any,
        *,
        metrics: Any,
        direction: Any,
        steps_per_metric: Any,
    ) -> dict[str, Any]:
        if (
            not isinstance(metrics, list)
            or not metrics
            or len(metrics) != len(set(metrics))
            or not all(metric in PARAGRAPH_METRIC_PROPERTIES for metric in metrics)
        ):
            raise ConnectorError(
                "metrics must be a non-empty unique list of paragraph metrics"
            )
        if direction not in {"increase", "decrease"}:
            raise ConnectorError("direction must be increase or decrease")
        if (
            isinstance(steps_per_metric, bool)
            or not isinstance(steps_per_metric, int)
            or steps_per_metric < 1
        ):
            raise ConnectorError("steps_per_metric must be a positive integer")
        paragraphs = self._writer_paragraphs(document)
        if len(paragraphs) != 1:
            raise ConnectorError(
                "paragraph metrics require exactly one unambiguous paragraph"
            )
        paragraph = paragraphs[0]
        property_names = [PARAGRAPH_METRIC_PROPERTIES[metric] for metric in metrics]
        delta = (steps_per_metric * 254 + 2) // 5
        if direction == "decrease":
            delta = -delta
        before = [int(getattr(paragraph, name)) for name in property_names]
        after = [value + delta for value in before]
        for metric, value in zip(metrics, after):
            if metric != "first_line_indent" and value < 0:
                raise ConnectorError(
                    "paragraph margin adjustment would cross the dialog minimum"
                )
        setter = getattr(paragraph, "setPropertyValues", None)
        if not callable(setter):
            raise ConnectorError(
                "target paragraph does not support atomic property updates"
            )
        setter(tuple(property_names), tuple(after))
        self._process_events_to_idle()
        return {
            "metrics": list(metrics),
            "direction": direction,
            "steps_per_metric": steps_per_metric,
            "delta_hundredth_mm": delta,
            "before": dict(zip(metrics, before)),
            "after": dict(zip(metrics, after)),
        }

    @staticmethod
    def _view_text_cursor(document: Any) -> tuple[Any, Any]:
        controller = document.getCurrentController()
        view_cursor = controller.getViewCursor()
        text = view_cursor.getText()
        start = getattr(view_cursor, "getStart", lambda: view_cursor)()
        return text, text.createTextCursorByRange(start)

    def _insert_page_break_at_cursor(self, text: Any, cursor: Any) -> None:
        uno = self._load_uno()
        paragraph_break = uno.getConstantByName(
            "com.sun.star.text.ControlCharacter.PARAGRAPH_BREAK"
        )
        text.insertControlCharacter(cursor, paragraph_break, False)
        self._set_cursor_property(
            cursor,
            "BreakType",
            uno.Enum("com.sun.star.style.BreakType", "PAGE_BEFORE"),
        )

    @staticmethod
    def _break_type_name(value: Any) -> str:
        raw = getattr(value, "value", value)
        return str(raw).rsplit(".", 1)[-1].upper()

    @classmethod
    def _unique_enabled_page_break_target(
        cls, document: Any
    ) -> tuple[Any, str, int | str, tuple[str, ...]]:
        matches: list[tuple[Any, str, int | str, tuple[str, ...]]] = []
        enumeration = document.Text.createEnumeration()
        paragraphs: list[tuple[Any, str]] = []
        while enumeration.hasMoreElements():
            element = enumeration.nextElement()
            getter = getattr(element, "getPropertyValue", None)
            if not callable(getter):
                continue
            try:
                break_type = cls._break_type_name(getter("BreakType"))
            except Exception:
                continue
            paragraphs.append((element, break_type))

        for paragraph_index, (element, break_type) in enumerate(paragraphs):
            has_content_before = paragraph_index > 0
            has_content_after = paragraph_index + 1 < len(paragraphs)
            effective_page_boundary = (
                (break_type == "PAGE_BEFORE" and has_content_before)
                or (break_type == "PAGE_AFTER" and has_content_after)
                or (
                    break_type == "PAGE_BOTH"
                    and (has_content_before or has_content_after)
                )
            )
            if effective_page_boundary:
                matches.append(
                    (element, "paragraph", paragraph_index, ("BreakType",))
                )

        tables = document.getTextTables()
        for table_name in tables.getElementNames():
            table = tables.getByName(table_name)
            getter = getattr(table, "getPropertyValue", None)
            if not callable(getter):
                continue
            active: list[str] = []
            try:
                if cls._break_type_name(getter("BreakType")) != "NONE":
                    active.append("BreakType")
            except Exception:
                pass
            try:
                if str(getter("PageDescName") or ""):
                    active.append("PageDescName")
            except Exception:
                pass
            if active:
                matches.append((table, "table", str(table_name), tuple(active)))
        if len(matches) != 1:
            raise ConnectorError(
                "page-break target requires exactly one active paragraph or "
                f"table; found {len(matches)}"
            )
        return matches[0]

    def _clear_unique_page_break(self, document: Any) -> dict[str, Any]:
        target, target_kind, target_identifier, active_properties = (
            self._unique_enabled_page_break_target(document)
        )
        setter = getattr(target, "setPropertyValue", None)
        if not callable(setter):
            raise ConnectorError(
                "resolved Writer page-break target has no property interface"
            )
        if "BreakType" in active_properties:
            setter(
                "BreakType",
                self._load_uno().Enum(
                    "com.sun.star.style.BreakType",
                    "NONE",
                ),
            )
        if "PageDescName" in active_properties:
            setter("PageDescName", "")
        self._process_events_to_idle()
        return {
            "target_kind": target_kind,
            "target_identifier": target_identifier,
            "cleared_properties": list(active_properties),
            "target_resolution": "unique_active_paragraph_or_table_break",
        }

    def _insert_default_title_page(self, document: Any) -> dict[str, Any]:
        text = document.Text
        cursor = text.createTextCursor()
        goto_start = getattr(cursor, "gotoStart", None)
        if not callable(goto_start):
            raise ConnectorError("Writer text cursor cannot move to document start")
        goto_start(False)
        control = self._load_uno().getConstantByName(
            "com.sun.star.text.ControlCharacter.PARAGRAPH_BREAK"
        )
        text.insertControlCharacter(cursor, control, False)
        text.insertControlCharacter(cursor, control, False)
        paragraphs: list[Any] = []
        enumeration = text.createEnumeration()
        while enumeration.hasMoreElements() and len(paragraphs) < 2:
            element = enumeration.nextElement()
            setter = getattr(element, "setPropertyValue", None)
            getter = getattr(element, "getPropertyValue", None)
            if not callable(setter) or not callable(getter):
                continue
            try:
                getter("BreakType")
            except Exception:
                continue
            paragraphs.append(element)
        if len(paragraphs) != 2:
            raise ConnectorError(
                "title-page insertion did not create two leading paragraphs"
            )
        paragraphs[0].setPropertyValue("PageDescName", "First Page")
        paragraphs[0].setPropertyValue(
            "BreakType",
            self._load_uno().Enum(
                "com.sun.star.style.BreakType",
                "NONE",
            ),
        )
        paragraphs[1].setPropertyValue("PageDescName", "")
        paragraphs[1].setPropertyValue(
            "BreakType",
            self._load_uno().Enum(
                "com.sun.star.style.BreakType",
                "PAGE_BEFORE",
            ),
        )
        self._process_events_to_idle()
        return {
            "inserted_title_pages": 1,
            "insert_position": "document_start",
            "title_page_style": "First Page",
            "following_boundary": "PAGE_BEFORE",
        }

    @staticmethod
    def _writer_paragraphs(document: Any) -> list[Any]:
        result: list[Any] = []
        enumeration = document.Text.createEnumeration()
        while enumeration.hasMoreElements():
            element = enumeration.nextElement()
            if hasattr(element, "String") and hasattr(element, "PageDescName"):
                result.append(element)
        return result

    @staticmethod
    def _writer_content_controls(document: Any) -> list[Any]:
        controls: list[Any] = []
        blocks = document.Text.createEnumeration()
        while blocks.hasMoreElements():
            block = blocks.nextElement()
            create_portions = getattr(block, "createEnumeration", None)
            if not callable(create_portions):
                continue
            portions = create_portions()
            while portions.hasMoreElements():
                portion = portions.nextElement()
                control = getattr(portion, "ContentControl", None)
                if control is not None and all(control is not item for item in controls):
                    controls.append(control)
        return controls

    @classmethod
    def _unique_writer_content_control(cls, document: Any) -> Any:
        controls = cls._writer_content_controls(document)
        if len(controls) != 1:
            raise ConnectorError(
                "content-control operation requires exactly one content control"
            )
        return controls[0]

    @staticmethod
    def _writer_text_frames(document: Any) -> list[Any]:
        frames = getattr(document, "TextFrames", None)
        if frames is None:
            return []
        names = list(frames.getElementNames())
        return [frames.getByName(name) for name in names]

    @classmethod
    def _unique_writer_text_frame(
        cls, document: Any, *, allow_missing: bool = False
    ) -> Any | None:
        frames = cls._writer_text_frames(document)
        if not frames and allow_missing:
            return None
        if len(frames) != 1:
            raise ConnectorError(
                "text-frame operation requires exactly one unambiguous text frame"
            )
        return frames[0]

    @staticmethod
    def _writer_sections(document: Any) -> list[Any]:
        sections = document.TextSections
        get_names = getattr(sections, "getElementNames", None)
        if callable(get_names):
            return [sections.getByName(name) for name in get_names()]
        count = LibreOfficeUNOConnector._collection_count(sections)
        get_by_index = getattr(sections, "getByIndex", None)
        if not callable(get_by_index):
            raise ConnectorError("Writer section collection is not enumerable")
        return [get_by_index(index) for index in range(count)]

    @classmethod
    def _unique_writer_section(cls, document: Any) -> Any:
        sections = cls._writer_sections(document)
        if len(sections) != 1:
            raise ConnectorError(
                "section operation requires exactly one unambiguous text section"
            )
        return sections[0]

    def _dispatch_properties(
        self, **values: Any
    ) -> tuple[Any, ...]:
        uno = self._load_uno()
        properties = []
        for name, value in values.items():
            prop = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
            prop.Name = name
            prop.Value = value
            properties.append(prop)
        return tuple(properties)

    def _reapply_title_page_settings(self, document: Any) -> dict[str, Any]:
        paragraphs = self._writer_paragraphs(document)
        if not paragraphs or str(paragraphs[0].PageDescName) != "First Page":
            raise ConnectorError(
                "title-page configuration requires a leading First Page style"
            )
        title_pages = 1
        for paragraph in paragraphs[1:]:
            if str(paragraph.PageDescName) != "Index":
                break
            title_pages += 1
        normal_index = title_pages
        if normal_index >= len(paragraphs):
            raise ConnectorError(
                "title-page configuration has no following normal page"
            )
        for paragraph in paragraphs[: normal_index + 1]:
            paragraph.PageDescName = paragraph.PageDescName
            if hasattr(paragraph, "PageNumberOffset"):
                paragraph.PageNumberOffset = paragraph.PageNumberOffset
        self._process_events_to_idle()
        return {
            "operation": "reapply_current_settings",
            "title_page_count": title_pages,
            "normal_paragraph_index": normal_index,
        }

    @staticmethod
    def _cursor_property(cursor: Any, name: str, default: Any = None) -> Any:
        getter = getattr(cursor, "getPropertyValue", None)
        if callable(getter):
            try:
                return getter(name)
            except Exception:
                pass
        return getattr(cursor, name, default)

    @staticmethod
    def _set_cursor_property(cursor: Any, name: str, value: Any) -> None:
        setter = getattr(cursor, "setPropertyValue", None)
        if callable(setter):
            setter(name, value)
            return
        if not hasattr(cursor, name):
            raise ConnectorError(f"Writer cursor has no {name} property")
        setattr(cursor, name, value)

    @staticmethod
    def _set_cursor_property_to_default(cursor: Any, name: str) -> None:
        setter = getattr(cursor, "setPropertyToDefault", None)
        if not callable(setter):
            raise ConnectorError(
                f"Writer cursor cannot restore the default state of {name}"
            )
        try:
            setter(name)
        except Exception as error:
            raise ConnectorError(
                f"Writer cursor cannot restore the default state of {name}"
            ) from error

    @classmethod
    def _set_cursor_properties(
        cls, cursor: Any, properties: Mapping[str, Any]
    ) -> None:
        multi_setter = getattr(cursor, "setPropertyValues", None)
        if callable(multi_setter):
            names = tuple(properties)
            multi_setter(names, tuple(properties[name] for name in names))
            return
        for name, value in properties.items():
            cls._set_cursor_property(cursor, name, value)

    @classmethod
    def _set_restart_page_number(
        cls, cursor: Any, restart_page_number: int
    ) -> str:
        page_style = str(
            cls._cursor_property(cursor, "PageStyleName", "")
            or cls._cursor_property(cursor, "PageDescName", "")
        )
        if not page_style:
            raise ConnectorError(
                "restart numbering target has no effective page style"
            )
        cls._set_cursor_properties(
            cursor,
            {
                "PageDescName": page_style,
                "PageNumberOffset": restart_page_number,
            },
        )
        return page_style

    def _jump_to_physical_page(self, cursor: Any, page: int) -> bool:
        jump = getattr(cursor, "jumpToPage", None)
        if not callable(jump):
            raise ConnectorError("Writer view cursor has no page navigation API")
        get_page = getattr(cursor, "getPage", None)
        if not callable(get_page):
            raise ConnectorError(
                "Writer view cursor cannot verify physical page navigation"
            )
        jump(page)
        moved = int(get_page()) == page
        if not moved:
            jump(page + 1)
            moved = int(get_page()) == page + 1
        if moved:
            start = getattr(cursor, "jumpToStartOfPage", None)
            if callable(start):
                start()
        return moved

    def _title_page_defaults(
        self, cursor: Any
    ) -> tuple[str, int, int | None]:
        normal_style = "Standard"
        title_page_number_offset = 0
        restart_page_number = None
        if not self._jump_to_physical_page(cursor, 1):
            return normal_style, title_page_number_offset, restart_page_number
        first_style = str(
            self._cursor_property(cursor, "PageStyleName", "")
            or self._cursor_property(cursor, "PageDescName", "")
        )
        if first_style != "First Page":
            return normal_style, title_page_number_offset, restart_page_number
        raw_offset = self._cursor_property(cursor, "PageNumberOffset", 0)
        if isinstance(raw_offset, int) and not isinstance(raw_offset, bool):
            title_page_number_offset = max(raw_offset, 0)
        next_page = getattr(cursor, "jumpToNextPage", None)
        if not callable(next_page):
            raise ConnectorError(
                "Writer view cursor has no next-content-page navigation API"
            )
        while bool(next_page()):
            page_style = str(
                self._cursor_property(cursor, "PageStyleName", "")
                or self._cursor_property(cursor, "PageDescName", "")
            )
            if page_style != "Index":
                normal_style = page_style or normal_style
                direct_page_style = str(
                    self._cursor_property(cursor, "PageDescName", "") or ""
                )
                if direct_page_style:
                    raw_restart = self._cursor_property(
                        cursor, "PageNumberOffset", 0
                    )
                    restart_page_number = (
                        raw_restart
                        if isinstance(raw_restart, int)
                        and not isinstance(raw_restart, bool)
                        and raw_restart > 0
                        else 1
                    )
                break
        return normal_style, title_page_number_offset, restart_page_number

    def _apply_title_page_run(
        self,
        cursor: Any,
        *,
        page_count: int,
        normal_style: str,
        title_page_number_offset: int | None = None,
        restart_page_number: int | None = None,
    ) -> None:
        next_page = getattr(cursor, "jumpToNextPage", None)
        if not callable(next_page):
            raise ConnectorError(
                "Writer view cursor has no next-content-page navigation API"
            )
        for offset in range(page_count):
            if offset and not bool(next_page()):
                raise ConnectorError(
                    "title-page operation could not reach an inserted page"
                )
            if offset:
                self._set_cursor_property(cursor, "PageDescName", "")
                self._set_cursor_property(cursor, "PageDescName", "Index")
                continue
            page_properties = {"PageDescName": "First Page"}
            if title_page_number_offset:
                page_properties["PageNumberOffset"] = title_page_number_offset
            self._set_cursor_properties(cursor, page_properties)
        if not bool(next_page()):
            raise ConnectorError(
                "title-page operation requires a following content page"
            )
        following_properties: dict[str, Any] = {}
        if normal_style:
            following_properties["PageDescName"] = normal_style
        if restart_page_number is not None:
            following_properties["PageNumberOffset"] = restart_page_number
        else:
            current_offset = self._cursor_property(
                cursor, "PageNumberOffset", 0
            )
            if (
                isinstance(current_offset, int)
                and not isinstance(current_offset, bool)
                and current_offset > 0
            ):
                following_properties["PageNumberOffset"] = current_offset
        if following_properties:
            self._set_cursor_properties(cursor, following_properties)

    def _configure_title_pages(
        self, document: Any, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        operation = arguments.get("operation")
        page_count = arguments.get("page_count", 1)
        starting_page = arguments.get("starting_page", 1)
        position = arguments.get("position")
        if position is not None:
            if position != "beginning" or "starting_page" in arguments:
                raise ConnectorError(
                    "title-page position must be beginning and cannot be "
                    "combined with starting_page"
                )
            starting_page = 1
        restart_page_number = arguments.get("restart_page_number")
        for name, value in (
            ("page_count", page_count),
            ("starting_page", starting_page),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ConnectorError(f"{name} must be a positive integer")
        if restart_page_number is not None and (
            isinstance(restart_page_number, bool)
            or not isinstance(restart_page_number, int)
            or restart_page_number < 1
        ):
            raise ConnectorError("restart_page_number must be a positive integer")

        controller = document.getCurrentController()
        cursor = controller.getViewCursor()
        if operation == "set_restart_page_number":
            unexpected = set(arguments) - {"operation", "restart_page_number"}
            if unexpected or restart_page_number is None:
                raise ConnectorError(
                    "set_restart_page_number requires only restart_page_number"
                )
            paragraphs = self._writer_paragraphs(document)
            if not paragraphs or str(paragraphs[0].PageDescName) != "First Page":
                raise ConnectorError(
                    "restart numbering requires a leading First Page style"
                )
            title_pages = 1
            for paragraph in paragraphs[1:]:
                if str(paragraph.PageDescName) != "Index":
                    break
                title_pages += 1
            if not self._jump_to_physical_page(cursor, 1 + title_pages):
                raise ConnectorError(
                    "restart numbering requires a page after the title-page run"
                )
            restart_page_style = self._set_restart_page_number(
                cursor, restart_page_number
            )
            self._process_events_to_idle()
            return {
                "operation": operation,
                "restart_page_number": restart_page_number,
                "restart_page_style": restart_page_style,
                "title_page_count": title_pages,
            }

        if operation not in {"insert_new_pages", "convert_existing_pages"}:
            raise ConnectorError(
                f"unsupported title-page configuration operation: {operation}"
            )
        unexpected = set(arguments) - {
            "operation",
            "page_count",
            "starting_page",
            "position",
            "restart_page_number",
        }
        if unexpected:
            raise ConnectorError(
                f"{operation} received unsupported arguments: {sorted(unexpected)}"
            )

        current_page_count = int(controller.PageCount)
        if (
            operation == "convert_existing_pages"
            and starting_page > current_page_count
        ):
            return {
                "operation": operation,
                "page_count": page_count,
                "requested_starting_page": starting_page,
                "starting_page": min(starting_page, current_page_count + 1),
                "inserted_page_breaks": 0,
                "applied": False,
                "reason": "starting_page_out_of_range",
            }

        (
            normal_style,
            title_page_number_offset,
            default_restart_page_number,
        ) = self._title_page_defaults(cursor)

        lock_controllers = getattr(document, "lockControllers", None)
        unlock_controllers = getattr(document, "unlockControllers", None)
        if not callable(lock_controllers) or not callable(unlock_controllers):
            raise ConnectorError(
                "Writer document has no XModel controller-locking API"
            )
        effective_starting_page = min(starting_page, current_page_count + 1)
        inserted_page_breaks = 0
        if operation == "insert_new_pages":
            reached_start = self._jump_to_physical_page(
                cursor, effective_starting_page
            )
            if not reached_start:
                goto_end = getattr(cursor, "gotoEnd", None)
                if not callable(goto_end):
                    raise ConnectorError(
                        "Writer view cursor cannot move to document end"
                    )
                goto_end(False)
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            inserted_page_breaks = page_count + (
                0 if reached_start else 1
            )
            for _ in range(inserted_page_breaks):
                dispatcher.executeDispatch(
                    controller.getFrame(),
                    ".uno:InsertPagebreak",
                    "",
                    0,
                    (),
                )
            self._process_events_to_idle()

        if not self._jump_to_physical_page(cursor, effective_starting_page):
            if operation == "convert_existing_pages":
                return {
                    "operation": operation,
                    "page_count": page_count,
                    "requested_starting_page": starting_page,
                    "starting_page": effective_starting_page,
                    "inserted_page_breaks": 0,
                    "applied": False,
                    "reason": "starting_page_unreachable",
                }
            raise ConnectorError(
                "title-page operation could not reach its starting page"
            )

        lock_controllers()
        try:
            self._apply_title_page_run(
                cursor,
                page_count=page_count,
                normal_style=normal_style,
                title_page_number_offset=title_page_number_offset,
                restart_page_number=(
                    restart_page_number
                    if restart_page_number is not None
                    else default_restart_page_number
                ),
            )
        finally:
            unlock_controllers()
        self._process_events_to_idle()
        return {
            "operation": operation,
            "page_count": page_count,
            "requested_starting_page": starting_page,
            "starting_page": effective_starting_page,
            "inserted_page_breaks": inserted_page_breaks,
            "normal_page_style": normal_style,
            "title_page_number_offset": title_page_number_offset,
            "restart_page_number": (
                restart_page_number
                if restart_page_number is not None
                else default_restart_page_number
            ),
        }

    def _classification_policy_path(self) -> Path:
        uno = self._load_uno()
        provider = self._service(
            "com.sun.star.configuration.ConfigurationProvider"
        )
        node = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
        node.Name = "nodepath"
        node.Value = "/org.openoffice.Office.Paths/Paths/Classification"
        access = provider.createInstanceWithArguments(
            "com.sun.star.configuration.ConfigurationAccess", (node,)
        )
        raw_path = str(access.getPropertyValue("WritePath"))
        substitution = self._service("com.sun.star.util.PathSubstitution")
        resolved = str(substitution.substituteVariables(raw_path, True))
        if resolved.startswith("file:"):
            resolved = uno.fileUrlToSystemPath(resolved)
        path = Path(resolved)
        if not path.is_file():
            raise ConnectorError(
                f"LibreOffice classification policy does not exist: {path}"
            )
        return path

    def _classification_record(self, classification: str) -> dict[str, str]:
        if not classification:
            raise ConnectorError("classification must be non-empty")
        try:
            root = ET.parse(self._classification_policy_path()).getroot()
        except (OSError, ET.ParseError) as error:
            raise ConnectorError(
                f"LibreOffice classification policy is unreadable: {error}"
            ) from error
        local_name = "BusinessAuthorizationCategory"
        for element in root.iter():
            if element.tag.rsplit("}", 1)[-1] != local_name:
                continue
            if element.attrib.get("Name") != classification:
                continue
            abbreviation = next(
                (
                    value
                    for key, value in element.attrib.items()
                    if key.rsplit("}", 1)[-1] == "loextAbbreviatedName"
                ),
                classification,
            )
            identifier = element.attrib.get("Identifier", "")
            if not abbreviation or not identifier:
                raise ConnectorError(
                    "classification policy entry lacks abbreviation or identifier"
                )
            return {
                "name": classification,
                "abbreviation": abbreviation,
                "identifier": identifier,
            }
        raise ConnectorError(
            f"classification is absent from the active policy: {classification}"
        )

    def _rdf_value(self, service: str, value: str) -> Any:
        result = self._service(service)
        result.initialize((value,))
        return result

    def _classification_graph(self, document: Any) -> Any:
        graph_type = self._rdf_value(
            "com.sun.star.rdf.URI", CLASSIFICATION_META_TYPE
        )
        graph_names = document.getMetadataGraphsWithType(graph_type)
        graph_name = (
            graph_names[0]
            if graph_names
            else document.addMetadataFile(
                CLASSIFICATION_META_FILE, (graph_type,)
            )
        )
        return document.getRDFRepository().getGraph(graph_name)

    def _add_rdf_statement(
        self, graph: Any, subject: Any, predicate: str, value: str
    ) -> None:
        graph.addStatement(
            subject,
            self._rdf_value("com.sun.star.rdf.URI", predicate),
            self._rdf_value("com.sun.star.rdf.Literal", value),
        )

    def _apply_paragraph_classification(
        self,
        document: Any,
        classification: str,
        intellectual_property_part: str | None = None,
    ) -> dict[str, Any]:
        record = self._classification_record(classification)
        paragraph = self._paragraph(document, 0)
        field = document.createInstance(
            "com.sun.star.text.textfield.MetadataField"
        )
        field.attach(paragraph.getAnchor().getStart())
        if intellectual_property_part is not None and (
            not isinstance(intellectual_property_part, str)
            or not intellectual_property_part
        ):
            raise ConnectorError(
                "intellectual_property_part must be a non-empty string"
            )
        display_text = (
            f"{record['abbreviation']})"
            if intellectual_property_part is not None
            else f"({record['abbreviation']})"
        )
        field.setString(display_text)

        graph = self._classification_graph(document)
        category_key = (
            CLASSIFICATION_PREFIX
            + "BusinessAuthorizationCategory:Identifier"
        )
        self._add_rdf_statement(
            graph, field, category_key, record["identifier"]
        )
        self._add_rdf_statement(
            graph, field, PARAGRAPH_CLASSIFICATION_NAME, category_key
        )
        self._add_rdf_statement(
            graph,
            field,
            PARAGRAPH_CLASSIFICATION_VALUE,
            record["identifier"],
        )
        self._add_rdf_statement(
            graph, paragraph, category_key, record["identifier"]
        )
        self._add_rdf_statement(
            graph,
            paragraph,
            PARAGRAPH_CLASSIFICATION_ABBREVIATION,
            record["abbreviation"],
        )
        self._add_rdf_statement(
            graph, paragraph, PARAGRAPH_CLASSIFICATION_FIELDS, category_key
        )
        if intellectual_property_part is not None:
            ip_key = CLASSIFICATION_PREFIX + "Custom:IntellectualPropertyPart:n1"
            ip_field = document.createInstance(
                "com.sun.star.text.textfield.MetadataField"
            )
            ip_field.attach(paragraph.getAnchor().getStart())
            ip_field.setString(f"({intellectual_property_part}")
            self._add_rdf_statement(
                graph, ip_field, PARAGRAPH_CLASSIFICATION_NAME, ip_key
            )
            self._add_rdf_statement(
                graph,
                ip_field,
                PARAGRAPH_CLASSIFICATION_VALUE,
                intellectual_property_part,
            )
            self._add_rdf_statement(
                graph, paragraph, ip_key, intellectual_property_part
            )
            self._add_rdf_statement(
                graph,
                paragraph,
                PARAGRAPH_CLASSIFICATION_FIELDS,
                f"{ip_key}/{category_key}",
            )
            display_text = f"({intellectual_property_part}{record['abbreviation']})"
        return {**record, "display_text": display_text}

    @staticmethod
    def _standard_page_header_enabled(document: Any) -> bool:
        page_styles = document.StyleFamilies.getByName("PageStyles")
        standard = page_styles.getByName("Standard")
        return bool(standard.HeaderIsOn)

    def _graphic_from_svg(self, svg: bytes) -> Any:
        uno = self._load_uno()
        path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                suffix=".svg", prefix="gui-cli-barcode-", delete=False
            ) as stream:
                stream.write(svg)
                path = stream.name
            media = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
            media.Name = "URL"
            media.Value = uno.systemPathToFileUrl(path)
            provider = self._service("com.sun.star.graphic.GraphicProvider")
            graphic = provider.queryGraphic((media,))
            if graphic is None:
                raise ConnectorError(
                    "LibreOffice GraphicProvider rejected the generated SVG"
                )
            return graphic
        finally:
            if path is not None:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass

    def _insert_page_number_field(
        self, document: Any, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        position = arguments.get("position")
        if position not in {"Top of page (Header)", "Bottom of page (Footer)"}:
            raise ConnectorError(
                "position must be Top of page (Header) or Bottom of page (Footer)"
            )
        alignment = arguments.get("alignment")
        alignment_name = str(alignment).lower()
        if alignment_name not in ALIGNMENTS:
            raise ConnectorError(f"unsupported page-number alignment: {alignment}")
        number_format = arguments.get("number_format")
        if number_format not in PAGE_NUMBER_FORMATS:
            raise ConnectorError(
                f"unsupported page-number format: {number_format}"
            )
        booleans = (
            "mirror_on_even_pages",
            "include_page_total",
            "include_page_range_total",
            "fit_into_existing_margins",
        )
        for name in booleans:
            if not isinstance(arguments.get(name), bool):
                raise ConnectorError(f"{name} must be boolean")
        if arguments["include_page_range_total"]:
            raise ConnectorError(
                "page-range total is not implemented by the public UNO connector"
            )
        if arguments["fit_into_existing_margins"]:
            raise ConnectorError(
                "fit-into-existing-margins is not implemented by the public UNO connector"
            )

        style_name = str(arguments.get("page_style", "Standard"))
        style = self._page_style(document, style_name)
        area = "header" if position.startswith("Top") else "footer"
        shared_property = "HeaderIsShared" if area == "header" else "FooterIsShared"
        on_property = "HeaderIsOn" if area == "header" else "FooterIsOn"
        setattr(style, on_property, True)
        uno = self._load_uno()
        numbering_constant = uno.getConstantByName(
            "com.sun.star.style.NumberingType." + PAGE_NUMBER_FORMATS[number_format]
        )
        page_descriptor_constant = uno.getConstantByName(
            "com.sun.star.style.NumberingType.PAGE_DESCRIPTOR"
        )
        current_page_constant = uno.Enum(
            "com.sun.star.text.PageNumberType", "CURRENT"
        )
        try:
            style.NumberingType = numbering_constant
        except Exception as error:
            raise ConnectorError(
                "Writer rejected page-style page-number format"
            ) from error

        self._process_events_to_idle()
        page_count = int(document.getCurrentController().PageCount)
        first_is_shared = bool(getattr(style, "FirstIsShared", True))
        mirrored = (
            bool(arguments["mirror_on_even_pages"])
            and alignment_name != "center"
            and page_count >= (3 if not first_is_shared else 2)
        )
        if mirrored:
            setattr(style, shared_property, False)

        variants = ["default"]
        if mirrored:
            variants.append("left")
        inserted = []
        for variant in variants:
            projection = f"{area}.{variant}.text"
            property_name = PAGE_STYLE_TEXT_PROPERTIES[projection]
            text_object = getattr(style, property_name, None)
            if text_object is None:
                raise ConnectorError(
                    f"page-style text object is unavailable: {property_name}"
                )
            get_start = getattr(text_object, "getStart", None)
            create_by_range = getattr(text_object, "createTextCursorByRange", None)
            if callable(get_start) and callable(create_by_range):
                cursor = create_by_range(get_start())
            else:
                cursor = text_object.createTextCursor()
            cursor.gotoStart(False)
            try:
                current_alignment = alignment_name
                if variant == "left" and alignment_name == "right":
                    current_alignment = "left"
                elif variant == "left" and alignment_name == "left":
                    current_alignment = "right"
                cursor.ParaAdjust = ALIGNMENTS[current_alignment]
            except Exception:
                try:
                    cursor.setPropertyValue(
                        "ParaAdjust", ALIGNMENTS[current_alignment]
                    )
                except Exception as error:
                    raise ConnectorError(
                        "Writer rejected page-number paragraph alignment"
                    ) from error
            field = document.createInstance("com.sun.star.text.TextField.PageNumber")
            if field is None:
                raise ConnectorError("Writer did not create a PageNumber field")
            field.SubType = current_page_constant
            field.NumberingType = page_descriptor_constant
            text_object.insertTextContent(cursor, field, False)
            update_field = getattr(field, "update", None)
            if callable(update_field):
                update_field()
            if arguments["include_page_total"]:
                text_object.insertString(cursor, " / ", False)
                total = document.createInstance("com.sun.star.text.TextField.PageCount")
                if total is None:
                    raise ConnectorError("Writer did not create a PageCount field")
                total.NumberingType = page_descriptor_constant
                text_object.insertTextContent(cursor, total, False)
            inserted.append(property_name)
        self._refresh_writer_dynamic_fields(document)
        self._process_events_to_idle()
        undo_history_cleared = self._clear_undo_history(document)
        return {
            "capability": "writer.page_number.insert",
            "page_style": style_name,
            "area": area,
            "alignment": alignment,
            "number_format": number_format,
            "mirrored_variants": inserted,
            "include_page_total": arguments["include_page_total"],
            "mirrored": mirrored,
            "undo_history_cleared": undo_history_cleared,
        }

    def _insert_body_page_number_fields(
        self, document: Any, operation: str
    ) -> dict[str, Any]:
        if operation != "insert_page_number_fields_across_page_break":
            raise ConnectorError(
                f"unsupported page-number field operation: {operation}"
            )
        uno = self._load_uno()
        page_descriptor = uno.getConstantByName(
            "com.sun.star.style.NumberingType.PAGE_DESCRIPTOR"
        )
        current_page = uno.Enum("com.sun.star.text.PageNumberType", "CURRENT")
        text, cursor = self._view_text_cursor(document)

        def insert_field() -> None:
            field = document.createInstance(
                "com.sun.star.text.TextField.PageNumber"
            )
            if field is None:
                raise ConnectorError("Writer did not create a PageNumber field")
            field.SubType = current_page
            field.NumberingType = page_descriptor
            text.insertTextContent(cursor, field, False)
            get_anchor = getattr(field, "getAnchor", None)
            if not callable(get_anchor):
                raise ConnectorError("Writer PageNumber field has no text anchor")
            anchor = get_anchor()
            get_end = getattr(anchor, "getEnd", None)
            if not callable(get_end):
                raise ConnectorError("Writer PageNumber field anchor has no end")
            cursor.gotoRange(get_end(), False)

        insert_field()
        self._insert_page_break_at_cursor(text, cursor)
        insert_field()
        self._process_events_to_idle()
        refreshed = self._refresh_writer_dynamic_fields(document)
        self._process_events_to_idle()
        return {
            "capability": "writer.field.insert_page_number",
            "operation": operation,
            "inserted_page_number_fields": 2,
            "inserted_page_breaks": 1,
            "fields_refreshed": refreshed,
        }

    def _set_page_numbering_format(
        self, document: Any, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        format_name = arguments.get("format")
        constant_name = PAGE_NUMBER_FORMATS.get(format_name)
        if constant_name is None:
            raise ConnectorError(
                f"unsupported page-number format: {format_name}"
            )
        style_name = str(arguments.get("page_style", "Standard"))
        style = self._page_style(document, style_name)
        numbering_type = self._load_uno().getConstantByName(
            "com.sun.star.style.NumberingType." + constant_name
        )
        try:
            style.NumberingType = numbering_type
        except Exception as error:
            raise ConnectorError(
                "Writer rejected page-style page-number format"
            ) from error
        self._process_events_to_idle()
        refreshed = self._refresh_writer_dynamic_fields(document)
        self._process_events_to_idle()
        return {
            "capability": "writer.page_style.set_numbering_format",
            "page_style": style_name,
            "format": format_name,
            "numbering_type": numbering_type,
            "fields_refreshed": refreshed,
        }

    def _insert_barcode(
        self, document: Any, arguments: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            generated = generate_barcode_svg(
                payload=arguments.get("payload"),
                barcode_type=arguments.get("type"),
                error_correction=arguments.get("error_correction", 1),
                border=arguments.get("border", 1),
            )
        except BarcodeGenerationError as error:
            raise ConnectorError(
                f"barcode generation {error.kind}: {error}"
            ) from error
        uno = self._load_uno()
        graphic = self._graphic_from_svg(generated.svg)
        shape = document.createInstance(
            "com.sun.star.drawing.GraphicObjectShape"
        )
        if shape is None:
            raise ConnectorError(
                "LibreOffice did not create a GraphicObjectShape"
            )
        shape.Graphic = graphic
        properties = uno.createUnoStruct("com.sun.star.drawing.BarCode")
        properties.Payload = generated.payload
        properties.ErrorCorrection = generated.error_correction
        properties.Border = generated.border
        properties.Type = generated.barcode_type
        shape.BarCodeProperties = properties
        size = uno.createUnoStruct("com.sun.star.awt.Size")
        size.Width = 4000
        size.Height = 4000
        shape.setSize(size)
        shape.AnchorType = uno.Enum(
            "com.sun.star.text.TextContentAnchorType", "AT_PARAGRAPH"
        )
        controller = document.getCurrentController()
        cursor = controller.getViewCursor()
        cursor.getText().insertTextContent(cursor, shape, True)
        if getattr(shape, "Graphic", None) is None:
            raise ConnectorError(
                "LibreOffice shape has no Graphic after SVG insertion"
            )
        draw_page = document.DrawPage
        count = (
            int(draw_page.getCount())
            if callable(getattr(draw_page, "getCount", None))
            else len(draw_page)
        )
        return {
            "payload": generated.payload,
            "error_correction": generated.error_correction,
            "border": generated.border,
            "type": generated.barcode_type,
            "svg_bytes": len(generated.svg),
            "svg_sha256": hashlib.sha256(generated.svg).hexdigest(),
            "graphic_loaded": True,
            "draw_object_count": count,
        }

    @staticmethod
    def _bullet_character(value: Any) -> str:
        character = str(value)
        if len(character) != 1:
            raise ConnectorError(
                "bullet_character must contain exactly one Unicode character"
            )
        if 0xD800 <= ord(character) <= 0xDFFF:
            raise ConnectorError(
                "bullet_character must not be an isolated Unicode surrogate"
            )
        return character

    @staticmethod
    def _numbering_level(
        rules: Any, level_index: int
    ) -> list[Any]:
        if level_index < 0:
            raise ConnectorError("level_index must be non-negative")
        try:
            return list(rules.getByIndex(level_index))
        except (IndexError, TypeError) as error:
            raise ConnectorError(
                f"numbering level {level_index} does not exist"
            ) from error

    def _set_bullet_character(
        self,
        document: Any,
        *,
        paragraph_index: int,
        level_index: int,
        bullet_character: str,
        font_name: str | None = None,
    ) -> None:
        paragraph = self._paragraph(document, paragraph_index)
        rules = paragraph.getPropertyValue("NumberingRules")
        if rules is None:
            controller = document.getCurrentController()
            view_cursor = controller.getViewCursor()
            view_cursor.gotoRange(paragraph.getAnchor(), False)
            dispatcher = self._service(
                "com.sun.star.frame.DispatchHelper"
            )
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:DefaultBullet",
                "",
                0,
                (),
            )
            rules = paragraph.getPropertyValue("NumberingRules")
        if rules is None:
            raise ConnectorError(
                "LibreOffice default-bullet command created no numbering rules"
            )
        level = self._numbering_level(rules, level_index)
        numbering_type = next(
            (
                item
                for item in level
                if item.Name == "NumberingType"
            ),
            None,
        )
        if numbering_type is None:
            raise ConnectorError(
                "numbering level omitted NumberingType"
            )
        if int(numbering_type.Value) != NUMBERING_TYPE_CHAR_SPECIAL:
            raise ConnectorError(
                "paragraph numbering level is not a character bullet"
            )
        bullet = next(
            (item for item in level if item.Name == "BulletChar"),
            None,
        )
        if bullet is None:
            names = [str(getattr(item, "Name", "")) for item in level]
            raise ConnectorError(
                "character-special numbering level omitted BulletChar; "
                f"available properties: {names}"
            )
        bullet.Value = bullet_character
        if font_name is not None:
            if not isinstance(font_name, str) or not font_name:
                raise ConnectorError("bullet font_name must be a non-empty string")
            font = next(
                (item for item in level if item.Name == "BulletFontName"),
                None,
            )
            if font is not None:
                font.Value = font_name
        try:
            uno = self._load_uno()
            typed_level = uno.Any(
                "[]com.sun.star.beans.PropertyValue", tuple(level)
            )
            uno.invoke(
                rules,
                "replaceByIndex",
                (level_index, typed_level),
            )
        except Exception as error:
            raise ConnectorError(
                "LibreOffice rejected the requested bullet character: "
                f"{type(error).__name__}: {error}"
            ) from error
        try:
            paragraph.setPropertyValue("NumberingRules", rules)
        except Exception as error:
            raise ConnectorError(
                "LibreOffice rejected the updated paragraph numbering rules: "
                f"{type(error).__name__}: {error}"
            ) from error

    def _set_numbering_level_properties(
        self,
        paragraph: Any,
        level_index: int,
        values: Mapping[str, Any],
    ) -> None:
        rules = paragraph.getPropertyValue("NumberingRules")
        if rules is None:
            raise ConnectorError("paragraph exposes no numbering rules")
        level = self._numbering_level(rules, level_index)
        by_name = {str(item.Name): item for item in level}
        missing = sorted(set(values) - set(by_name))
        if missing:
            raise ConnectorError(
                "numbering level omitted properties: " + ", ".join(missing)
            )
        for name, value in values.items():
            by_name[name].Value = value
        try:
            uno = self._load_uno()
            typed_level = uno.Any(
                "[]com.sun.star.beans.PropertyValue", tuple(level)
            )
            uno.invoke(rules, "replaceByIndex", (level_index, typed_level))
            paragraph.setPropertyValue("NumberingRules", rules)
        except Exception as error:
            raise ConnectorError(
                "LibreOffice rejected numbering-level properties: "
                f"{type(error).__name__}: {error}"
            ) from error

    def _ensure_numbering_rules(
        self, document: Any, paragraph: Any
    ) -> tuple[Any, int]:
        rules = paragraph.getPropertyValue("NumberingRules")
        if rules is None:
            controller = document.getCurrentController()
            view_cursor = controller.getViewCursor()
            view_cursor.gotoRange(paragraph.getAnchor(), False)
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(), ".uno:DefaultNumbering", "", 0, ()
            )
            self._process_events_to_idle()
            paragraph = self._paragraph(document, 0)
            rules = paragraph.getPropertyValue("NumberingRules")
        if rules is None:
            raise ConnectorError("Writer created no default numbering rules")
        raw_level = paragraph.getPropertyValue("NumberingLevel")
        level_index = int(raw_level)
        if not 0 <= level_index < 10:
            level_index = 0
            paragraph.setPropertyValue("NumberingLevel", level_index)
        return rules, level_index

    @staticmethod
    def _numbering_level_values(rules: Any, level_index: int) -> dict[str, Any]:
        return {
            str(item.Name): item.Value
            for item in LibreOfficeUNOConnector._numbering_level(
                rules, level_index
            )
        }

    @staticmethod
    def _numbering_list_format(
        values: Mapping[str, Any], level_index: int, prefix: str, suffix: str
    ) -> str:
        include = max(1, int(values.get("ParentNumbering", 1)))
        placeholders = [
            f"%{number + 1}%"
            for number in range(level_index - include + 1, level_index + 1)
            if number >= 0
        ]
        return prefix + ".".join(placeholders) + suffix

    def _set_numbering_rules_property(
        self, paragraph: Any, rules: Any, name: str, value: Any
    ) -> None:
        setter = getattr(rules, "setPropertyValue", None)
        if not callable(setter):
            raise ConnectorError(f"numbering rules expose no {name} setter")
        setter(name, value)
        paragraph.setPropertyValue("NumberingRules", rules)

    def execute(
        self, capability: str, arguments: Mapping[str, Any]
    ) -> ConnectorRecord:
        document = self._require_document()
        if capability == GENERIC_CAPABILITY:
            plan = arguments.get("plan")
            bindings = arguments.get("bindings")
            if not isinstance(plan, Mapping) or not isinstance(bindings, Mapping):
                raise ConnectorError(
                    "generic UNO property execution requires plan and bindings objects"
                )
            result = execute_uno_property_plan(document, plan, bindings)
            return ConnectorRecord(
                "execute", True, {"capability": capability, **result}
            )
        if capability == "libreoffice.uno.property.reflect":
            target = arguments.get("target")
            properties = arguments.get("properties")
            if not isinstance(target, Mapping) or not isinstance(properties, list):
                raise ConnectorError(
                    "UNO property reflection requires target and properties"
                )
            if not all(isinstance(item, str) and item for item in properties):
                raise ConnectorError("reflection properties must be non-empty strings")
            reflection = reflect_uno_properties(document, target, properties)
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "reflection": reflection},
            )
        if capability == "writer.paragraph.set_alignment":
            index = int(arguments.get("paragraph_index", 0))
            alignment = str(arguments.get("alignment", ""))
            if alignment not in ALIGNMENTS:
                raise ConnectorError(
                    "alignment must be one of " + ", ".join(ALIGNMENTS)
                )
            paragraph = self._paragraph(document, index)
            paragraph.ParaAdjust = ALIGNMENTS[alignment]
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "paragraph_index": index,
                    "requested_alignment": alignment,
                },
            )
        if capability == "writer.paragraph_style.apply":
            style_name = arguments.get("style_name")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("style_name must be a non-empty string")
            uno = self._load_uno()
            style = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
            style.Name = "Style"
            style.Value = style_name
            family = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
            family.Name = "FamilyName"
            family.Value = "ParagraphStyles"
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(),
                ".uno:StyleApply",
                "",
                0,
                (style, family),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "style_name": style_name},
            )
        if capability == "writer.paragraph.adjust_format":
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    **self._adjust_paragraph_metrics(
                        document,
                        metrics=arguments.get("metrics"),
                        direction=arguments.get("direction"),
                        steps_per_metric=arguments.get("steps_per_metric"),
                    ),
                },
            )
        if capability == "writer.paragraph.set_outline_level":
            scope = arguments.get("scope")
            targets = arguments.get("paragraphs")
            raw_level = arguments.get("level")
            match = re.fullmatch(r"Level ([1-9]|10)", str(raw_level))
            if (
                scope != "selected_paragraphs"
                or not isinstance(targets, list)
                or not targets
                or not all(isinstance(value, str) and value for value in targets)
                or len(targets) != len(set(targets))
                or match is None
            ):
                raise ConnectorError("outline-level intent arguments are invalid")
            level = int(match.group(1))
            paragraphs = self._writer_paragraphs(document)
            selected = []
            for text in targets:
                matches = [paragraph for paragraph in paragraphs if str(paragraph.String) == text]
                if len(matches) != 1:
                    raise ConnectorError(
                        f"outline target paragraph is not unique: {text}"
                    )
                selected.append(matches[0])
            for paragraph in selected:
                setter = getattr(paragraph, "setPropertyValue", None)
                if not callable(setter):
                    raise ConnectorError("paragraph has no OutlineLevel property setter")
                setter("OutlineLevel", level)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "paragraphs": list(targets),
                    "outline_level": level,
                },
            )
        if capability in {
            "writer.paragraph.automatic_indent.toggle",
            "writer.paragraph.contextual_spacing.toggle",
            "writer.paragraph.register_alignment.toggle",
            "writer.paragraph.line_spacing.select",
        }:
            paragraph = self._paragraph(document, 0)
            setter = getattr(paragraph, "setPropertyValue", None)
            getter = getattr(paragraph, "getPropertyValue", None)
            if not callable(setter) or not callable(getter):
                raise ConnectorError("paragraph has no property interface")
            if capability == "writer.paragraph.line_spacing.select":
                if arguments.get("line_spacing") != "Double":
                    raise ConnectorError("only source-bound Double spacing is supported")
                spacing = self._load_uno().createUnoStruct(
                    "com.sun.star.style.LineSpacing"
                )
                spacing.Mode = 0
                spacing.Height = 200
                setter("ParaLineSpacing", spacing)
                details = {"line_spacing": "Double"}
            else:
                option = arguments.get("option")
                property_name = {
                    "automatic_first_line_indent": "ParaIsAutoFirstLineIndent",
                    "contextual_spacing": "ParaContextMargin",
                    "register_alignment": "ParaRegisterModeActive",
                }.get(option)
                if property_name is None:
                    raise ConnectorError("paragraph toggle option is invalid")
                value = not bool(getter(property_name))
                setter(property_name, value)
                details = {"option": option, "value": value}
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, **details},
            )
        if capability in {
            "writer.paragraph.asian_typography.toggle_forbidden_list",
            "writer.paragraph.asian_typography.toggle_hanging_punctuation",
            "writer.paragraph.asian_typography.toggle_spacing_application",
        }:
            property_name = {
                "writer.paragraph.asian_typography.toggle_forbidden_list": (
                    "ParaIsForbiddenRules"
                ),
                "writer.paragraph.asian_typography.toggle_hanging_punctuation": (
                    "ParaIsHangingPunctuation"
                ),
                "writer.paragraph.asian_typography.toggle_spacing_application": (
                    "ParaIsCharacterDistance"
                ),
            }[capability]
            paragraph = self._paragraph(document, 0)
            getter = getattr(paragraph, "getPropertyValue", None)
            setter = getattr(paragraph, "setPropertyValue", None)
            if not callable(getter) or not callable(setter):
                raise ConnectorError("paragraph has no Asian typography properties")
            value = not bool(getter(property_name))
            setter(property_name, value)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "property": property_name,
                    "selected": value,
                },
            )
        if capability in {
            "writer.paragraph.text_direction.set",
            "writer.paragraph.vertical_alignment.set",
            "writer.paragraph.alignment.set",
            "writer.paragraph.last_line_alignment.set",
            "writer.paragraph.single_word_expansion.toggle",
            "writer.paragraph.snap_to_text.toggle",
        }:
            paragraph = self._paragraph(document, 0)
            getter = getattr(paragraph, "getPropertyValue", None)
            setter = getattr(paragraph, "setPropertyValue", None)
            if not callable(getter) or not callable(setter):
                raise ConnectorError("paragraph has no alignment property interface")
            if capability == "writer.paragraph.text_direction.set":
                if arguments.get("direction") != "Left-to-right (LTR)":
                    raise ConnectorError("paragraph direction must be source-bound LTR")
                property_name, value = "WritingMode", 0
            elif capability == "writer.paragraph.vertical_alignment.set":
                if arguments.get("alignment") != "Top":
                    raise ConnectorError("paragraph vertical alignment must be Top")
                property_name, value = "ParaVertAlignment", 2
            elif capability == "writer.paragraph.alignment.set":
                if arguments.get("alignment") != "Justified":
                    raise ConnectorError("paragraph alignment must be Justified")
                property_name, value = "ParaAdjust", 2
            elif capability == "writer.paragraph.last_line_alignment.set":
                if arguments.get("alignment") != "Justified":
                    raise ConnectorError("paragraph last-line alignment must be Justified")
                property_name, value = "ParaLastLineAdjust", 2
            elif capability == "writer.paragraph.single_word_expansion.toggle":
                property_name = "ParaExpandSingleWord"
                value = not bool(getter(property_name))
            else:
                property_name = "SnapToGrid"
                value = not bool(getter(property_name))
            setter(property_name, value)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "property": property_name,
                    "value": value,
                },
            )
        if capability in {
            "writer.navigation.page.go_to",
            "writer.navigation.go_to_page",
        }:
            raw_page = arguments.get("page")
            if isinstance(raw_page, bool) or not re.fullmatch(
                r"[1-9][0-9]*", str(raw_page)
            ):
                raise ConnectorError("navigation page must be a positive integer")
            page = int(raw_page)
            view_cursor = document.getCurrentController().getViewCursor()
            jump = getattr(view_cursor, "jumpToPage", None)
            if not callable(jump):
                raise ConnectorError("Writer view cursor exposes no page navigation")
            if not bool(jump(page)):
                raise ConnectorError(f"Writer page does not exist: {page}")
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "requested_page": page,
                    "current_page": int(view_cursor.Page),
                },
            )
        if capability == "writer.paragraph.insert_break":
            view_cursor = document.getCurrentController().getViewCursor()
            text = view_cursor.getText()
            paragraph_break = self._load_uno().getConstantByName(
                "com.sun.star.text.ControlCharacter.PARAGRAPH_BREAK"
            )
            inserted = 0
            if "while_current_page" in arguments:
                raw_page = arguments.get("while_current_page")
                if (
                    arguments.get("break_type") != "paragraph"
                    or isinstance(raw_page, bool)
                    or not re.fullmatch(r"[1-9][0-9]*", str(raw_page))
                ):
                    raise ConnectorError(
                        "paragraph page-change arguments are invalid"
                    )
                starting_page = int(raw_page)
                if int(view_cursor.Page) != starting_page:
                    raise ConnectorError(
                        "paragraph page-change precondition does not match current page"
                    )
                while int(view_cursor.Page) == starting_page:
                    text.insertControlCharacter(
                        view_cursor, paragraph_break, False
                    )
                    inserted += 1
                    self._process_events_to_idle()
            else:
                count = arguments.get("count")
                if (
                    isinstance(count, bool)
                    or not isinstance(count, int)
                    or count < 1
                ):
                    raise ConnectorError("count must be a positive integer")
                for _ in range(count):
                    text.insertControlCharacter(
                        view_cursor, paragraph_break, False
                    )
                inserted = count
                self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "current_page": int(view_cursor.Page),
                    "paragraph_breaks_inserted": inserted,
                },
            )
        if capability == "writer.paragraph.tab_stop.configure":
            paragraph = self._paragraph(document, 0)
            getter = getattr(paragraph, "getPropertyValue", None)
            setter = getattr(paragraph, "setPropertyValue", None)
            if not callable(getter) or not callable(setter):
                raise ConnectorError("paragraph has no tab-stop property interface")
            stops = list(getter("ParaTabStops"))
            if "position" in arguments:
                position = arguments.get("position")
                if (
                    arguments.get("position_unit") != "centimeter"
                    or isinstance(position, bool)
                    or not isinstance(position, (int, float))
                    or position < 0
                ):
                    raise ConnectorError("tab-stop position is invalid")
                stop = self._load_uno().createUnoStruct(
                    "com.sun.star.style.TabStop"
                )
                stop.Position = int(round(float(position) * 1000))
                uno = self._load_uno()
                stop.Alignment = uno.Enum("com.sun.star.style.TabAlign", "LEFT")
                stop.DecimalChar = uno.Char(".")
                stop.FillChar = uno.Char(" ")
            else:
                if len(stops) != 1:
                    raise ConnectorError(
                        "tab-stop update requires one unambiguous custom stop"
                    )
                stop = stops[0]
            if "alignment" in arguments:
                alignment = {
                    "left": "LEFT",
                    "center": "CENTER",
                    "right": "RIGHT",
                    "decimal": "DECIMAL",
                }.get(arguments.get("alignment"))
                if alignment is None:
                    raise ConnectorError("tab-stop alignment is invalid")
                stop.Alignment = self._load_uno().Enum(
                    "com.sun.star.style.TabAlign", alignment
                )
            if "decimal_character" in arguments:
                decimal = arguments["decimal_character"]
                if not isinstance(decimal, str) or len(decimal) != 1:
                    raise ConnectorError("tab-stop decimal character is invalid")
                stop.DecimalChar = self._load_uno().Char(decimal)
            if "leader_style" in arguments:
                leader = {
                    "dots": ".",
                    "dash": "-",
                    "underscore": "_",
                    "custom_character": arguments.get("leader_character"),
                }.get(arguments["leader_style"])
                if not isinstance(leader, str) or len(leader) != 1:
                    raise ConnectorError("tab-stop leader is invalid")
                stop.FillChar = self._load_uno().Char(leader)
            uno = self._load_uno()
            uno.invoke(
                paragraph,
                "setPropertyValue",
                (
                    "ParaTabStops",
                    uno.Any("[]com.sun.star.style.TabStop", (stop,)),
                ),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "position": int(stop.Position),
                    "alignment": str(getattr(stop.Alignment, "value", stop.Alignment)),
                    "decimal_character": str(getattr(stop.DecimalChar, "value", stop.DecimalChar)),
                    "fill_character": str(getattr(stop.FillChar, "value", stop.FillChar)),
                },
            )
        if capability == "writer.paragraph_style.set_parent":
            style_name = arguments.get("style_name")
            parent_style = arguments.get("parent_style")
            if not all(
                isinstance(value, str) and value
                for value in (style_name, parent_style)
            ):
                raise ConnectorError("paragraph style and parent names must be non-empty")
            styles = document.StyleFamilies.getByName("ParagraphStyles")
            if not styles.hasByName(style_name) or not styles.hasByName(parent_style):
                raise ConnectorError("paragraph style or parent style does not exist")
            style = styles.getByName(style_name)
            setter = getattr(style, "setParentStyle", None)
            if not callable(setter):
                raise ConnectorError("paragraph style has no XStyle parent setter")
            setter(parent_style)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "style_name": style_name,
                    "parent_style": parent_style,
                },
            )
        if capability in {
            "writer.paragraph_style.set_outline_level",
            "writer.paragraph_style.set_list_style",
            "writer.paragraph_style.configure_line_numbering",
            "writer.paragraph_style.reset_to_parent",
        }:
            style_name = arguments.get("style_name")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("paragraph style name must be non-empty")
            styles = document.StyleFamilies.getByName("ParagraphStyles")
            if not styles.hasByName(style_name):
                raise ConnectorError(f"paragraph style does not exist: {style_name}")
            style = styles.getByName(style_name)
            setter = getattr(style, "setPropertyValue", None)
            getter = getattr(style, "getPropertyValue", None)
            if not callable(setter) or not callable(getter):
                raise ConnectorError("paragraph style has no property interface")
            changed: list[str] = []
            if capability == "writer.paragraph_style.set_outline_level":
                match = re.fullmatch(
                    r"Level ([1-9]|10)", str(arguments.get("outline_level"))
                )
                if match is None:
                    raise ConnectorError("paragraph style outline level is invalid")
                setter("OutlineLevel", int(match.group(1)))
                changed.append("OutlineLevel")
            elif capability == "writer.paragraph_style.set_list_style":
                requested = arguments.get("list_style")
                if not isinstance(requested, str) or not requested:
                    raise ConnectorError("paragraph list style is invalid")
                numbering_styles = document.StyleFamilies.getByName(
                    "NumberingStyles"
                )
                programmatic_name = None
                for candidate_name in numbering_styles.getElementNames():
                    candidate = numbering_styles.getByName(candidate_name)
                    if requested in {
                        str(candidate_name),
                        NUMBERING_STYLE_DISPLAY_NAMES.get(
                            str(candidate_name), str(candidate_name)
                        ),
                        str(getattr(candidate, "DisplayName", candidate_name)),
                    }:
                        programmatic_name = str(candidate_name)
                        break
                if programmatic_name is None:
                    raise ConnectorError("paragraph list style does not exist")
                setter("NumberingStyleName", programmatic_name)
                changed.append("NumberingStyleName")
            elif capability == "writer.paragraph_style.configure_line_numbering":
                operation = arguments.get("operation")
                current = int(getter("ParaLineNumberStartValue"))
                if operation == "enable_restart_at_paragraph":
                    value = current if current > 0 else 1
                elif operation == "increment_restart_start_value":
                    increment = arguments.get("increment")
                    if (
                        isinstance(increment, bool)
                        or not isinstance(increment, int)
                        or increment < 1
                    ):
                        raise ConnectorError(
                            "line-number restart increment must be positive"
                        )
                    value = max(1, current) + increment
                else:
                    raise ConnectorError("line-numbering operation is invalid")
                setter("ParaLineNumberStartValue", value)
                changed.append("ParaLineNumberStartValue")
            else:
                if arguments.get("property_group") != "outline_and_list":
                    raise ConnectorError("paragraph style reset group is invalid")
                reset = getattr(style, "setPropertyToDefault", None)
                if not callable(reset):
                    raise ConnectorError("paragraph style has no default-state reset")
                for property_name in (
                    "OutlineLevel",
                    "NumberingStyleName",
                    "ParaLineNumberStartValue",
                ):
                    reset(property_name)
                    changed.append(property_name)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "style_name": style_name,
                    "changed_properties": changed,
                },
            )
        if capability in {
            "writer.character_format.set_script_fonts",
            "writer.character_format.set_font_effects",
            "writer.character_format.adjust_scale_width",
            "writer.character_format.adjust_position_properties",
        }:
            cursor = document.getCurrentController().getViewCursor()
            getter = getattr(cursor, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("Writer cursor has no character properties")
            properties: dict[str, Any] = {}
            if capability == "writer.character_format.set_script_fonts":
                settings = arguments.get("settings")
                script_properties = {
                    "western": ("CharHeight", "CharLocale"),
                    "east_asian": ("CharHeightAsian", "CharLocaleAsian"),
                    "complex_text_layout": (
                        "CharHeightComplex",
                        "CharLocaleComplex",
                    ),
                }
                if not isinstance(settings, Mapping) or set(settings) != set(
                    script_properties
                ):
                    raise ConnectorError("script font settings are invalid")
                uno = self._load_uno()
                for script, (height_name, locale_name) in script_properties.items():
                    record = settings[script]
                    if (
                        not isinstance(record, Mapping)
                        or record.get("language") != "[None]"
                        or isinstance(record.get("font_size_points"), bool)
                        or not isinstance(
                            record.get("font_size_points"), (int, float)
                        )
                        or float(record["font_size_points"]) <= 0
                    ):
                        raise ConnectorError("script font record is invalid")
                    locale = uno.createUnoStruct("com.sun.star.lang.Locale")
                    locale.Language = "zxx"
                    locale.Country = ""
                    locale.Variant = ""
                    properties[height_name] = float(record["font_size_points"])
                    properties[locale_name] = locale
            elif capability == "writer.character_format.set_font_effects":
                effects = arguments.get("effects")
                required_effects = {
                    "case_mapping",
                    "relief",
                    "hidden",
                    "overline",
                    "strikeout",
                    "underline",
                    "emphasis_mark",
                    "emphasis_position",
                }
                if not isinstance(effects, Mapping) or set(effects) != required_effects:
                    raise ConnectorError("character font effects are invalid")
                uno = self._load_uno()
                case_name = {
                    "UPPERCASE": "UPPERCASE",
                    "lowercase": "LOWERCASE",
                    "Capitalize Every Word": "TITLE",
                    "Small capitals": "SMALLCAPS",
                }.get(effects["case_mapping"])
                relief_name = {
                    "None": "NONE",
                    "Embossed": "EMBOSSED",
                    "Engraved": "ENGRAVED",
                }.get(effects["relief"])
                line_names = {
                    "None": "NONE",
                    "Single": "SINGLE",
                }
                emphasis_name = {
                    ("Dot", "Above text"): "DOT_ABOVE",
                    ("Dot", "Below text"): "DOT_BELOW",
                }.get(
                    (effects["emphasis_mark"], effects["emphasis_position"])
                )
                if (
                    case_name is None
                    or relief_name is None
                    or emphasis_name is None
                    or not isinstance(effects["hidden"], bool)
                    or any(
                        effects[name] not in line_names
                        for name in ("overline", "strikeout", "underline")
                    )
                ):
                    raise ConnectorError("character font effect value is unsupported")
                properties = {
                    "CharCaseMap": uno.getConstantByName(
                        "com.sun.star.style.CaseMap." + case_name
                    ),
                    "CharRelief": uno.getConstantByName(
                        "com.sun.star.text.FontRelief." + relief_name
                    ),
                    "CharHidden": effects["hidden"],
                    "CharOverline": uno.getConstantByName(
                        "com.sun.star.awt.FontUnderline."
                        + line_names[effects["overline"]]
                    ),
                    "CharStrikeout": uno.getConstantByName(
                        "com.sun.star.awt.FontStrikeout."
                        + line_names[effects["strikeout"]]
                    ),
                    "CharUnderline": uno.getConstantByName(
                        "com.sun.star.awt.FontUnderline."
                        + line_names[effects["underline"]]
                    ),
                    "CharEmphasis": uno.getConstantByName(
                        "com.sun.star.text.FontEmphasis." + emphasis_name
                    ),
                }
            elif capability == "writer.character_format.adjust_scale_width":
                steps = arguments.get("steps")
                if (
                    isinstance(steps, bool)
                    or not isinstance(steps, int)
                    or steps < 1
                ):
                    raise ConnectorError("character scale steps must be positive")
                properties["CharScaleWidth"] = int(
                    getter("CharScaleWidth")
                ) + steps
            else:
                adjustments = arguments.get("adjustments")
                if not isinstance(adjustments, Mapping):
                    raise ConnectorError("character position adjustments are invalid")
                required = {
                    "superscript",
                    "relative_font_size",
                    "rotation_90_degrees",
                    "scale_width",
                    "kerning",
                    "pair_kerning",
                    "fit_to_line",
                    "no_hyphenation",
                }
                if set(adjustments) != required or any(
                    adjustments[name] != "toggle"
                    for name in (
                        "superscript",
                        "rotation_90_degrees",
                        "pair_kerning",
                        "fit_to_line",
                        "no_hyphenation",
                    )
                ):
                    raise ConnectorError("character position toggles are invalid")
                for name in ("relative_font_size", "scale_width", "kerning"):
                    if adjustments[name] != {"direction": "up", "steps": 1}:
                        raise ConnectorError(
                            "character position step adjustment is invalid"
                        )
                controller = document.getCurrentController()
                dispatcher = self._service(
                    "com.sun.star.frame.DispatchHelper"
                )
                dispatcher.executeDispatch(
                    controller.getFrame(), ".uno:SuperScript", "", 0, ()
                )
                self._process_events_to_idle()
                properties = {
                    "CharEscapementHeight": int(
                        getter("CharEscapementHeight")
                    )
                    + 1,
                    "CharRotation": 900,
                    "CharScaleWidth": int(getter("CharScaleWidth")),
                    "CharKerning": int(getter("CharKerning")) + 4,
                    "CharAutoKerning": not bool(getter("CharAutoKerning")),
                    "CharRotationIsFitToLine": not bool(
                        getter("CharRotationIsFitToLine")
                    ),
                    "CharNoHyphenation": not bool(
                        getter("CharNoHyphenation")
                    ),
                }
            for property_name, value in properties.items():
                try:
                    if property_name == "CharEscapementHeight":
                        uno = self._load_uno()
                        uno.invoke(
                            cursor,
                            "setPropertyValue",
                            (property_name, uno.Any("byte", value)),
                        )
                    else:
                        self._set_cursor_property(cursor, property_name, value)
                except Exception as error:
                    raise ConnectorError(
                        f"Writer rejected character property {property_name}: {error}"
                    ) from error
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "changed_properties": sorted(properties),
                },
            )
        if capability in {
            "writer.watermark.set_text",
            "writer.watermark.adjust_angle",
            "writer.watermark.adjust_transparency",
            "writer.watermark.clear_text",
        }:
            state = dict(
                self._watermark_state
                if self._watermark_state is not None
                else self._document_watermark_state(document)
            )
            if capability == "writer.watermark.set_text":
                text_value = arguments.get("text")
                if not isinstance(text_value, str) or not text_value:
                    raise ConnectorError("watermark text must be non-empty")
                state["text"] = text_value
            elif capability == "writer.watermark.clear_text":
                state["text"] = ""
            else:
                steps = arguments.get("steps")
                if (
                    isinstance(steps, bool)
                    or not isinstance(steps, int)
                    or steps < 1
                ):
                    raise ConnectorError("watermark steps must be positive")
                if capability == "writer.watermark.adjust_angle":
                    state["angle"] = int(state["angle"]) + 45 * steps
                else:
                    state["transparency"] = (
                        int(state["transparency"]) + steps
                    )
                    if int(state["transparency"]) > 100:
                        raise ConnectorError(
                            "watermark transparency exceeds 100 percent"
                        )
            controller = document.getCurrentController()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:Watermark",
                "",
                0,
                self._dispatch_properties(
                    Text=state["text"],
                    Font=state["font"],
                    Angle=int(state["angle"]),
                    Transparency=int(state["transparency"]),
                    Color=int(state["color"]),
                ),
            )
            self._process_events_to_idle()
            self._watermark_state = state
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, **state},
            )
        if capability == "writer.content_control.insert":
            controller = document.getCurrentController()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:InsertDropdownContentControl",
                "",
                0,
                (),
            )
            self._process_events_to_idle()
            self._unique_writer_content_control(document)
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "dispatch_command": ".uno:InsertDropdownContentControl",
                    "content_control_count": 1,
                },
            )
        if capability == "writer.content_control.list_items.add":
            display_text = arguments.get("display_text")
            value = arguments.get("value")
            if not isinstance(display_text, str) or not isinstance(value, str):
                raise ConnectorError(
                    "content-control display_text and value must be strings"
                )
            control = self._unique_writer_content_control(document)
            current = list(control.ListItems)
            uno = self._load_uno()
            item = []
            for name, field_value in (
                ("DisplayText", display_text),
                ("Value", value),
            ):
                field = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
                field.Name = name
                field.Value = field_value
                item.append(field)
            control.ListItems = tuple([*current, tuple(item)])
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "previous_item_count": len(current),
                    "item_count": len(control.ListItems),
                },
            )
        if capability == "writer.content_control.properties.configure":
            values = {
                name: arguments.get(name)
                for name in (
                    "initial_alias",
                    "initial_tag",
                    "initial_tab_index",
                    "alias_edit_text",
                    "tag_edit_text",
                    "tab_index_edit_text",
                )
            }
            if not all(isinstance(value, str) for value in values.values()):
                raise ConnectorError(
                    "content-control property arguments must be strings"
                )
            control = self._unique_writer_content_control(document)
            final_tab_text = (
                values["tab_index_edit_text"] + values["initial_tab_index"]
            )
            try:
                signed_tab_index = int(final_tab_text)
            except ValueError as error:
                raise ConnectorError(
                    "content-control tab index is not an integer"
                ) from error
            control.Alias = values["alias_edit_text"] + values["initial_alias"]
            control.Tag = values["tag_edit_text"] + values["initial_tag"]
            control.TabIndex = signed_tab_index % (1 << 32)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "alias": str(control.Alias),
                    "tag": str(control.Tag),
                    "tab_index": int(control.TabIndex),
                },
            )
        if capability == "writer.embedded_object.insert":
            object_type = arguments.get("object_type")
            if not isinstance(object_type, str) or not object_type.strip():
                raise ConnectorError("embedded object_type must be a non-empty string")
            normalized_type = object_type.strip().casefold()
            clsid = EMBEDDED_OBJECT_CLSIDS.get(normalized_type)
            if clsid is None:
                raise ConnectorError(
                    "embedded object_type must be one of "
                    + ", ".join(sorted(EMBEDDED_OBJECT_CLSIDS))
                )
            before = self._collection_count(document.EmbeddedObjects)
            embedded = document.createInstance(
                "com.sun.star.text.TextEmbeddedObject"
            )
            set_property = getattr(embedded, "setPropertyValue", None)
            if callable(set_property):
                set_property("CLSID", clsid)
            elif hasattr(embedded, "CLSID"):
                embedded.CLSID = clsid
            else:
                raise ConnectorError("TextEmbeddedObject exposes no CLSID property")
            cursor = document.Text.createTextCursor()
            document.Text.insertTextContent(cursor, embedded, False)
            self._process_events_to_idle()
            after = self._collection_count(document.EmbeddedObjects)
            if after != before + 1:
                raise ConnectorError("LibreOffice did not insert one embedded object")
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "object_type": normalized_type,
                    "clsid": clsid,
                    "embedded_objects_before": before,
                    "embedded_objects_after": after,
                },
            )
        if capability == "writer.signature_line.insert":
            values = {
                name: arguments.get(name)
                for name in (
                    "suggested_signer_name",
                    "suggested_signer_title",
                    "suggested_signer_email",
                    "signing_instructions",
                )
            }
            if not all(isinstance(value, str) for value in values.values()):
                raise ConnectorError("signature-line text arguments must be strings")
            can_add_comments = arguments.get("can_add_comments")
            show_sign_date = arguments.get("show_sign_date")
            if not isinstance(can_add_comments, bool) or not isinstance(
                show_sign_date, bool
            ):
                raise ConnectorError("signature-line options must be boolean")
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="300">'
                '<rect width="600" height="300" fill="white"/>'
                '<line x1="30" y1="210" x2="570" y2="210" stroke="black"/>'
                f'<text x="30" y="245">{escape(values["suggested_signer_name"])}</text>'
                f'<text x="30" y="275">{escape(values["suggested_signer_title"])}</text>'
                "</svg>"
            ).encode("utf-8")
            graphic = self._graphic_from_svg(svg)
            shape = document.createInstance(
                "com.sun.star.drawing.GraphicObjectShape"
            )
            if shape is None:
                raise ConnectorError("LibreOffice did not create a signature shape")
            properties = {
                "Graphic": graphic,
                "SignatureLineUnsignedImage": graphic,
                "IsSignatureLine": True,
                "SignatureLineId": str(uuid.uuid4()),
                "SignatureLineSuggestedSignerName": values["suggested_signer_name"],
                "SignatureLineSuggestedSignerTitle": values["suggested_signer_title"],
                "SignatureLineSuggestedSignerEmail": values["suggested_signer_email"],
                "SignatureLineSigningInstructions": values["signing_instructions"],
                "SignatureLineShowSignDate": show_sign_date,
                "SignatureLineCanAddComment": can_add_comments,
            }
            setter = getattr(shape, "setPropertyValue", None)
            for name, value in properties.items():
                if callable(setter):
                    setter(name, value)
                else:
                    setattr(shape, name, value)
            uno = self._load_uno()
            size = uno.createUnoStruct("com.sun.star.awt.Size")
            size.Width = 6000
            size.Height = 3000
            shape.setSize(size)
            shape.AnchorType = uno.Enum(
                "com.sun.star.text.TextContentAnchorType", "AT_PARAGRAPH"
            )
            cursor = document.getCurrentController().getViewCursor()
            cursor.getText().insertTextContent(cursor, shape, True)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "signature_line_inserted": True,
                    "show_sign_date": show_sign_date,
                    "can_add_comments": can_add_comments,
                },
            )
        if capability == "writer.frame.insert":
            columns = arguments.get("columns")
            rows = arguments.get("rows")
            anchor_type = arguments.get("anchor_type")
            selection = arguments.get("selection")
            if (
                selection is None
                and columns is not None
                and rows is not None
                and anchor_type is not None
            ):
                selection = "selected_table"
            table_backed = (
                columns is not None or rows is not None or selection is not None
            )
            if table_backed and (
                columns is None or rows is None or selection != "selected_table"
            ):
                raise ConnectorError(
                    "table-backed frame insertion requires columns, rows, "
                    "and selection=selected_table"
                )
            if table_backed and (
                    isinstance(columns, bool)
                    or not isinstance(columns, int)
                    or columns < 1
                    or isinstance(rows, bool)
                    or not isinstance(rows, int)
                    or rows < 1
                    or (
                        anchor_type is not None
                        and (
                            isinstance(anchor_type, bool)
                            or not isinstance(anchor_type, int)
                            or anchor_type < 0
                        )
                    )
                ):
                raise ConnectorError(
                    "frame columns and rows must be positive integers and "
                    "anchor_type must be a non-negative integer"
                )
            if self._writer_text_frames(document):
                raise ConnectorError(
                    "frame insertion requires no existing text frame"
                )
            dispatch_commands: list[str] = []
            if table_backed:
                if anchor_type is None:
                    anchor_type = 0
                controller = document.getCurrentController()
                dispatcher = self._service("com.sun.star.frame.DispatchHelper")
                frame = controller.getFrame()
                dispatcher.executeDispatch(
                    frame,
                    ".uno:InsertTable",
                    "",
                    0,
                    self._dispatch_properties(Columns=columns, Rows=rows),
                )
                dispatcher.executeDispatch(frame, ".uno:SelectAll", "", 0, ())
                dispatcher.executeDispatch(
                    frame,
                    ".uno:InsertFrame",
                    "",
                    0,
                    self._dispatch_properties(AnchorType=anchor_type),
                )
                dispatch_commands = [
                    ".uno:InsertTable",
                    ".uno:SelectAll",
                    ".uno:InsertFrame",
                ]
                insertion_mode = "selected_table"
            else:
                text_frame = document.createInstance(
                    "com.sun.star.text.TextFrame"
                )
                if text_frame is None:
                    raise ConnectorError(
                        "Writer did not create the public TextFrame service"
                    )
                cursor = document.Text.createTextCursor()
                document.Text.insertTextContent(cursor, text_frame, False)
                insertion_mode = "default_text_frame"
            self._process_events_to_idle()
            inserted_frame = self._unique_writer_text_frame(document)
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "dispatch_commands": dispatch_commands,
                    "insertion_mode": insertion_mode,
                    "columns": columns,
                    "rows": rows,
                    "anchor_type": anchor_type,
                    "is_split_allowed": bool(inserted_frame.IsSplitAllowed),
                },
            )
        if capability == "writer.frame.split_across_pages.set":
            allowed = arguments.get("allowed")
            if not isinstance(allowed, bool):
                raise ConnectorError("allowed must be boolean")
            frame = self._unique_writer_text_frame(document)
            try:
                frame.IsSplitAllowed = allowed
            except Exception as error:
                raise ConnectorError(
                    "Writer rejected IsSplitAllowed update"
                ) from error
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "allowed": allowed,
                },
            )
        if capability == "writer.page_break.enabled.set":
            enabled = arguments.get("enabled")
            if not isinstance(enabled, bool):
                raise ConnectorError("enabled must be boolean")
            if enabled:
                raise ConnectorError(
                    "implicit page-break target resolution only supports disabling "
                    "an existing active break"
                )
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "enabled": enabled,
                    **self._clear_unique_page_break(document),
                },
            )
        if capability == "writer.document.protection.provide_password":
            password = arguments.get("password")
            if not isinstance(password, str):
                raise ConnectorError("password must be a string")
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    **self._provide_modify_password(document, password),
                },
            )
        if capability == "writer.file.read_only_protection":
            values = {
                name: arguments.get(name)
                for name in (
                    "destination_path",
                    "read_only_password",
                    "read_only_password_confirmation",
                    "reopen_path",
                )
            }
            if not all(isinstance(value, str) for value in values.values()):
                raise ConnectorError(
                    "read-only protection arguments must all be strings"
                )
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    **self._save_and_reopen_read_only_protected(
                        document,
                        destination_path=values["destination_path"],
                        password=values["read_only_password"],
                        confirmation=values[
                            "read_only_password_confirmation"
                        ],
                        reopen_path=values["reopen_path"],
                        format_hint=arguments.get("format"),
                        format_confirmation=arguments.get(
                            "format_confirmation"
                        ),
                    ),
                },
            )
        if capability == "writer.section.endnotes.collect_at_text_end":
            section_name = arguments.get("section_name")
            enabled = arguments.get("enabled")
            if not isinstance(section_name, str) or not section_name:
                raise ConnectorError("section_name must be a non-empty string")
            if not isinstance(enabled, bool):
                raise ConnectorError("enabled must be boolean")
            sections = document.TextSections
            if not sections.hasByName(section_name):
                raise ConnectorError(f"text section does not exist: {section_name}")
            section = sections.getByName(section_name)
            section.EndnoteIsCollectAtTextEnd = enabled
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "section_name": section_name,
                    "enabled": enabled,
                },
            )
        if capability == "writer.section.insert":
            sections = document.TextSections
            existing = set(sections.getElementNames())
            suffix = 1
            while f"Section{suffix}" in existing:
                suffix += 1
            section_name = f"Section{suffix}"
            section = document.createInstance("com.sun.star.text.TextSection")
            if section is None:
                raise ConnectorError(
                    "Writer did not create the public TextSection service"
                )
            set_name = getattr(section, "setName", None)
            if callable(set_name):
                set_name(section_name)
            else:
                section.Name = section_name
            cursor = document.Text.createTextCursor()
            document.Text.insertTextContent(cursor, section, False)
            self._process_events_to_idle()
            if not sections.hasByName(section_name):
                raise ConnectorError("Writer did not insert the requested text section")
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "section_name": section_name,
                    "section_count": self._collection_count(sections),
                },
            )
        if capability == "writer.section.visibility.set":
            section_name = arguments.get("section_name")
            hidden = arguments.get("hidden")
            if not isinstance(section_name, str) or not section_name:
                raise ConnectorError("section_name must be a non-empty string")
            if not isinstance(hidden, bool):
                raise ConnectorError("hidden must be boolean")
            sections = document.TextSections
            if not sections.hasByName(section_name):
                raise ConnectorError(f"text section does not exist: {section_name}")
            sections.getByName(section_name).IsVisible = not hidden
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "section_name": section_name,
                    "hidden": hidden,
                },
            )
        if capability == "writer.selection.delete":
            confirm = arguments.get("confirm")
            if confirm is not True:
                raise ConnectorError(
                    "section deletion executes only when confirm is true"
                )
            section = self._unique_writer_section(document)
            dispose = getattr(section, "dispose", None)
            if not callable(dispose):
                raise ConnectorError("Writer text section has no dispose operation")
            dispose()
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "confirmed": True,
                    "section_count": self._collection_count(document.TextSections),
                },
            )
        if capability in {"writer.note.insert", "writer.note.insert_text"}:
            note_type = arguments.get("note_type")
            marker_mode = arguments.get("marker_mode")
            marker = arguments.get("marker", "")
            text = arguments.get("text", "")
            if note_type not in {"footnote", "endnote"}:
                raise ConnectorError("note_type must be footnote or endnote")
            if marker_mode not in {"automatic", "character"}:
                raise ConnectorError(
                    "marker_mode must be automatic or character"
                )
            if not isinstance(marker, str):
                raise ConnectorError("note marker must be a string")
            if not isinstance(text, str):
                raise ConnectorError("note text must be a string")
            if marker_mode == "character" and not marker:
                raise ConnectorError(
                    "character note markers must be non-empty"
                )
            service = (
                "com.sun.star.text.Endnote"
                if note_type == "endnote"
                else "com.sun.star.text.Footnote"
            )
            note = document.createInstance(service)
            note.setLabel(marker if marker_mode == "character" else "")
            view_cursor = document.getCurrentController().getViewCursor()
            document.Text.insertTextContent(view_cursor.getStart(), note, False)
            if capability == "writer.note.insert_text":
                note.String = text
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "note_type": note_type,
                    "marker_mode": marker_mode,
                    "marker": marker if marker_mode == "character" else "",
                    "text": text if capability == "writer.note.insert_text" else "",
                },
            )
        if capability == "writer.page_style.set_writing_direction":
            style_name = arguments.get("page_style")
            direction = arguments.get("writing_direction")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("page_style must be a non-empty string")
            if not isinstance(direction, str):
                raise ConnectorError("writing_direction must be a string")
            mode = PAGE_WRITING_MODES.get(direction.casefold())
            if mode is None:
                raise ConnectorError(
                    "writing_direction must be a supported horizontal direction"
                )
            style = self._page_style(document, style_name)
            if not hasattr(style, "WritingMode"):
                raise ConnectorError(
                    f"page style has no WritingMode property: {style_name}"
                )
            previous_mode = int(style.WritingMode)
            style.WritingMode = mode
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "page_style": style_name,
                    "writing_direction": direction,
                    "previous_writing_mode": previous_mode,
                    "writing_mode": mode,
                },
            )
        if capability == "writer.page_style.set_orientation":
            style_name = arguments.get("page_style")
            orientation = arguments.get("orientation")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("page_style must be a non-empty string")
            if orientation not in {"landscape", "portrait"}:
                raise ConnectorError(
                    "orientation must be landscape or portrait"
                )
            style = self._page_style(document, style_name)
            for property_name in ("IsLandscape", "Width", "Height"):
                if not hasattr(style, property_name):
                    raise ConnectorError(
                        f"page style property is unavailable: {property_name}"
                    )
            landscape = orientation == "landscape"
            width = int(style.Width)
            height = int(style.Height)
            style.IsLandscape = landscape
            if (landscape and width < height) or (
                not landscape and width > height
            ):
                style.Width, style.Height = height, width
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "page_style": style_name,
                    "orientation": orientation,
                    "is_landscape": bool(style.IsLandscape),
                    "width": int(style.Width),
                    "height": int(style.Height),
                },
            )
        if capability == "writer.page_grid.set_display":
            enabled = arguments.get("enabled")
            if not isinstance(enabled, bool):
                raise ConnectorError("page-grid display enabled must be boolean")
            view_cursor = document.getCurrentController().getViewCursor()
            style_name = str(
                getattr(view_cursor, "PageStyleName", "")
                or getattr(view_cursor, "PageDescName", "")
                or "Standard"
            )
            style = self._page_style(document, style_name)
            if not hasattr(style, "GridDisplay"):
                raise ConnectorError(
                    f"page style has no GridDisplay property: {style_name}"
                )
            previous = bool(style.GridDisplay)
            style.GridDisplay = enabled
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "page_style": style_name,
                    "previous_grid_display": previous,
                    "grid_display_enabled": enabled,
                },
            )
        if capability == "writer.page_style.background.default_solid.set":
            style_name = arguments.get("page_style")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("page_style must be a non-empty string")
            style = self._page_style(document, style_name)
            for property_name in ("FillStyle", "FillColor"):
                if not hasattr(style, property_name):
                    raise ConnectorError(
                        f"page style property is unavailable: {property_name}"
                    )
            uno = self._load_uno()
            previous_color = int(style.FillColor)
            style.FillStyle = uno.Enum(
                "com.sun.star.drawing.FillStyle", "SOLID"
            )
            style.FillColor = DEFAULT_SHAPE_FILL_COLOR
            if hasattr(style, "BackColor"):
                style.BackColor = DEFAULT_SHAPE_FILL_COLOR
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "page_style": style_name,
                    "fill_style": "SOLID",
                    "previous_fill_color": previous_color,
                    "fill_color": DEFAULT_SHAPE_FILL_COLOR,
                },
            )
        if capability in PAGE_STYLE_SHARED_CONTENT_PROPERTIES:
            style_name = arguments.get("page_style")
            same_left_right = arguments.get("same_left_right")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("page_style must be a non-empty string")
            if not isinstance(same_left_right, bool):
                raise ConnectorError("same_left_right must be boolean")
            style = self._page_style(document, style_name)
            property_name = PAGE_STYLE_SHARED_CONTENT_PROPERTIES[capability]
            if not hasattr(style, property_name):
                raise ConnectorError(
                    f"page style property is unavailable: {property_name}"
                )
            previous_value = bool(getattr(style, property_name))
            setattr(style, property_name, same_left_right)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "page_style": style_name,
                    "property": property_name,
                    "previous_same_left_right": previous_value,
                    "same_left_right": same_left_right,
                },
            )
        if capability == "writer.page_break.delete":
            target = arguments.get("target")
            if target != "PageBreak":
                raise ConnectorError("target must equal PageBreak")
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "target": target,
                    **self._clear_unique_page_break(document),
                },
            )
        if capability == "writer.title_page.insert":
            mode = arguments.get("mode")
            if mode != "insert_new_pages":
                raise ConnectorError("mode must equal insert_new_pages")
            page_count = arguments.get("page_count", 1)
            starting_page = arguments.get("starting_page", 1)
            if page_count != 1 or starting_page != 1:
                return ConnectorRecord(
                    "execute",
                    True,
                    {
                        "capability": capability,
                        "mode": mode,
                        **self._configure_title_pages(
                            document,
                            {
                                "operation": "insert_new_pages",
                                "page_count": page_count,
                                "starting_page": starting_page,
                            },
                        ),
                    },
                )
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "mode": mode,
                    **self._insert_default_title_page(document),
                },
            )
        if capability == "writer.title_pages.configure":
            operation = arguments.get("operation")
            if operation == "reapply_current_settings":
                unexpected = set(arguments) - {"operation"}
                if unexpected:
                    raise ConnectorError(
                        "reapply_current_settings accepts no additional arguments"
                    )
                return ConnectorRecord(
                    "execute",
                    True,
                    {
                        "capability": capability,
                        **self._reapply_title_page_settings(document),
                    },
                )
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    **self._configure_title_pages(document, arguments),
                },
            )
        if capability in {
            "writer.date_form_field.date_format.select",
            "writer.form_field.date_format.select",
        }:
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    **self._select_date_form_field_format(document, arguments),
                },
            )
        if capability in {
            "writer.tracked_changes.construct_and_reject_previous",
            "writer.tracked_changes.accept_previous_twice",
            "writer.tracked_changes.reject_next",
        }:
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            frame = document.getCurrentController().getFrame()
            commands = []
            if capability == "writer.tracked_changes.construct_and_reject_previous":
                texts = [
                    arguments.get(name)
                    for name in (
                        "first_text",
                        "second_text",
                        "third_text",
                        "fourth_text",
                        "fifth_text",
                    )
                ]
                if not all(isinstance(value, str) for value in texts):
                    raise ConnectorError("tracked text arguments must be strings")
                for index, value in enumerate(texts):
                    document.RecordChanges = index % 2 == 0
                    cursor = document.Text.createTextCursor()
                    cursor.gotoEnd(False)
                    document.Text.insertString(cursor, value, False)
                commands = [
                    ".uno:PreviousTrackedChange",
                    ".uno:RejectTrackedChange",
                ]
            elif capability == "writer.tracked_changes.accept_previous_twice":
                commands = [
                    ".uno:PreviousTrackedChange",
                    ".uno:PreviousTrackedChange",
                    ".uno:AcceptTrackedChange",
                ]
            else:
                commands = [
                    ".uno:NextTrackedChange",
                    ".uno:RejectTrackedChange",
                ]
            for command in commands:
                dispatcher.executeDispatch(frame, command, "", 0, ())
                self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "dispatch_commands": commands,
                    "pending_changes": self._collection_count(document.Redlines),
                },
            )
        if capability in {
            "writer.tracked_changes.column_deletion.accept",
            "writer.tracked_changes.column_insertion.reject",
        }:
            if (
                capability.endswith("column_deletion.accept")
                and arguments.get("change_index") != 0
            ):
                raise ConnectorError("column deletion change_index must equal 0")
            commands = (
                [".uno:NextTrackedChange", ".uno:AcceptTrackedChange"]
                if capability.endswith("column_deletion.accept")
                else [".uno:RejectTrackedChange"]
            )
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            frame = document.getCurrentController().getFrame()
            for command in commands:
                dispatcher.executeDispatch(frame, command, "", 0, ())
                self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "dispatch_commands": commands,
                    "pending_changes": self._collection_count(document.Redlines),
                },
            )
        if capability == "writer.table.delete":
            count = arguments.get("count")
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ConnectorError(
                    "cursor navigation count must be a non-negative integer"
                )
            controller = document.getCurrentController()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            for _ in range(count):
                dispatcher.executeDispatch(
                    controller.getFrame(),
                    ".uno:GoDown",
                    "",
                    0,
                    (),
                )
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:DeleteTable",
                "",
                0,
                (),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "cursor_navigation_count": count,
                    "dispatch_commands": [
                        *([".uno:GoDown"] * count),
                        ".uno:DeleteTable",
                    ],
                },
            )
        if capability == "writer.drawing.anchor.set":
            shape_index = arguments.get("shape_index")
            anchor_type = arguments.get("anchor_type")
            if (
                isinstance(shape_index, bool)
                or not isinstance(shape_index, int)
                or shape_index < 0
            ):
                raise ConnectorError("shape_index must be a non-negative integer")
            if anchor_type not in {"AT_PAGE", "AT_PARAGRAPH"}:
                raise ConnectorError(
                    "anchor_type must equal AT_PAGE or AT_PARAGRAPH"
                )
            draw_page = document.DrawPage
            object_count = self._collection_count(draw_page)
            if shape_index >= object_count:
                raise ConnectorError(f"shape_index {shape_index} does not exist")
            shape = draw_page.getByIndex(shape_index)
            shape.AnchorType = self._load_uno().Enum(
                "com.sun.star.text.TextContentAnchorType", anchor_type
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "shape_index": shape_index,
                    "anchor_type": anchor_type,
                },
            )
        if capability == "writer.drawing.delete":
            draw_page = document.DrawPage
            object_count = self._collection_count(draw_page)
            if object_count != 1:
                raise ConnectorError(
                    "drawing deletion requires exactly one unambiguous drawing"
                )
            shape = draw_page.getByIndex(0)
            controller = document.getCurrentController()
            if not controller.select(shape):
                raise ConnectorError("unique drawing could not be selected")
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:Delete",
                "",
                0,
                (),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "shape_index": 0,
                    "dispatch_command": ".uno:Delete",
                },
            )
        if capability == "writer.shape.insert":
            shape = arguments.get("shape")
            key_modifier = arguments.get("key_modifier", 0)
            if not isinstance(shape, str) or not re.fullmatch(
                r"[A-Za-z][A-Za-z0-9_-]*", shape
            ):
                raise ConnectorError("shape must be a basic-shape command name")
            if (
                isinstance(key_modifier, bool)
                or not isinstance(key_modifier, int)
                or key_modifier < 0
            ):
                raise ConnectorError("key_modifier must be a non-negative integer")
            uno = self._load_uno()
            dispatch_arguments: tuple[Any, ...] = ()
            if key_modifier:
                modifier = uno.createUnoStruct(
                    "com.sun.star.beans.PropertyValue"
                )
                modifier.Name = "KeyModifier"
                modifier.Value = key_modifier
                dispatch_arguments = (modifier,)
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            command = f".uno:BasicShapes.{shape}"
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(),
                command,
                "",
                0,
                dispatch_arguments,
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "shape": shape,
                    "key_modifier": key_modifier,
                    "dispatch_command": command,
                },
            )
        if capability in {
            "writer.form_control.size.set_width",
            "writer.form_control.size.set_height",
        }:
            value = arguments.get("value")
            if not isinstance(value, str):
                raise ConnectorError("shape size value must be a string")
            requested = self._measurement_mm100(value)
            shape = self._writer_draw_shape(document, arguments)
            size = shape.getSize()
            dimension = (
                "Width"
                if capability == "writer.form_control.size.set_width"
                else "Height"
            )
            previous = int(getattr(size, dimension))
            setattr(size, dimension, requested)
            shape.setSize(size)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "dimension": dimension.lower(),
                    "previous_mm100": previous,
                    "requested_mm100": requested,
                },
            )
        if capability == "writer.shape.text.auto_grow.set":
            enabled = arguments.get("enabled")
            if not isinstance(enabled, bool):
                raise ConnectorError("shape text auto-grow enabled must be boolean")
            shape = self._writer_draw_shape(document, arguments)
            supported = []
            for property_name in ("TextAutoGrowHeight", "TextAutoGrowWidth"):
                if hasattr(shape, property_name):
                    setattr(shape, property_name, enabled)
                    supported.append(property_name)
            if not supported:
                raise ConnectorError("shape exposes no text auto-grow properties")
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "enabled": enabled,
                    "properties": supported,
                },
            )
        if capability == "writer.comment.insert":
            comment_text = arguments.get("text")
            if not isinstance(comment_text, str):
                raise ConnectorError("comment text must be a string")
            existing = self._annotation_fields(document)
            controller = document.getCurrentController()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:InsertAnnotation",
                "",
                0,
                self._dispatch_properties(Text=comment_text),
            )
            self._process_events_to_idle()
            current = self._annotation_fields(document)
            if len(current) != len(existing) + 1:
                raise ConnectorError(
                    "InsertAnnotation did not create one unambiguous comment"
                )
            inserted = current[-1]
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "comment_name": str(getattr(inserted, "Name", "")),
                    "text": comment_text,
                },
            )
        if capability == "writer.comment.create_after_text":
            preceding_text = arguments.get("preceding_text")
            comment_text = arguments.get("comment_text")
            comment_id = arguments.get("comment_id")
            if not all(
                isinstance(value, str) and value
                for value in (preceding_text, comment_text, comment_id)
            ):
                raise ConnectorError("comment anchor, ID, and text must be non-empty")
            descriptor = document.createSearchDescriptor()
            descriptor.SearchString = preceding_text
            matches = document.findAll(descriptor)
            match_count = self._collection_count(matches)
            if match_count > 1:
                raise ConnectorError("comment preceding text is not unique")
            if match_count == 1:
                match = matches.getByIndex(0)
                get_end = getattr(match, "getEnd", None)
                anchor = get_end() if callable(get_end) else match
            else:
                cursor = document.Text.createTextCursor()
                goto_end = getattr(cursor, "gotoEnd", None)
                if not callable(goto_end):
                    raise ConnectorError("Writer text cursor cannot reach document end")
                goto_end(False)
                document.Text.insertString(cursor, preceding_text, False)
                anchor = cursor
            comment = document.createInstance(
                "com.sun.star.text.TextField.Annotation"
            )
            comment.Content = comment_text
            document.Text.insertTextContent(anchor, comment, False)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "comment_id": comment_id,
                    "comment_text": comment_text,
                    "preceding_text": preceding_text,
                },
            )
        if capability in {"writer.comment.insert_text", "writer.comment.resolve"}:
            comment_id = arguments.get("comment_id")
            if not isinstance(comment_id, str) or not comment_id:
                raise ConnectorError("comment operation requires source comment ID")
            comments = self._annotation_fields(document)
            if len(comments) != 1:
                raise ConnectorError(
                    "comment operation requires exactly one unambiguous annotation"
                )
            comment = comments[0]
            if capability == "writer.comment.insert_text":
                text_value = arguments.get("text")
                if not isinstance(text_value, str) or not text_value:
                    raise ConnectorError("comment text must be non-empty")
                comment.Content = text_value
                details = {"text": text_value}
            else:
                setter = getattr(comment, "setPropertyValue", None)
                if callable(setter):
                    setter("Resolved", True)
                elif hasattr(comment, "Resolved"):
                    comment.Resolved = True
                else:
                    raise ConnectorError("annotation exposes no Resolved property")
                details = {"resolved": True}
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "comment_id": comment_id,
                    **details,
                },
            )
        if capability in {
            "writer.comment.delete",
            "writer.comment.resolve_multiple",
            "writer.comment.delete_multiple",
            "writer.comment.delete_all",
        }:
            comments = self._annotation_fields(document)
            if capability == "writer.comment.delete_all":
                raw_ids = [f"Comment{index + 1}" for index in range(len(comments))]
                selected = comments
            else:
                raw_ids: Any = (
                    [arguments.get("comment_id")]
                    if capability == "writer.comment.delete"
                    else arguments.get("comment_ids")
                )
                if (
                    not isinstance(raw_ids, list)
                    or not raw_ids
                    or not all(
                        isinstance(comment_id, str)
                        and re.fullmatch(r"Comment[1-9][0-9]*", comment_id)
                        for comment_id in raw_ids
                    )
                    or len(set(raw_ids)) != len(raw_ids)
                ):
                    raise ConnectorError("comment IDs must be unique CommentN values")
                selected = []
                for comment_id in raw_ids:
                    index = int(comment_id.removeprefix("Comment")) - 1
                    if not 0 <= index < len(comments):
                        raise ConnectorError(f"comment does not exist: {comment_id}")
                    selected.append(comments[index])
            if capability == "writer.comment.resolve_multiple":
                for comment in selected:
                    setter = getattr(comment, "setPropertyValue", None)
                    if callable(setter):
                        setter("Resolved", True)
                    elif hasattr(comment, "Resolved"):
                        comment.Resolved = True
                    else:
                        raise ConnectorError("annotation exposes no Resolved property")
                operation = "resolve"
            else:
                for comment in selected:
                    anchor = comment.getAnchor()
                    anchor.getText().removeTextContent(comment)
                operation = "delete"
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "operation": operation,
                    "comment_ids": list(raw_ids),
                },
            )
        if capability == "writer.comment.thread.create":
            comment_text = arguments.get("comment_text")
            author_name = arguments.get("author_name")
            reply_text = arguments.get("reply_text")
            if not all(
                isinstance(value, str) and value
                for value in (comment_text, author_name, reply_text)
            ):
                raise ConnectorError("comment thread text and author must be non-empty")
            text = document.Text
            existing_names = set()
            fields = document.TextFields.createEnumeration()
            while fields.hasMoreElements():
                existing_names.add(str(getattr(fields.nextElement(), "Name", "")))
            controller = document.getCurrentController()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(), ".uno:SelectAll", "", 0, ()
            )
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:InsertAnnotation",
                "",
                0,
                self._dispatch_properties(Text=comment_text),
            )
            self._process_events_to_idle()
            fields = document.TextFields.createEnumeration()
            inserted = []
            while fields.hasMoreElements():
                field = fields.nextElement()
                if str(getattr(field, "Name", "")) not in existing_names:
                    inserted.append(field)
            if len(inserted) != 1:
                raise ConnectorError(
                    "InsertAnnotation did not create one unambiguous annotation"
                )
            original = inserted[0]
            original_name = str(original.Name)
            reply = document.createInstance(
                "com.sun.star.text.TextField.Annotation"
            )
            reply.Content = reply_text
            reply.Author = author_name
            reply.ParentName = original_name
            reply_cursor = text.createTextCursor()
            reply_cursor.gotoEnd(False)
            text.insertTextContent(reply_cursor, reply, False)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "original_name": original_name,
                    "reply_parent_name": str(reply.ParentName),
                    "reply_author": str(reply.Author),
                },
            )
        if capability == "writer.caption.insert":
            caption_text = arguments.get("caption_text")
            asset = arguments.get("asset")
            category = arguments.get("category")
            if category is None:
                category = "Figure" if asset is not None else "Text"
            number_separator = arguments.get("number_separator")
            separator_input = arguments.get("separator_text_input", "")
            position = arguments.get("position_choice", "0")
            if not isinstance(caption_text, str):
                raise ConnectorError("caption_text must be a string")
            if not isinstance(category, str) or not category:
                raise ConnectorError("caption category must be a non-empty string")
            if not isinstance(number_separator, str):
                raise ConnectorError("caption number_separator must be a string")
            if not isinstance(separator_input, str):
                raise ConnectorError("caption separator_text_input must be a string")
            if str(position) not in {"0", "1"}:
                raise ConnectorError("caption position_choice must be 0 or 1")

            if asset is not None:
                if not isinstance(asset, str) or not asset:
                    raise ConnectorError("caption asset must be a non-empty string")
                replace_at_cursor = arguments.get("replace_at_cursor", False)
                draw_page_index = arguments.get("draw_page_index", 0)
                if not isinstance(replace_at_cursor, bool):
                    raise ConnectorError("replace_at_cursor must be boolean")
                if (
                    isinstance(draw_page_index, bool)
                    or not isinstance(draw_page_index, int)
                    or draw_page_index < 0
                ):
                    raise ConnectorError("draw_page_index must be non-negative")
                if self._writer_text_frames(document):
                    raise ConnectorError(
                        "asset caption insertion requires no existing text frame"
                    )
                graphics = document.GraphicObjects
                graphic_count = self._collection_count(graphics)
                if graphic_count > 1:
                    raise ConnectorError(
                        "asset caption insertion requires at most one unambiguous graphic"
                    )
                frame = document.createInstance("com.sun.star.text.TextFrame")
                if frame is None:
                    raise ConnectorError("Writer did not create a TextFrame")
                document_cursor = document.Text.createTextCursor()
                document.Text.insertTextContent(
                    document_cursor, frame, replace_at_cursor
                )
                if graphic_count == 1:
                    get_by_index = getattr(graphics, "getByIndex", None)
                    if callable(get_by_index):
                        graphic_object = get_by_index(0)
                    else:
                        names = list(graphics.getElementNames())
                        graphic_object = graphics.getByName(names[0])
                else:
                    graphic_object = document.createInstance(
                        "com.sun.star.text.TextGraphicObject"
                    )
                    if graphic_object is None:
                        raise ConnectorError(
                            "Writer did not create a TextGraphicObject"
                        )
                    graphic_object.Graphic = self._graphic_from_path(
                        self._official_uitest_asset(asset)
                    )
                frame_cursor = frame.Text.createTextCursor()
                frame.Text.insertTextContent(
                    frame_cursor, graphic_object, False
                )

            frames = document.TextFrames
            names = list(frames.getElementNames())
            if len(names) != 1:
                raise ConnectorError(
                    "caption insertion requires exactly one unambiguous text frame"
                )
            frame = frames.getByName(names[0])
            frame_text = frame.Text
            previous_text = str(frame_text.String).replace("\r\n", "\n")
            previous_separator = ""
            if previous_text:
                last_line = previous_text.rsplit("\n", 1)[-1]
                prefix = f"{category} "
                if last_line.startswith(prefix) and number_separator in last_line:
                    numbered = last_line[len(prefix) :].split(
                        number_separator, 1
                    )[0]
                    previous_separator = numbered.lstrip("0123456789")
            separator = previous_separator + separator_input

            masters = document.getTextFieldMasters()
            master_name = (
                "com.sun.star.text.FieldMaster.SetExpression." + category
            )
            if masters.hasByName(master_name):
                master = masters.getByName(master_name)
            else:
                master = document.createInstance(
                    "com.sun.star.text.FieldMaster.SetExpression"
                )
                master.Name = category
                master.SubType = self._load_uno().getConstantByName(
                    "com.sun.star.text.SetVariableType.SEQUENCE"
                )

            field = document.createInstance(
                "com.sun.star.text.TextField.SetExpression"
            )
            field.Content = f"{category}+1"
            field.NumberFormat = 4
            field.NumberingType = self._load_uno().getConstantByName(
                "com.sun.star.style.NumberingType.ARABIC"
            )
            field.attachTextFieldMaster(master)

            cursor = frame_text.createTextCursor()
            cursor.gotoEnd(False)
            if asset is None:
                control = self._load_uno().getConstantByName(
                    "com.sun.star.text.ControlCharacter.PARAGRAPH_BREAK"
                )
                frame_text.insertControlCharacter(cursor, control, False)
            frame_text.insertString(cursor, f"{category} ", False)
            frame_text.insertTextContent(cursor, field, False)
            frame_text.insertString(
                cursor,
                f"{separator}{number_separator}{caption_text}",
                False,
            )
            document.TextFields.refresh()
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "target": "unique_text_frame",
                    "category": category,
                    "separator": separator,
                    "number_separator": number_separator,
                    "caption_text": caption_text,
                    "asset": asset,
                    "position_choice": str(position),
                    "field_service": (
                        "com.sun.star.text.TextField.SetExpression"
                    ),
                },
            )
        if capability == "writer.paragraph.delete":
            paragraph_name = arguments.get("paragraph")
            if not isinstance(paragraph_name, str):
                raise ConnectorError("paragraph must be an ordinal string")
            paragraph_index = ORDINAL_INDICES.get(paragraph_name.strip().lower())
            if paragraph_index is None:
                raise ConnectorError(
                    "paragraph must be a supported ordinal from first through tenth"
                )
            paragraph = self._paragraph(document, paragraph_index)
            controller = document.getCurrentController()
            view_cursor = controller.getViewCursor()
            paragraph_start = getattr(paragraph, "getStart", lambda: paragraph)()
            view_cursor.gotoRange(paragraph_start, False)
            if not view_cursor.goLeft(1, True):
                raise ConnectorError(
                    "target paragraph has no preceding paragraph boundary"
                )
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:Delete",
                "",
                0,
                (),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "paragraph": paragraph_name,
                    "paragraph_index": paragraph_index,
                    "dispatch_command": ".uno:Delete",
                },
            )
        if capability == "writer.paragraph.insert_text_with_font_size":
            raw_size = arguments.get("font_size")
            text_value = arguments.get("text")
            match = re.fullmatch(
                r"([1-9][0-9]*(?:\.[0-9]+)?)\s*pt",
                str(raw_size),
                flags=re.IGNORECASE,
            )
            if match is None or not isinstance(text_value, str) or not text_value:
                raise ConnectorError("font-sized text requires points and non-empty text")
            size = float(match.group(1))
            text, cursor = self._view_text_cursor(document)
            setter = getattr(cursor, "setPropertyValue", None)
            if callable(setter):
                setter("CharHeight", size)
            else:
                cursor.CharHeight = size
            text.insertString(cursor, text_value, False)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "font_size": size,
                    "text": text_value,
                },
            )
        if capability == "writer.document.insert_page_break":
            text, cursor = self._view_text_cursor(document)
            self._insert_page_break_at_cursor(text, cursor)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "inserted_page_break": True,
                },
            )
        if capability == "writer.field.insert_page_number":
            operation = arguments.get("operation")
            if not isinstance(operation, str) or not operation:
                raise ConnectorError("page-number field operation is required")
            return ConnectorRecord(
                "execute",
                True,
                self._insert_body_page_number_fields(document, operation),
            )
        if capability == "writer.index.update_all":
            indexes = document.DocumentIndexes
            count = self._collection_count(indexes)
            if count < 1:
                raise ConnectorError("Writer document has no document indexes")
            controller = document.getCurrentController()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:UpdateAllIndexes",
                "",
                0,
                (),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "updated_index_count": count,
                    "dispatch_command": ".uno:UpdateAllIndexes",
                },
            )
        if capability == "writer.table.convert_to_text":
            separator_mode = arguments.get("separator_mode")
            delimiters = {
                "tabs": "\t",
                "paragraph": "\n",
                "semicolons": ";",
            }
            if separator_mode == "other":
                delimiter = arguments.get("separator")
                if not isinstance(delimiter, str) or len(delimiter) != 1:
                    raise ConnectorError(
                        "custom table-to-text separator must be one character"
                    )
            else:
                delimiter = delimiters.get(separator_mode)
                if delimiter is None:
                    raise ConnectorError(
                        "separator_mode must be tabs, paragraph, semicolons, or other"
                    )
            uno = self._load_uno()
            delimiter_property = uno.createUnoStruct(
                "com.sun.star.beans.PropertyValue"
            )
            delimiter_property.Name = "Delimiter"
            delimiter_property.Value = delimiter
            controller = document.getCurrentController()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:ConvertTableToText",
                "",
                0,
                (delimiter_property,),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "separator_mode": separator_mode,
                    "separator": delimiter,
                    "dispatch_command": ".uno:ConvertTableToText",
                },
            )
        if capability in {"writer.history.undo", "writer.history.redo"}:
            count = arguments.get("count", 1)
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise ConnectorError("history count must be a positive integer")
            controller = document.getCurrentController()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            prepare_undo_count = arguments.get("prepare_undo_count", 0)
            if (
                isinstance(prepare_undo_count, bool)
                or not isinstance(prepare_undo_count, int)
                or prepare_undo_count < 0
            ):
                raise ConnectorError("prepare_undo_count must be non-negative")
            if prepare_undo_count and capability != "writer.history.redo":
                raise ConnectorError(
                    "history preparation Undo is only valid before Redo"
                )
            undo_manager = None
            get_undo_manager = getattr(document, "getUndoManager", None)
            if callable(get_undo_manager):
                undo_manager = get_undo_manager()
            if capability == "writer.history.undo" and undo_manager is not None:
                is_undo_possible = getattr(undo_manager, "isUndoPossible", None)
                if callable(is_undo_possible) and not is_undo_possible():
                    return ConnectorRecord(
                        "execute",
                        True,
                        {
                            "capability": capability,
                            "history_count": count,
                            "dispatch_command": ".uno:Undo",
                            "history_preparation": None,
                            "applied": False,
                        },
                    )
            style_name = arguments.get("style_name")
            if style_name is not None:
                if capability != "writer.history.undo":
                    raise ConnectorError(
                        "history style preparation is only valid before Undo"
                    )
                if not isinstance(style_name, str) or not style_name:
                    raise ConnectorError("frame style_name must be non-empty")
                frame = self._unique_writer_text_frame(document)
                if not controller.select(frame):
                    raise ConnectorError("Writer could not select the target text frame")
                dispatcher.executeDispatch(
                    controller.getFrame(),
                    ".uno:StyleNewByExample",
                    "",
                    0,
                    self._dispatch_properties(
                        Param=style_name,
                        Family=self._load_uno().Any("short", 4),
                    ),
                )
                frame_styles = document.StyleFamilies.getByName("FrameStyles")
                if not frame_styles.hasByName(style_name):
                    raise ConnectorError(
                        "Writer did not create the requested frame style"
                    )
            dispatch_command = (
                ".uno:Undo"
                if capability == "writer.history.undo"
                else ".uno:Redo"
            )
            for _ in range(prepare_undo_count):
                dispatcher.executeDispatch(
                    controller.getFrame(), ".uno:Undo", "", 0, ()
                )
            for _ in range(count):
                dispatcher.executeDispatch(
                    controller.getFrame(),
                    dispatch_command,
                    "",
                    0,
                    (),
                )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "history_count": count,
                    "prepare_undo_count": prepare_undo_count,
                    "dispatch_command": dispatch_command,
                    "history_preparation": (
                        "frame_style_new_by_example"
                        if style_name is not None
                        else None
                    ),
                },
            )
        if capability == "writer.paragraph.set_bullet_character":
            paragraph_index = int(arguments.get("paragraph_index", 0))
            level_index = int(arguments.get("level_index", 0))
            character = self._bullet_character(
                arguments.get("bullet_character", "")
            )
            self._set_bullet_character(
                document,
                paragraph_index=paragraph_index,
                level_index=level_index,
                bullet_character=character,
                font_name=arguments.get("font_name"),
            )
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "paragraph_index": paragraph_index,
                    "level_index": level_index,
                    "requested_bullet_character": character,
                    "requested_codepoint": f"U+{ord(character):04X}",
                },
            )
        if capability in {
            "writer.form_field.dropdown_item.add",
            "writer.form_field.dropdown.item.add",
            "writer.form_field.dropdown_item.remove",
            "writer.form_field.dropdown.item.reorder",
        }:
            operation = arguments.get("operation")
            field = self._unique_form_field(document, ODF_FORMDROPDOWN)
            items = self._dropdown_form_field_items(field)
            if capability in {
                "writer.form_field.dropdown_item.add",
                "writer.form_field.dropdown.item.add",
            }:
                if operation != "add_dropdown_items":
                    raise ConnectorError("dropdown add operation is invalid")
                ordered_names = (
                    (
                        "item_1_text",
                        "item_2_text",
                        "item_3_text",
                        "item_4_text",
                    )
                    if capability == "writer.form_field.dropdown_item.add"
                    else (
                        "first_item_text",
                        "second_item_text",
                        "third_item_text",
                        "fourth_item_text",
                    )
                )
                added = [arguments.get(name) for name in ordered_names]
                if not all(isinstance(item, str) and item for item in added):
                    raise ConnectorError("dropdown items must be non-empty strings")
                items.extend(added)
                self._dropdown_selection_index = len(items) - 1
            elif capability == "writer.form_field.dropdown_item.remove":
                if operation == "remove_dropdown_item":
                    index = arguments.get("index")
                    if (
                        isinstance(index, bool)
                        or not isinstance(index, int)
                        or not 0 <= index < len(items)
                    ):
                        raise ConnectorError("dropdown removal index is invalid")
                    items.pop(index)
                    self._dropdown_selection_index = (
                        min(index, len(items) - 1) if items else None
                    )
                elif operation == "remove_all_remaining_dropdown_items":
                    index = arguments.get("starting_index")
                    if (
                        isinstance(index, bool)
                        or not isinstance(index, int)
                        or not 0 <= index < len(items)
                    ):
                        raise ConnectorError(
                            "dropdown remove-all starting index is invalid"
                        )
                    items.clear()
                    self._dropdown_selection_index = None
                else:
                    raise ConnectorError("dropdown removal operation is invalid")
            else:
                if operation == "move_dropdown_item_up":
                    index = arguments.get("item_index")
                    steps = arguments.get("steps")
                    if (
                        isinstance(index, bool)
                        or not isinstance(index, int)
                        or isinstance(steps, bool)
                        or not isinstance(steps, int)
                        or steps < 1
                        or not 0 <= index < len(items)
                    ):
                        raise ConnectorError("dropdown move-up arguments are invalid")
                    new_index = max(0, index - steps)
                elif operation == "move_dropdown_item_down":
                    steps = sum(
                        int(arguments.get(name, 0))
                        for name in (
                            "first_move_steps",
                            "second_move_steps",
                            "third_move_steps",
                        )
                    )
                    index = self._dropdown_selection_index
                    if index is None or steps < 1 or not 0 <= index < len(items):
                        raise ConnectorError(
                            "dropdown move-down requires contiguous selected-item history"
                        )
                    new_index = min(len(items) - 1, index + steps)
                else:
                    raise ConnectorError("dropdown reorder operation is invalid")
                item = items.pop(index)
                items.insert(new_index, item)
                self._dropdown_selection_index = new_index
            self._set_dropdown_form_field_items(field, items)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "operation": operation,
                    "item_count": len(items),
                    "selected_index": self._dropdown_selection_index,
                },
            )
        if capability in {
            "writer.list.customization.set_number_format",
            "writer.list.customization.increment_start_value",
            "writer.list.customization.set_character_style",
            "writer.list.customization.set_prefix",
            "writer.list.customization.set_suffix",
            "writer.list.customization.toggle_all_levels_same",
            "writer.list.customization.reset_to_defaults",
            "writer.list.position.increment_aligned_at",
            "writer.list.position.set_numbering_alignment",
            "writer.list.position.increment_at",
            "writer.list.position.increment_indent_at",
        }:
            paragraph = self._paragraph(document, 0)
            if capability == "writer.list.customization.reset_to_defaults":
                controller = document.getCurrentController()
                view_cursor = controller.getViewCursor()
                view_cursor.gotoRange(paragraph.getAnchor(), False)
                dispatcher = self._service(
                    "com.sun.star.frame.DispatchHelper"
                )
                dispatcher.executeDispatch(
                    controller.getFrame(),
                    ".uno:DefaultNumbering",
                    "",
                    0,
                    (),
                )
                details = {"reset": "paragraph_default_numbering_rules"}
            else:
                rules, level_index = self._ensure_numbering_rules(
                    document, paragraph
                )
                values = self._numbering_level_values(rules, level_index)
                updates: dict[str, Any] = {}
                if capability == "writer.list.customization.set_number_format":
                    number_format = arguments.get("number_format")
                    constant_name = PAGE_NUMBER_FORMATS.get(str(number_format))
                    if constant_name is None:
                        raise ConnectorError("list number format is unsupported")
                    updates["NumberingType"] = self._load_uno().getConstantByName(
                        "com.sun.star.style.NumberingType." + constant_name
                    )
                elif capability == "writer.list.customization.increment_start_value":
                    steps = arguments.get("step_count")
                    if (
                        isinstance(steps, bool)
                        or not isinstance(steps, int)
                        or steps < 1
                    ):
                        raise ConnectorError("list start step_count must be positive")
                    updates["StartWith"] = int(values["StartWith"]) + steps
                elif capability == "writer.list.customization.set_character_style":
                    character_style = arguments.get("character_style")
                    if not isinstance(character_style, str) or not character_style:
                        raise ConnectorError("list character style is invalid")
                    styles = document.StyleFamilies.getByName("CharacterStyles")
                    programmatic_name = None
                    for style_name in styles.getElementNames():
                        style = styles.getByName(style_name)
                        if character_style in {
                            str(style_name),
                            str(getattr(style, "DisplayName", style_name)),
                        }:
                            programmatic_name = str(style_name)
                            break
                    if programmatic_name is None:
                        raise ConnectorError(
                            "list character style does not exist"
                        )
                    updates["CharStyleName"] = programmatic_name
                elif capability == "writer.list.customization.set_prefix":
                    prefix = arguments.get("prefix")
                    if not isinstance(prefix, str):
                        raise ConnectorError("list prefix must be a string")
                    updates["Prefix"] = prefix
                    suffix = str(values.get("Suffix", ""))
                    updates["ListFormat"] = self._numbering_list_format(
                        values, level_index, prefix, suffix
                    )
                elif capability == "writer.list.customization.set_suffix":
                    suffix = arguments.get("suffix")
                    if not isinstance(suffix, str):
                        raise ConnectorError("list suffix must be a string")
                    updates["Suffix"] = suffix
                    prefix = str(values.get("Prefix", ""))
                    updates["ListFormat"] = self._numbering_list_format(
                        values, level_index, prefix, suffix
                    )
                elif capability == "writer.list.customization.toggle_all_levels_same":
                    getter = getattr(rules, "getPropertyValue", None)
                    if not callable(getter):
                        raise ConnectorError(
                            "numbering rules expose no continuous-numbering getter"
                        )
                    enabled = not bool(getter("IsContinuousNumbering"))
                    self._set_numbering_rules_property(
                        paragraph, rules, "IsContinuousNumbering", enabled
                    )
                    details = {
                        "level_index": level_index,
                        "is_continuous_numbering": enabled,
                    }
                else:
                    if capability == "writer.list.position.set_numbering_alignment":
                        alignment = arguments.get("alignment")
                        if alignment != "Centered":
                            raise ConnectorError(
                                "list numbering alignment must be Centered"
                            )
                        updates["Adjust"] = self._load_uno().getConstantByName(
                            "com.sun.star.text.HoriOrientation.CENTER"
                        )
                    else:
                        steps = arguments.get("step_count")
                        if (
                            isinstance(steps, bool)
                            or not isinstance(steps, int)
                            or steps < 1
                        ):
                            raise ConnectorError(
                                "list position step_count must be positive"
                            )
                        if int(values.get("PositionAndSpaceMode", -1)) != 1:
                            raise ConnectorError(
                                "list position requires LABEL_ALIGNMENT mode"
                            )
                        delta = steps * 10
                        if capability == "writer.list.position.increment_aligned_at":
                            updates["FirstLineIndent"] = (
                                int(values["FirstLineIndent"]) + delta
                            )
                        elif capability == "writer.list.position.increment_at":
                            updates["ListtabStopPosition"] = (
                                int(values["ListtabStopPosition"]) + delta
                            )
                        else:
                            updates["IndentAt"] = int(values["IndentAt"]) + delta
                            updates["FirstLineIndent"] = (
                                int(values["FirstLineIndent"]) - delta
                            )
                if updates:
                    self._set_numbering_level_properties(
                        paragraph, level_index, updates
                    )
                    paragraph.setPropertyValue("NumberingLevel", level_index)
                    details = {
                        "level_index": level_index,
                        "updated_properties": sorted(updates),
                    }
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, **details}
            )
        if capability == "writer.list.numbering_format.set":
            text_value = arguments.get("text")
            level_increase = arguments.get("level_increase")
            displayed_increase = arguments.get("displayed_sublevel_increase")
            numbering_format = arguments.get("numbering_format")
            if not isinstance(text_value, str):
                raise ConnectorError("list text must be a string")
            if numbering_format != "1, 2, 3, ...":
                raise ConnectorError("unsupported list numbering format")
            if any(
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 0
                for value in (level_increase, displayed_increase)
            ):
                raise ConnectorError("list level increases must be non-negative")
            cursor = document.Text.createTextCursor()
            cursor.gotoEnd(False)
            document.Text.insertString(cursor, text_value, False)
            paragraph_index = int(arguments.get("paragraph_index", 0))
            paragraph = self._paragraph(document, paragraph_index)
            controller = document.getCurrentController()
            view_cursor = controller.getViewCursor()
            view_cursor.gotoRange(paragraph.getAnchor(), False)
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                controller.getFrame(), ".uno:DefaultNumbering", "", 0, ()
            )
            self._process_events_to_idle()
            paragraph = self._paragraph(document, paragraph_index)
            base_level = int(paragraph.getPropertyValue("NumberingLevel"))
            for _ in range(level_increase):
                dispatcher.executeDispatch(
                    controller.getFrame(), ".uno:IncrementIndent", "", 0, ()
                )
            self._process_events_to_idle()
            paragraph = self._paragraph(document, paragraph_index)
            level_index = base_level + level_increase
            if level_index > 9:
                raise ConnectorError("numbering level exceeds Writer's ten levels")
            paragraph.setPropertyValue("NumberingLevel", level_index)
            level = self._numbering_level(
                paragraph.getPropertyValue("NumberingRules"), level_index
            )
            parent_numbering = next(
                item for item in level if item.Name == "ParentNumbering"
            )
            displayed_levels = min(
                level_index + 1,
                max(1, int(parent_numbering.Value)) + displayed_increase,
            )
            updates = {
                "NumberingType": self._load_uno().getConstantByName(
                    "com.sun.star.style.NumberingType.ARABIC"
                ),
                "ParentNumbering": displayed_levels,
            }
            if any(item.Name == "ListFormat" for item in level):
                first_level = level_index + 2 - displayed_levels
                updates["ListFormat"] = ".".join(
                    f"%{number}%"
                    for number in range(first_level, level_index + 2)
                ) + "."
            self._set_numbering_level_properties(
                paragraph,
                level_index,
                updates,
            )
            paragraph.setPropertyValue("NumberingLevel", level_index)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "paragraph_index": paragraph_index,
                    "level_index": level_index,
                    "displayed_sublevel_increase": displayed_increase,
                    "displayed_levels": displayed_levels,
                },
            )
        if capability == "writer.list.start_value.increase":
            numbering_format = arguments.get("numbering_format")
            increase = arguments.get("start_value_increase")
            if numbering_format != "1, 2, 3, ...":
                raise ConnectorError("unsupported list numbering format")
            if isinstance(increase, bool) or not isinstance(increase, int) or increase < 1:
                raise ConnectorError("start_value_increase must be positive")
            paragraph_index = int(arguments.get("paragraph_index", 0))
            paragraph = self._paragraph(document, paragraph_index)
            level_index = int(paragraph.getPropertyValue("NumberingLevel"))
            level = self._numbering_level(
                paragraph.getPropertyValue("NumberingRules"), level_index
            )
            start = next(item for item in level if item.Name == "StartWith")
            self._set_numbering_level_properties(
                paragraph,
                level_index,
                {
                    "NumberingType": self._load_uno().getConstantByName(
                        "com.sun.star.style.NumberingType.ARABIC"
                    ),
                    "StartWith": int(start.Value) + increase,
                },
            )
            paragraph.setPropertyValue("NumberingLevel", level_index)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "paragraph_index": paragraph_index,
                    "level_index": level_index,
                    "start_value_increase": increase,
                },
            )
        if capability in {
            "writer.table.set_cells",
            "writer.table.set_cells_with_tracking",
        }:
            table_index = int(arguments.get("table_index", -1))
            cells = arguments.get("cells")
            if table_index < 0:
                raise ConnectorError("table_index must be non-negative")
            if not isinstance(cells, Mapping) or not cells or not all(
                isinstance(name, str)
                and name
                and isinstance(value, str)
                for name, value in cells.items()
            ):
                raise ConnectorError(
                    "cells must be a non-empty string-to-string object"
                )
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if table_index >= len(names):
                raise ConnectorError(
                    f"table_index {table_index} does not exist"
                )
            table = tables.getByName(names[table_index])
            if capability == "writer.table.set_cells_with_tracking":
                document.RecordChanges = True
            resolved = {}
            for cell_name in cells:
                try:
                    resolved[cell_name] = table.getCellByName(cell_name)
                except Exception as error:
                    raise ConnectorError(
                        f"table cell does not exist: {cell_name}"
                    ) from error
            changes = []
            for cell_name, value in cells.items():
                cell = resolved[cell_name]
                old_value = str(cell.String)
                cell.String = value
                changes.append(
                    {
                        "cell": cell_name,
                        "old_value": old_value,
                        "new_value": value,
                    }
                )
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "table_index": table_index,
                    "changes": changes,
                },
            )
        if capability in {
            "writer.table.column.delete",
            "writer.table.column.insert",
            "writer.table.row.insert",
        }:
            table_index = arguments.get("table_index")
            target_cell = arguments.get("target_cell")
            if (
                isinstance(table_index, bool)
                or not isinstance(table_index, int)
                or table_index < 0
                or not isinstance(target_cell, str)
            ):
                raise ConnectorError("table structure command has an invalid target")
            match = re.fullmatch(r"([A-Z]+)([1-9][0-9]*)", target_cell)
            if match is None:
                raise ConnectorError("table structure target cell is invalid")
            column_index = 0
            for character in match.group(1):
                column_index = column_index * 26 + ord(character) - 64
            column_index -= 1
            row_index = int(match.group(2)) - 1
            table = self._table(document, table_index)
            if capability == "writer.table.column.delete":
                columns = table.getColumns()
                if column_index >= self._collection_count(columns):
                    raise ConnectorError("target table column does not exist")
                columns.removeByIndex(column_index, 1)
                operation = "delete_column"
            else:
                position = arguments.get("position")
                if position not in {"before", "after"}:
                    raise ConnectorError("table insertion position must be before or after")
                if capability == "writer.table.column.insert":
                    columns = table.getColumns()
                    if column_index >= self._collection_count(columns):
                        raise ConnectorError("target table column does not exist")
                    columns.insertByIndex(
                        column_index + (1 if position == "after" else 0), 1
                    )
                    operation = f"insert_column_{position}"
                else:
                    rows = table.getRows()
                    if row_index >= self._collection_count(rows):
                        raise ConnectorError("target table row does not exist")
                    rows.insertByIndex(
                        row_index + (1 if position == "after" else 0), 1
                    )
                    operation = f"insert_row_{position}"
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "operation": operation,
                    "table_index": table_index,
                    "target_cell": target_cell,
                },
            )
        if capability == "writer.table.style":
            table_index = arguments.get("table_index")
            style_name = arguments.get("style_name")
            if (
                isinstance(table_index, bool)
                or not isinstance(table_index, int)
                or table_index < 0
                or not isinstance(style_name, str)
                or not style_name
            ):
                raise ConnectorError("table style requires a table index and style name")
            table = self._table(document, table_index)
            setter = getattr(table, "setPropertyValue", None)
            if not callable(setter):
                raise ConnectorError("target table has no property interface")
            setter("TableTemplateName", style_name)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "table_index": table_index,
                    "style_name": style_name,
                },
            )
        if capability == "writer.table.insert":
            name = arguments.get("name")
            columns = arguments.get("column_count")
            rows = arguments.get("row_count")
            if not isinstance(name, str) or not name:
                raise ConnectorError("table name must be a non-empty string")
            if (
                isinstance(columns, bool)
                or not isinstance(columns, int)
                or columns < 1
                or isinstance(rows, bool)
                or not isinstance(rows, int)
                or rows < 1
            ):
                raise ConnectorError("table dimensions must be positive integers")
            table = document.createInstance("com.sun.star.text.TextTable")
            table.initialize(rows, columns)
            table.Name = name
            cursor = document.Text.createTextCursor()
            document.Text.insertTextContent(cursor, table, False)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "name": name,
                    "rows": rows,
                    "columns": columns,
                },
            )
        if capability == "writer.table.convert_selected_text":
            delimiter = arguments.get("delimiter")
            heading = arguments.get("first_row_as_heading")
            if not isinstance(delimiter, str) or len(delimiter) != 1:
                raise ConnectorError("text-to-table delimiter must be one character")
            if not isinstance(heading, bool):
                raise ConnectorError("first_row_as_heading must be boolean")
            source = str(document.Text.String).replace("\r\n", "\n").replace("\r", "\n")
            source_text = arguments.get("source_text")
            if source_text is not None and source != source_text:
                raise ConnectorError("document text differs from source-bound precondition")
            rows_data = [line.split(delimiter) for line in source.splitlines()]
            if not rows_data or not rows_data[0]:
                raise ConnectorError("document contains no convertible text")
            columns = len(rows_data[0])
            if columns < 1 or any(len(row) != columns for row in rows_data):
                raise ConnectorError("text-to-table input is not rectangular")
            undo_manager = document.getUndoManager()
            undo_manager.enterUndoContext("Convert Text to Table")
            try:
                document.Text.String = ""
                table = document.createInstance("com.sun.star.text.TextTable")
                table.initialize(len(rows_data), columns)
                table.RepeatHeadline = heading
                table.HeaderRowCount = 1 if heading else 0
                cursor = document.Text.createTextCursor()
                document.Text.insertTextContent(cursor, table, False)
                for row_index, row in enumerate(rows_data, start=1):
                    for column_index, value in enumerate(row):
                        number = column_index + 1
                        column_name = ""
                        while number:
                            number, remainder = divmod(number - 1, 26)
                            column_name = chr(65 + remainder) + column_name
                        name = f"{column_name}{row_index}"
                        table.getCellByName(name).String = value
            finally:
                undo_manager.leaveUndoContext()
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "rows": len(rows_data),
                    "columns": columns,
                    "first_row_as_heading": heading,
                },
            )
        if capability == "writer.table.split":
            row = arguments.get("row")
            heading_mode = arguments.get("heading_mode")
            modes = {"no_heading": 1, "copy_heading": 2, "custom_heading": 3}
            if isinstance(row, bool) or not isinstance(row, int) or row < 1:
                raise ConnectorError("table split row must be positive")
            if heading_mode not in modes:
                raise ConnectorError("unsupported table split heading mode")
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError("table split requires one unambiguous table")
            table = tables.getByName(names[0])
            target_cell = table.getCellByName(f"A{row + 1}")
            view_cursor = document.getCurrentController().getViewCursor()
            view_cursor.gotoRange(target_cell.getStart(), False)
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(),
                ".uno:SplitTable",
                "",
                0,
                self._dispatch_properties(Type=modes[heading_mode]),
            )
            self._process_events_to_idle()
            if len(document.getTextTables().getElementNames()) != 2:
                raise ConnectorError("LibreOffice did not split the table")
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "row": row,
                    "heading_mode": heading_mode,
                    "split_type": modes[heading_mode],
                },
            )
        if capability == "writer.table.sort_unique":
            direction = arguments.get("direction")
            if direction not in {None, "ascending", "descending"}:
                raise ConnectorError(
                    "direction must be either ascending or descending"
                )
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError(
                    "writer.table.sort_unique requires exactly one table"
                )
            table = tables.getByName(names[0])
            descriptor = list(table.createSortDescriptor())
            sort_fields_property = next(
                (item for item in descriptor if item.Name == "SortFields"),
                None,
            )
            if sort_fields_property is None:
                raise ConnectorError(
                    "Writer table sort descriptor has no SortFields property"
                )
            sort_fields = list(sort_fields_property.Value)
            if not sort_fields:
                raise ConnectorError(
                    "Writer table sort descriptor has no default sort field"
                )
            if direction is not None:
                sort_fields[0].IsAscending = direction == "ascending"
                sort_fields_property.Value = self._load_uno().Any(
                    "[]com.sun.star.table.TableSortField", tuple(sort_fields)
                )
            table.sort(tuple(descriptor))
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "table_name": names[0],
                    "direction": direction or "official_default",
                    "sort_field": int(sort_fields[0].Field),
                },
            )
        if capability == "writer.text.sort_source_records":
            source_text = arguments.get("source_text")
            direction = arguments.get("direction")
            comparison_type = arguments.get("comparison_type")
            separator = arguments.get("separator")
            if not isinstance(source_text, str) or not source_text:
                raise ConnectorError("source_text must be a non-empty string")
            if direction not in {"ascending", "descending"}:
                raise ConnectorError(
                    "direction must be either ascending or descending"
                )
            if comparison_type not in {"alphanumeric", "numerical"}:
                raise ConnectorError(
                    "comparison_type must be alphanumeric or numerical"
                )
            if not isinstance(separator, str) or len(separator) != 1:
                raise ConnectorError("separator must be one character")
            text = document.Text
            text.String = ""
            insert_cursor = text.createTextCursor()
            records = source_text.split("\n")
            paragraph_break = self._load_uno().getConstantByName(
                "com.sun.star.text.ControlCharacter.PARAGRAPH_BREAK"
            )
            for index, record in enumerate(records):
                text.insertString(insert_cursor, record, False)
                if index + 1 < len(records):
                    text.insertControlCharacter(
                        insert_cursor, paragraph_break, False
                    )
            cursor = text.createTextCursor()
            cursor.gotoStart(False)
            cursor.gotoEnd(True)
            descriptor = list(cursor.createSortDescriptor())
            by_name = {item.Name: item for item in descriptor}
            sort_fields_property = by_name.get("SortFields")
            delimiter_property = by_name.get("Delimiter")
            columns_property = by_name.get("IsSortColumns")
            table_property = by_name.get("IsSortInTable")
            if (
                sort_fields_property is None
                or delimiter_property is None
                or columns_property is None
                or table_property is None
            ):
                raise ConnectorError(
                    "Writer text SortDescriptor2 is incomplete; properties="
                    + ",".join(sorted(by_name))
                )
            sort_fields = list(sort_fields_property.Value)
            if not sort_fields:
                raise ConnectorError(
                    "Writer text sort descriptor has no default sort field"
                )
            sort_fields[0].IsAscending = direction == "ascending"
            sort_fields[0].FieldType = self._load_uno().Enum(
                "com.sun.star.table.TableSortFieldType",
                "NUMERIC" if comparison_type == "numerical" else "ALPHANUMERIC",
            )
            sort_fields_property.Value = self._load_uno().Any(
                "[]com.sun.star.table.TableSortField", tuple(sort_fields)
            )
            delimiter_property.Value = self._load_uno().Any("char", separator)
            columns_property.Value = False
            table_property.Value = False
            cursor.sort(tuple(descriptor))
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "direction": direction,
                    "comparison_type": comparison_type,
                    "separator": separator,
                    "sort_field": int(sort_fields[0].Field),
                },
            )
        if capability == "writer.table.import_visible_calc_used_range":
            source_asset = arguments.get("source_asset")
            if not isinstance(source_asset, str) or not source_asset:
                raise ConnectorError("source_asset must be a non-empty string")
            source_path = self._official_uitest_asset(source_asset)
            hidden = self._load_uno().createUnoStruct(
                "com.sun.star.beans.PropertyValue"
            )
            hidden.Name = "Hidden"
            hidden.Value = True
            calc = self.desktop.loadComponentFromURL(
                self._load_uno().systemPathToFileUrl(str(source_path)),
                "_blank",
                0,
                (hidden,),
            )
            if calc is None:
                raise ConnectorError("LibreOffice could not open source spreadsheet")
            try:
                sheet = calc.getSheets().getByIndex(0)
                used = sheet.createCursor()
                used.gotoEndOfUsedArea(True)
                address = used.getRangeAddress()
                visible_rows: list[list[str]] = []
                sheet_rows = sheet.getRows()
                for row_index in range(address.StartRow, address.EndRow + 1):
                    row = sheet_rows.getByIndex(row_index)
                    if not bool(row.getPropertyValue("IsVisible")):
                        continue
                    visible_rows.append(
                        [
                            str(sheet.getCellByPosition(column_index, row_index).String)
                            for column_index in range(
                                address.StartColumn, address.EndColumn + 1
                            )
                        ]
                    )
            finally:
                close = getattr(calc, "close", None)
                if callable(close):
                    close(True)
                else:
                    calc.dispose()
            if not visible_rows or not visible_rows[0]:
                raise ConnectorError("source spreadsheet used range is empty")
            width = len(visible_rows[0])
            if any(len(row) != width for row in visible_rows):
                raise ConnectorError("source spreadsheet range is not rectangular")
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError(
                    "visible-range import requires exactly one destination table"
                )
            table = tables.getByName(names[0])
            target_rows = table.getRows()
            target_columns = table.getColumns()
            current_rows = self._collection_count(target_rows)
            current_columns = self._collection_count(target_columns)
            if current_rows < len(visible_rows):
                target_rows.insertByIndex(current_rows, len(visible_rows) - current_rows)
            elif current_rows > len(visible_rows):
                target_rows.removeByIndex(len(visible_rows), current_rows - len(visible_rows))
            if current_columns < width:
                target_columns.insertByIndex(current_columns, width - current_columns)
            elif current_columns > width:
                target_columns.removeByIndex(width, current_columns - width)
            for row_index, row in enumerate(visible_rows, start=1):
                for column_index, value in enumerate(row):
                    number = column_index + 1
                    column_name = ""
                    while number:
                        number, remainder = divmod(number - 1, 26)
                        column_name = chr(65 + remainder) + column_name
                    table.getCellByName(f"{column_name}{row_index}").String = value
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "source_asset": source_asset,
                    "visible_rows": len(visible_rows),
                    "columns": width,
                },
            )
        if capability == "writer.dde.paste_source_cells":
            cells = arguments.get("cells")
            source_range = arguments.get("source_range")
            selected_format = arguments.get("selected_format")
            destination_scope = arguments.get("destination_scope", "document")
            if not isinstance(cells, Mapping) or not cells or not all(
                isinstance(name, str)
                and name
                and isinstance(value, str)
                for name, value in cells.items()
            ):
                raise ConnectorError(
                    "DDE cells must be a non-empty string-to-string object"
                )
            if not isinstance(source_range, str) or not source_range:
                raise ConnectorError("DDE source_range must be a non-empty string")
            if selected_format != 59:
                raise ConnectorError("DDE paste requires SelectedFormat 59")
            if destination_scope not in {"document", "footnote"}:
                raise ConnectorError(
                    "DDE destination_scope must be document or footnote"
                )
            calc = self.desktop.loadComponentFromURL(
                "private:factory/scalc", "_blank", 0, ()
            )
            if calc is None:
                raise ConnectorError("LibreOffice could not create Calc DDE source")
            try:
                sheet = calc.getSheets().getByIndex(0)
                for cell_name, value in cells.items():
                    sheet.getCellRangeByName(cell_name).String = value
                selection = sheet.getCellRangeByName(source_range)
                calc.getCurrentController().select(selection)
                dispatcher = self._service("com.sun.star.frame.DispatchHelper")
                dispatcher.executeDispatch(
                    calc.getCurrentController().getFrame(), ".uno:Copy", "", 0, ()
                )
                self._process_events_to_idle()
                if destination_scope == "footnote":
                    dispatcher.executeDispatch(
                        document.getCurrentController().getFrame(),
                        ".uno:InsertFootnote",
                        "",
                        0,
                        (),
                    )
                    self._process_events_to_idle()
                format_property = self._load_uno().createUnoStruct(
                    "com.sun.star.beans.PropertyValue"
                )
                format_property.Name = "SelectedFormat"
                format_property.Value = selected_format
                dispatcher.executeDispatch(
                    document.getCurrentController().getFrame(),
                    ".uno:ClipboardFormatItems",
                    "",
                    0,
                    (format_property,),
                )
                self._process_events_to_idle()
            except Exception:
                self._close_document(calc)
                raise
            self._dde_source_documents.append(calc)
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "source_range": source_range,
                    "source_cell_count": len(cells),
                    "selected_format": selected_format,
                    "destination_scope": destination_scope,
                },
            )
        if capability == "writer.dde.update_source_cells":
            cells = arguments.get("cells")
            if not isinstance(cells, Mapping) or not cells or not all(
                isinstance(name, str)
                and name
                and isinstance(value, str)
                for name, value in cells.items()
            ):
                raise ConnectorError(
                    "DDE update cells must be a non-empty string-to-string object"
                )
            if len(self._dde_source_documents) != 1:
                raise ConnectorError(
                    "DDE update requires one history-replayed source document"
                )
            calc = self._dde_source_documents[0]
            sheet = calc.getSheets().getByIndex(0)
            for cell_name, value in cells.items():
                sheet.getCellRangeByName(cell_name).String = value
            self._process_events_to_idle()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(),
                ".uno:UpdateAllLinks",
                "",
                0,
                (),
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "updated_source_cells": sorted(cells),
                },
            )
        if capability == "writer.dde.materialize_unique_table":
            path = self._seed_artifact_path
            if path is None or not zipfile.is_zipfile(path):
                raise ConnectorError(
                    "DDE materialization requires an ODT seed artifact"
                )
            office_dde_source = (
                "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}dde-source"
            )
            with zipfile.ZipFile(path) as package:
                root = ET.fromstring(package.read("content.xml"))
            if sum(element.tag == office_dde_source for element in root.iter()) != 1:
                raise ConnectorError(
                    "DDE materialization requires exactly one linked table"
                )
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError(
                    "DDE materialization requires exactly one Writer table"
                )
            linked_table = tables.getByName(names[0])
            rows = self._collection_count(linked_table.getRows())
            columns = self._collection_count(linked_table.getColumns())
            values: dict[str, str] = {}
            for row_index in range(1, rows + 1):
                for column_index in range(columns):
                    number = column_index + 1
                    column_name = ""
                    while number:
                        number, remainder = divmod(number - 1, 26)
                        column_name = chr(65 + remainder) + column_name
                    cell_name = f"{column_name}{row_index}"
                    values[cell_name] = str(
                        linked_table.getCellByName(cell_name).String
                    )
            text = document.Text
            materialized = document.createInstance("com.sun.star.text.TextTable")
            materialized.initialize(rows, columns)
            text.insertTextContent(text.End, materialized, False)
            for cell_name, value in values.items():
                materialized.getCellByName(cell_name).String = value
            text.removeTextContent(linked_table)
            self._process_events_to_idle()
            if self._operation_bundle is None:
                self._operation_bundle = tempfile.TemporaryDirectory(
                    prefix="gui-cli-dde-materialize-"
                )
            verification_path = (
                Path(self._operation_bundle.name) / "materialized.odt"
            )
            self.export_artifact(verification_path)
            with zipfile.ZipFile(verification_path) as package:
                persisted_root = ET.fromstring(package.read("content.xml"))
            persisted_dde_sources = sum(
                item.tag == office_dde_source for item in persisted_root.iter()
            )
            if persisted_dde_sources != 0:
                raise ConnectorError(
                    "materialized Writer table still contains a DDE source"
                )
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "rows": rows,
                    "columns": columns,
                    "cells_materialized": len(values),
                    "position_residual": "dde_anchor_not_exposed_as_text_range",
                    "persisted_dde_source_count": persisted_dde_sources,
                },
            )
        if capability == "writer.table.background.set_all_cells":
            raw_color = arguments.get("hex_rgb")
            table_index = arguments.get("table_index")
            if not isinstance(raw_color, str) or re.fullmatch(
                r"[0-9A-Fa-f]{6}", raw_color
            ) is None:
                raise ConnectorError("table background must be six hexadecimal digits")
            if table_index != 0:
                raise ConnectorError("all-cell background requires source table 0")
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError("all-cell background requires one table")
            table = tables.getByName(names[0])
            rows = self._collection_count(table.getRows())
            columns = self._collection_count(table.getColumns())
            color = int(raw_color, 16)
            for row_index in range(1, rows + 1):
                for column_index in range(columns):
                    number = column_index + 1
                    column_name = ""
                    while number:
                        number, remainder = divmod(number - 1, 26)
                        column_name = chr(65 + remainder) + column_name
                    table.getCellByName(f"{column_name}{row_index}").BackColor = color
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "cells_updated": rows * columns},
            )
        if capability == "writer.paragraph.settings.apply":
            match = re.fullmatch(
                r"Level ([1-9]|10)", str(arguments.get("outline_level"))
            )
            requested_style = arguments.get("numbering_style")
            increment = arguments.get("restart_increment_count")
            if (
                match is None
                or not isinstance(requested_style, str)
                or not requested_style
                or arguments.get("restart_enabled") is not True
                or isinstance(increment, bool)
                or not isinstance(increment, int)
                or increment < 1
            ):
                raise ConnectorError("paragraph outline-numbering arguments are invalid")
            paragraph = self._paragraph(document, 0)
            numbering_styles = document.StyleFamilies.getByName(
                "NumberingStyles"
            )
            programmatic_name = None
            for candidate_name in numbering_styles.getElementNames():
                candidate = numbering_styles.getByName(candidate_name)
                if requested_style in {
                    str(candidate_name),
                    NUMBERING_STYLE_DISPLAY_NAMES.get(
                        str(candidate_name), str(candidate_name)
                    ),
                    str(getattr(candidate, "DisplayName", candidate_name)),
                }:
                    programmatic_name = str(candidate_name)
                    break
            if programmatic_name is None:
                raise ConnectorError("paragraph numbering style does not exist")
            setter = getattr(paragraph, "setPropertyValue", None)
            getter = getattr(paragraph, "getPropertyValue", None)
            if not callable(setter) or not callable(getter):
                raise ConnectorError("paragraph has no property interface")
            setter("OutlineLevel", int(match.group(1)))
            setter("NumberingStyleName", programmatic_name)
            setter("ParaIsNumberingRestart", True)
            setter(
                "NumberingStartValue",
                max(1, int(getter("NumberingStartValue"))) + increment,
            )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "outline_level": int(match.group(1)),
                    "numbering_style": programmatic_name,
                },
            )
        if capability == "writer.columns.apply_settings":
            count = arguments.get("count")
            spacing = arguments.get("spacing")
            if (
                isinstance(count, bool)
                or not isinstance(count, int)
                or count < 1
                or isinstance(spacing, bool)
                or not isinstance(spacing, (int, float))
                or spacing < 0
                or arguments.get("unit") != "Centimeter"
                or arguments.get("enabled") is not False
            ):
                raise ConnectorError("page-column settings are invalid")
            view_cursor = document.getCurrentController().getViewCursor()
            page_style_name = str(view_cursor.PageStyleName)
            page_styles = document.StyleFamilies.getByName("PageStyles")
            style = page_styles.getByName(page_style_name)
            columns = style.TextColumns
            columns.setColumnCount(count)
            descriptors = list(columns.getColumns())
            reference = int(columns.getReferenceValue())
            printable_width = (
                int(style.Width) - int(style.LeftMargin) - int(style.RightMargin)
            )
            gap = int(round(float(spacing) * 1000 * reference / printable_width))
            if count > 1:
                left_half = gap // 2
                right_half = gap - left_half
                for index in range(count - 1):
                    descriptors[index].RightMargin = right_half
                    descriptors[index + 1].LeftMargin = left_half
            uno = self._load_uno()
            uno.invoke(
                columns,
                "setColumns",
                (
                    uno.Any(
                        "[]com.sun.star.text.TextColumn",
                        tuple(descriptors),
                    ),
                ),
            )
            style.TextColumns = columns
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "page_style": page_style_name,
                    "column_count": count,
                },
            )
        if capability == "writer.table.background.configure":
            table_target = arguments.get("table")
            components = [arguments.get(name) for name in ("red", "green", "blue")]
            if table_target != "current_table" or any(
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 0 <= value <= 255
                for value in components
            ):
                raise ConnectorError("table background RGB arguments are invalid")
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError("current-table background requires one table")
            table = tables.getByName(names[0])
            rows = self._collection_count(table.getRows())
            columns = self._collection_count(table.getColumns())
            color = (components[0] << 16) | (components[1] << 8) | components[2]
            for row_index in range(1, rows + 1):
                for column_index in range(columns):
                    number = column_index + 1
                    column_name = ""
                    while number:
                        number, remainder = divmod(number - 1, 26)
                        column_name = chr(65 + remainder) + column_name
                    table.getCellByName(f"{column_name}{row_index}").BackColor = color
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "color": color,
                    "cells_updated": rows * columns,
                },
            )
        if capability == "writer.table.properties.configure":
            table_target = arguments.get("table")
            properties = arguments.get("properties")
            expected_keys = {
                "name",
                "alignment",
                "width_cm",
                "left_spacing_cm",
                "right_spacing_cm",
                "above_spacing_cm",
                "below_spacing_cm",
                "text_direction",
            }
            if (
                table_target != "current_table"
                or not isinstance(properties, Mapping)
                or set(properties) != expected_keys
                or properties.get("alignment") != "free"
                or properties.get("text_direction") != "Left-to-right (LTR)"
            ):
                raise ConnectorError("table general properties are invalid")
            name = properties.get("name")
            measurements = [
                properties.get(key)
                for key in (
                    "width_cm",
                    "left_spacing_cm",
                    "right_spacing_cm",
                    "above_spacing_cm",
                    "below_spacing_cm",
                )
            ]
            if (
                not isinstance(name, str)
                or not name
                or any(
                    isinstance(value, bool) or not isinstance(value, (int, float))
                    or value < 0
                    for value in measurements
                )
            ):
                raise ConnectorError("table name or measurements are invalid")
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError("current-table properties require one table")
            table = tables.getByName(names[0])
            set_name = getattr(table, "setName", None)
            if not callable(set_name):
                raise ConnectorError("text table has no XNamed setter")
            set_name(name)
            setter = getattr(table, "setPropertyValue", None)
            if not callable(setter):
                raise ConnectorError("text table has no property setter")
            uno = self._load_uno()
            setter(
                "HoriOrient",
                uno.getConstantByName("com.sun.star.text.HoriOrientation.NONE"),
            )
            for property_name, value in zip(
                ("Width", "LeftMargin", "RightMargin", "TopMargin", "BottomMargin"),
                measurements,
            ):
                setter(property_name, int(round(float(value) * 1000)))
            setter("WritingMode", 0)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "table_name": name},
            )
        if capability == "writer.table.text_flow.configure":
            properties = arguments.get("properties")
            if arguments.get("table") != "current_table" or not isinstance(
                properties, Mapping
            ):
                raise ConnectorError("table text-flow arguments are invalid")
            required = {
                "break_enabled",
                "break_type",
                "break_position",
                "keep_with_next",
                "repeat_heading",
                "text_orientation",
                "vertical_alignment",
            }
            if set(properties) != required:
                raise ConnectorError("table text-flow properties are incomplete")
            if (
                properties["break_enabled"] is not True
                or properties["break_type"] != "column"
                or properties["break_position"] != "after"
                or not isinstance(properties["keep_with_next"], bool)
                or not isinstance(properties["repeat_heading"], bool)
                or properties["text_orientation"]
                != "Vertical (bottom to top)"
                or properties["vertical_alignment"] != "Bottom"
            ):
                raise ConnectorError("table text-flow property value is invalid")
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError("table text-flow requires one table")
            table = tables.getByName(names[0])
            setter = getattr(table, "setPropertyValue", None)
            if not callable(setter):
                raise ConnectorError("text table has no property setter")
            uno = self._load_uno()
            setter(
                "BreakType",
                uno.Enum("com.sun.star.style.BreakType", "COLUMN_AFTER"),
            )
            setter("KeepTogether", properties["keep_with_next"])
            setter("RepeatHeadline", properties["repeat_heading"])
            writing_mode = uno.getConstantByName(
                "com.sun.star.text.WritingMode2.BT_LR"
            )
            vertical = uno.getConstantByName(
                "com.sun.star.text.VertOrientation.BOTTOM"
            )
            for cell_name in table.getCellNames():
                cell = table.getCellByName(cell_name)
                cell.WritingMode = writing_mode
                cell.VertOrient = vertical
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "table_name": names[0],
                    "cells_updated": len(table.getCellNames()),
                },
            )
        if capability == "writer.table.borders.configure":
            if arguments.get("table") != "current_table":
                raise ConnectorError("table border options require current_table")
            options = arguments.get("options")
            if (
                not isinstance(options, list)
                or "merge_adjacent_line_styles" not in options
                or not all(isinstance(value, str) for value in options)
            ):
                raise ConnectorError("table border options are invalid")
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError("table border options require one table")
            table = tables.getByName(names[0])
            getter = getattr(table, "getPropertyValue", None)
            setter = getattr(table, "setPropertyValue", None)
            if not callable(getter) or not callable(setter):
                raise ConnectorError("text table has no border property interface")
            value = not bool(getter("CollapsingBorders"))
            setter("CollapsingBorders", value)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "collapsing_borders": value,
                    "ui_only_options": [
                        item for item in options if item != "merge_adjacent_line_styles"
                    ],
                },
            )
        if capability == "writer.table.delete_row":
            row = arguments.get("row")
            table_index = arguments.get("table_index")
            if row != "first" or table_index != 0:
                raise ConnectorError("table-row deletion requires source target table 0/first")
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if table_index >= len(names):
                raise ConnectorError("source table target does not exist")
            table = tables.getByName(names[table_index])
            cell = table.getCellByName("A1")
            view_cursor = document.getCurrentController().getViewCursor()
            view_cursor.gotoRange(cell.getStart(), False)
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            frame = document.getCurrentController().getFrame()
            for command in (".uno:DeleteRows", ".uno:AcceptAllTrackedChanges"):
                dispatcher.executeDispatch(frame, command, "", 0, ())
                self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "table_index": table_index,
                    "row": row,
                    "remaining_rows": self._collection_count(table.getRows()),
                },
            )
        if capability == "writer.table.column.modify":
            insert_count = arguments.get("insert_count")
            delete_count = arguments.get("delete_count")
            table_index = arguments.get("table_index")
            if insert_count != 1 or delete_count != 1 or table_index != 0:
                raise ConnectorError("tracked-column sequence requires 1/1 on table 0")
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if table_index >= len(names):
                raise ConnectorError("tracked-column table target does not exist")
            table = tables.getByName(names[table_index])
            view_cursor = document.getCurrentController().getViewCursor()
            view_cursor.gotoRange(table.getCellByName("A1").getStart(), False)
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            frame = document.getCurrentController().getFrame()
            for command in (".uno:InsertColumnsAfter", ".uno:DeleteColumns"):
                dispatcher.executeDispatch(frame, command, "", 0, ())
                self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "table_index": table_index,
                    "columns": self._collection_count(table.getColumns()),
                },
            )
        if capability == "writer.table.paste_spreadsheet_selection":
            cells = arguments.get("cells")
            if not isinstance(cells, list) or not cells:
                raise ConnectorError("spreadsheet cells must be a non-empty list")
            parsed = []
            for item in cells:
                if not isinstance(item, Mapping):
                    raise ConnectorError("spreadsheet cell entry must be an object")
                address = item.get("cell")
                value = item.get("value")
                match = re.fullmatch(r"([A-Z]+)([1-9][0-9]*)", str(address))
                if match is None or not isinstance(value, str):
                    raise ConnectorError("spreadsheet cell address/value is invalid")
                column = 0
                for character in match.group(1):
                    column = column * 26 + ord(character) - 64
                parsed.append((str(address), int(match.group(2)), column, value))
            rows = max(item[1] for item in parsed)
            columns = max(item[2] for item in parsed)
            table = document.createInstance("com.sun.star.text.TextTable")
            table.initialize(rows, columns)
            cursor = document.Text.createTextCursor()
            document.Text.insertTextContent(cursor, table, False)
            for address, _row, _column, value in parsed:
                table.getCellByName(address).String = value
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, "rows": rows, "columns": columns}
            )
        if capability in {
            "writer.selection.select_previous_word",
            "writer.selection.extend_to_paragraph_start",
            "writer.selection.select_text_range",
            "writer.document.prepare_text_selection",
            "writer.paragraph.insert_text",
            "writer.character.insert_special_space",
        }:
            controller = document.getCurrentController()
            if capability == "writer.selection.select_previous_word":
                count = arguments.get("count")
                if (
                    isinstance(count, bool)
                    or not isinstance(count, int)
                    or count < 1
                ):
                    raise ConnectorError("caret move count must be positive")
                dispatcher = self._service(
                    "com.sun.star.frame.DispatchHelper"
                )
                for _ in range(count):
                    dispatcher.executeDispatch(
                        controller.getFrame(), ".uno:GoRight", "", 0, ()
                    )
                dispatcher.executeDispatch(
                    controller.getFrame(), ".uno:WordLeftSel", "", 0, ()
                )
                details = {"caret_moves": count, "selection": "previous_word"}
            elif capability == "writer.selection.extend_to_paragraph_start":
                dispatcher = self._service(
                    "com.sun.star.frame.DispatchHelper"
                )
                dispatcher.executeDispatch(
                    controller.getFrame(), ".uno:StartOfParaSel", "", 0, ()
                )
                details = {"selection": "paragraph_start"}
            elif capability == "writer.paragraph.insert_text":
                value = arguments.get("text")
                if not isinstance(value, str):
                    raise ConnectorError("inserted paragraph text must be a string")
                cursor = controller.getViewCursor()
                cursor.getText().insertString(cursor, value, False)
                self._document_text_mutated = True
                details = {"inserted_text_length": len(value)}
            else:
                if capability == "writer.document.prepare_text_selection":
                    value = arguments.get("text")
                    if not isinstance(value, str):
                        raise ConnectorError("prepared text must be a string")
                    view_cursor = controller.getViewCursor()
                    view_cursor.getText().insertString(
                        view_cursor, value, False
                    )
                    self._document_text_mutated = True
                    start = arguments.get("start_position")
                    end = arguments.get("end_position")
                else:
                    start = arguments.get(
                        "start_position",
                        arguments.get("start_offset"),
                    )
                    end = arguments.get(
                        "end_position",
                        arguments.get("end_offset"),
                    )
                if (
                    isinstance(start, bool)
                    or not isinstance(start, int)
                    or isinstance(end, bool)
                    or not isinstance(end, int)
                    or start < 0
                    or end <= start
                    or end > len(str(document.Text.String))
                ):
                    raise ConnectorError("text selection offsets are invalid")
                cursor = document.Text.createTextCursor()
                cursor.gotoStart(False)
                if start and not cursor.goRight(start, False):
                    raise ConnectorError("selection start offset is unreachable")
                if not cursor.goRight(end - start, True):
                    raise ConnectorError("selection end offset is unreachable")
                if capability == "writer.character.insert_special_space":
                    if end - start != 1:
                        raise ConnectorError(
                            "special-space replacement requires one character"
                        )
                    cursor.String = "\u00a0"
                    self._document_text_mutated = True
                    controller.select(cursor.getEnd())
                    details = {"replacement": "non_breaking_space"}
                else:
                    controller.select(cursor)
                    details = {"selection_start": start, "selection_end": end}
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute", True, {"capability": capability, **details}
            )
        if capability == "writer.reference.insert":
            if arguments.get("reference_type") != "Set Reference":
                raise ConnectorError("reference type must be Set Reference")
            name = arguments.get("name")
            if not isinstance(name, str) or not name:
                raise ConnectorError("reference name must be non-empty")
            marks = document.ReferenceMarks
            if marks.hasByName(name):
                raise ConnectorError(f"reference mark already exists: {name}")
            mark = document.createInstance("com.sun.star.text.ReferenceMark")
            mark.Name = name
            cursor = document.getCurrentController().getViewCursor()
            cursor.getText().insertTextContent(cursor, mark, False)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "reference_name": name},
            )
        if capability in {
            "writer.find_bar.find_all",
            "writer.find_bar.find_next",
            "writer.find_bar.find_previous",
            "writer.find.next",
        }:
            operation = arguments.get("operation")
            state = dict(
                self._find_state
                if self._find_state is not None
                else {
                    "query": "",
                    "match_case": False,
                    "match_diacritics": False,
                }
            )
            if capability == "writer.find.next":
                query = arguments.get("text")
                if not isinstance(query, str) or not query:
                    raise ConnectorError("find text must be non-empty")
                state["query"] = query
            elif "query" in arguments:
                query = arguments.get("query")
                if not isinstance(query, str) or not query:
                    raise ConnectorError("find query must be non-empty")
                state["query"] = query
            if operation == "find_all_with_match_case":
                state["match_case"] = True
            elif operation == "find_all_with_match_diacritics":
                state["match_diacritics"] = True
            elif operation not in {"find_all", "find_next", "find_previous"}:
                raise ConnectorError("find operation is invalid")
            if not state["query"]:
                raise ConnectorError("find operation has no query state")
            descriptor = document.createSearchDescriptor()
            descriptor.SearchString = state["query"]
            descriptor.SearchCaseSensitive = bool(state["match_case"])
            if hasattr(descriptor, "SearchDiacritics"):
                descriptor.SearchDiacritics = bool(state["match_diacritics"])
            matches = document.findAll(descriptor)
            count = self._collection_count(matches)
            controller = document.getCurrentController()
            if count == 0:
                view_cursor = controller.getViewCursor()
                collapse = getattr(view_cursor, "collapseToEnd", None)
                if callable(collapse):
                    collapse()
            elif operation.startswith("find_all"):
                controller.select(matches)
            elif operation == "find_previous":
                controller.select(matches.getByIndex(count - 1))
            else:
                controller.select(matches.getByIndex(0))
            self._process_events_to_idle()
            self._find_state = state
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "operation": operation,
                    "query": state["query"],
                    "match_case": state["match_case"],
                    "match_diacritics": state["match_diacritics"],
                    "match_count": count,
                },
            )
        if capability == "writer.find_replace.replace_all":
            search_term = arguments.get("search_term")
            replacement_term = arguments.get("replacement_term")
            similarity_enabled = arguments.get("similarity_enabled")
            regular_expression_enabled = arguments.get(
                "regular_expression_enabled"
            )
            case_sensitive = arguments.get("case_sensitive")
            if not isinstance(search_term, str) or not search_term:
                raise ConnectorError("search_term must be a non-empty string")
            if not isinstance(replacement_term, str):
                raise ConnectorError("replacement_term must be a string")
            if not isinstance(similarity_enabled, bool):
                raise ConnectorError("similarity_enabled must be boolean")
            if not isinstance(regular_expression_enabled, bool):
                raise ConnectorError(
                    "regular_expression_enabled must be boolean"
                )
            if not isinstance(case_sensitive, bool):
                raise ConnectorError("case_sensitive must be boolean")
            descriptor = document.createReplaceDescriptor()
            descriptor.SearchString = search_term
            descriptor.ReplaceString = replacement_term
            descriptor.SearchSimilarity = similarity_enabled
            descriptor.SearchRegularExpression = regular_expression_enabled
            descriptor.SearchCaseSensitive = case_sensitive
            include_diacritics = arguments.get("include_diacritics", True)
            if not isinstance(include_diacritics, bool):
                raise ConnectorError("include_diacritics must be boolean")
            if hasattr(descriptor, "SearchDiacritics"):
                descriptor.SearchDiacritics = include_diacritics
            replaced_count = int(document.replaceAll(descriptor))
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "search_term": search_term,
                    "replacement_term": replacement_term,
                    "similarity_enabled": similarity_enabled,
                    "regular_expression_enabled": regular_expression_enabled,
                    "case_sensitive": case_sensitive,
                    "replaced_count": replaced_count,
                },
            )
        if capability == "writer.document.insert_text":
            value = arguments.get("text")
            if not isinstance(value, str):
                raise ConnectorError("text must be a string")
            text = document.Text
            cursor = text.createTextCursor()
            cursor.gotoEnd(False)
            text.insertString(cursor, value, False)
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "inserted_length": len(value)},
            )
        if capability in {
            "writer.page_number.insert",
            "writer.page_numbering.configure",
        }:
            request = dict(arguments)
            request.setdefault("position", "Bottom of page (Footer)")
            request.setdefault("mirror_on_even_pages", True)
            request.setdefault("include_page_total", False)
            request.setdefault("include_page_range_total", False)
            request.setdefault("fit_into_existing_margins", False)
            request.setdefault("number_format", "1, 2, 3, ...")
            details = self._insert_page_number_field(document, request)
            details["capability"] = capability
            return ConnectorRecord("execute", True, details)
        if capability == "writer.page_style.set_numbering_format":
            return ConnectorRecord(
                "execute",
                True,
                self._set_page_numbering_format(document, arguments),
            )
        if capability == "writer.text_field.insert":
            value = arguments.get("text")
            if not isinstance(value, str):
                raise ConnectorError("input field text must be a string")
            field = document.createInstance(
                "com.sun.star.text.TextField.Input"
            )
            field.Content = value
            text = document.Text
            cursor = text.createTextCursor()
            cursor.gotoEnd(False)
            text.insertTextContent(cursor, field, False)
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "service": "com.sun.star.text.TextField.Input",
                },
            )
        if capability == "writer.field.set_variable.insert":
            name = arguments.get("name")
            value = arguments.get("value")
            if not isinstance(name, str) or not name:
                raise ConnectorError("Set variable name must be a non-empty string")
            if not isinstance(value, str):
                raise ConnectorError("Set variable value must be a string")
            master = document.createInstance(
                "com.sun.star.text.FieldMaster.SetExpression"
            )
            master.Name = name
            master.SubType = self._load_uno().getConstantByName(
                "com.sun.star.text.SetVariableType.VAR"
            )
            field = document.createInstance(
                "com.sun.star.text.TextField.SetExpression"
            )
            field.SubType = master.SubType
            field.Content = value
            field.attachTextFieldMaster(master)
            cursor = document.Text.createTextCursor()
            cursor.gotoEnd(False)
            document.Text.insertTextContent(cursor, field, False)
            document.TextFields.refresh()
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "name": name,
                    "value": value,
                },
            )
        if capability == "writer.field.statistics.page_count.insert":
            field = document.createInstance(
                "com.sun.star.text.TextField.PageCount"
            )
            field.NumberingType = self._load_uno().getConstantByName(
                "com.sun.star.style.NumberingType.PAGE_DESCRIPTOR"
            )
            cursor = document.Text.createTextCursor()
            cursor.gotoEnd(False)
            document.Text.insertTextContent(cursor, field, False)
            document.TextFields.refresh()
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "field_service": "com.sun.star.text.TextField.PageCount",
                },
            )
        if capability == "writer.bibliography.entry_field.insert":
            identifier = arguments.get("identifier")
            position = arguments.get("position")
            type_description = arguments.get("type_description")
            if not isinstance(identifier, str) or not identifier:
                raise ConnectorError("bibliography identifier must be non-empty")
            if position != 16 or type_description != "WWW document":
                raise ConnectorError("bibliography type must be source-bound WWW")
            controller = document.getCurrentController()
            view_cursor = controller.getViewCursor()
            page = getattr(view_cursor, "Page", None)
            if page is None:
                get_page = getattr(view_cursor, "getPage", None)
                page = get_page() if callable(get_page) else None
            if isinstance(page, bool) or not isinstance(page, int) or page < 1:
                raise ConnectorError("Writer current page is unavailable")
            field = document.createInstance(
                "com.sun.star.text.TextField.Bibliography"
            )
            field.Fields = self._dispatch_properties(
                BibiliographicType=position,
                Identifier=identifier,
                LocalURL=f"#page={page}",
            )
            cursor = document.Text.createTextCursor()
            cursor.gotoEnd(False)
            document.Text.insertTextContent(cursor, field, False)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "identifier": identifier,
                    "local_url": f"#page={page}",
                },
            )
        if capability == "writer.bookmark.edit_text":
            bookmark_index = arguments.get("bookmark_index")
            replacement = arguments.get("replacement_text")
            commit = arguments.get("commit")
            if bookmark_index != 0 or not isinstance(replacement, str):
                raise ConnectorError("bookmark edit requires the source-bound first bookmark")
            if commit is not True:
                raise ConnectorError("bookmark edit requires commit=true")
            bookmarks = document.Bookmarks
            names = list(bookmarks.getElementNames())
            if len(names) != 1:
                raise ConnectorError("bookmark edit requires one unambiguous bookmark")
            bookmark = bookmarks.getByName(names[0])
            anchor = bookmark.getAnchor()
            anchor.String = replacement
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "bookmark_name": names[0],
                    "replacement_text": replacement,
                },
            )
        if capability == "writer.search_replace.replace_next":
            find_text = arguments.get("find_text")
            replacement = arguments.get("replacement_text")
            match_case = arguments.get("match_case_enabled")
            count = arguments.get("count")
            if not isinstance(find_text, str) or not find_text:
                raise ConnectorError("find_text must be a non-empty string")
            if not isinstance(replacement, str) or not isinstance(match_case, bool):
                raise ConnectorError("replace-next text/options are invalid")
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise ConnectorError("replace-next count must be positive")
            descriptor = document.createSearchDescriptor()
            descriptor.SearchString = find_text
            descriptor.SearchCaseSensitive = match_case
            match = document.findFirst(descriptor)
            replaced = 0
            while match is not None and replaced < count:
                next_match = document.findNext(match.getEnd(), descriptor)
                match.String = replacement
                replaced += 1
                match = next_match
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "replace_attempts": count,
                    "replaced": replaced,
                },
            )
        if capability == "writer.text.delete":
            find_text = arguments.get("find_text")
            direction = arguments.get("caret_direction")
            caret_count = arguments.get("caret_move_count")
            delete_count = arguments.get("delete_count")
            if not isinstance(find_text, str) or not find_text:
                raise ConnectorError("delete target must be a non-empty search term")
            if direction != "left" or caret_count != len(find_text):
                raise ConnectorError(
                    "delete-before-match requires source caret movement to match term length"
                )
            if (
                isinstance(delete_count, bool)
                or not isinstance(delete_count, int)
                or delete_count < 1
            ):
                raise ConnectorError("delete_count must be positive")
            descriptor = document.createSearchDescriptor()
            descriptor.SearchString = find_text
            match = document.findFirst(descriptor)
            if match is None:
                raise ConnectorError("delete target search term does not exist")
            before_text = str(document.Text.String)
            controller = document.getCurrentController()
            view_cursor = controller.getViewCursor()
            view_cursor.gotoRange(match.getStart(), False)
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            for _ in range(delete_count):
                dispatcher.executeDispatch(
                    controller.getFrame(), ".uno:SwBackspace", "", 0, ()
                )
                self._process_events_to_idle()
            if str(document.Text.String) == before_text:
                raise ConnectorError(
                    "Writer structural backspace produced no public document-model change"
                )
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {"capability": capability, "backspace_actions": delete_count},
            )
        if capability == "writer.field.convert_to_text":
            fields = document.TextFields.createEnumeration()
            values = []
            while fields.hasMoreElements():
                values.append(fields.nextElement())
            if len(values) != 1:
                raise ConnectorError(
                    "field-to-text conversion requires one unambiguous text field"
                )
            anchor = values[0].getAnchor()
            text = anchor.getText()
            cursor = text.createTextCursorByRange(anchor)
            presentation = str(values[0].getPresentation(False))
            text.removeTextContent(values[0])
            text.insertString(cursor, presentation, False)
            self._process_events_to_idle()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "converted_fields": 1,
                    "presentation": presentation,
                },
            )
        if capability == "writer.text_field.insert_input_user_field":
            name = arguments.get("user_field_name")
            value = arguments.get("user_field_value")
            reference = arguments.get("input_field_reference")
            if not isinstance(name, str) or not name:
                raise ConnectorError("user field name must be a non-empty string")
            if not isinstance(value, str) or not isinstance(reference, str):
                raise ConnectorError("user field values must be strings")
            master = document.createInstance(
                "com.sun.star.text.FieldMaster.User"
            )
            master.Name = name
            master.Content = value
            master.IsExpression = False
            field = document.createInstance(
                "com.sun.star.text.TextField.InputUser"
            )
            field.Content = name
            field.Hint = reference
            text = document.Text
            cursor = text.createTextCursor()
            cursor.gotoEnd(False)
            text.insertTextContent(cursor, field, False)
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "service": "com.sun.star.text.TextField.InputUser",
                    "field_master": name,
                },
            )
        if capability == "writer.table.heading.repeat.set":
            enabled = arguments.get("enabled")
            table_index = int(arguments.get("table_index", 0))
            header_row_count = int(arguments.get("header_row_count", 1))
            if not isinstance(enabled, bool):
                raise ConnectorError("enabled must be boolean")
            if header_row_count < 1:
                raise ConnectorError("header_row_count must be positive")
            table = self._table(document, table_index)
            table.HeaderRowCount = header_row_count
            table.RepeatHeadline = enabled
            toolkit = self._service("com.sun.star.awt.Toolkit")
            process_events = getattr(toolkit, "processEventsToIdle", None)
            if callable(process_events):
                process_events()
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "table_index": table_index,
                    "enabled": enabled,
                    "header_row_count": header_row_count,
                },
            )
        if capability == "writer.tracked_changes.accept_all":
            tracked_text = arguments.get("text")
            pending_before, inserted = self._tracked_changes_ready(
                document, tracked_text
            )
            controller = document.getCurrentController()
            dispatcher = self._service(
                "com.sun.star.frame.DispatchHelper"
            )
            dispatcher.executeDispatch(
                controller.getFrame(),
                ".uno:AcceptAllTrackedChanges",
                "",
                0,
                (),
            )
            pending_after = self._collection_count(document.Redlines)
            if pending_after != 0:
                raise ConnectorError(
                    "LibreOffice did not accept all tracked changes"
                )
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "pending_before": pending_before,
                    "pending_after": pending_after,
                    "prepared_tracked_insertion": inserted,
                },
            )
        if capability in {
            "writer.tracked_changes.change.accept",
            "writer.change_tracking.reject_selected",
        }:
            tracked_text = arguments.get("text")
            if capability.endswith("reject_selected") and arguments.get("index") != 0:
                raise ConnectorError("tracked-change selection must target index 0")
            pending_before, inserted = self._tracked_changes_ready(
                document, tracked_text
            )
            if pending_before != 1:
                raise ConnectorError(
                    "selected tracked-change operation requires one unique change"
                )
            command = (
                ".uno:AcceptAllTrackedChanges"
                if capability.endswith("change.accept")
                else ".uno:RejectAllTrackedChanges"
            )
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(), command, "", 0, ()
            )
            self._process_events_to_idle()
            pending_after = self._collection_count(document.Redlines)
            if pending_after != 0:
                raise ConnectorError("LibreOffice left the unique tracked change pending")
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "pending_before": pending_before,
                    "pending_after": pending_after,
                    "prepared_tracked_insertion": inserted,
                    "dispatch_command": command,
                },
            )
        if capability == "writer.tracked_changes.reject_all":
            tracked_text = arguments.get("text")
            repeat_count = arguments.get("repeat_count", 1)
            if (
                isinstance(repeat_count, bool)
                or not isinstance(repeat_count, int)
                or repeat_count < 1
            ):
                raise ConnectorError("repeat_count must be a positive integer")
            pending_before, inserted = self._tracked_changes_ready(
                document, tracked_text
            )
            controller = document.getCurrentController()
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            for _ in range(repeat_count):
                dispatcher.executeDispatch(
                    controller.getFrame(),
                    ".uno:RejectAllTrackedChanges",
                    "",
                    0,
                    (),
                )
                self._process_events_to_idle()
            pending_after = self._collection_count(document.Redlines)
            if pending_after != 0:
                raise ConnectorError(
                    "LibreOffice did not reject all tracked changes"
                )
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "pending_before": pending_before,
                    "pending_after": pending_after,
                    "repeat_count": repeat_count,
                    "prepared_tracked_insertion": inserted,
                },
            )
        if capability == "document.script.resolve":
            if arguments.get("document_type") != "writer":
                raise ConnectorError("script resolution currently requires Writer")
            command = str(arguments.get("command", ""))
            script = self._script(command)
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    "command": command,
                    "resolved": script is not None,
                    "script_uri": SCRIPT_URI % command,
                    "script_object_type": type(script).__name__,
                },
            )
        if capability == "writer.spelling.discover":
            return ConnectorRecord(
                "execute",
                True,
                self._discover_spelling_errors(document, arguments),
            )
        if capability == "writer.paragraph_classification.apply_level":
            classification = str(arguments.get("classification", ""))
            record = self._apply_paragraph_classification(
                document,
                classification,
                arguments.get("intellectual_property_part"),
            )
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    **record,
                },
            )
        if capability in {
            "writer.classification.document.select_level",
            "writer.classification.document_and_paragraph.apply",
        }:
            document_classification = arguments.get(
                "classification", arguments.get("document_classification")
            )
            if not isinstance(document_classification, str) or not document_classification:
                raise ConnectorError("document classification must be non-empty")
            dispatcher = self._service("com.sun.star.frame.DispatchHelper")
            dispatcher.executeDispatch(
                document.getCurrentController().getFrame(),
                ".uno:ClassificationApply",
                "",
                0,
                self._dispatch_properties(Name=document_classification),
            )
            self._process_events_to_idle()
            standard = self._page_style(document, "Standard")
            if not bool(standard.HeaderIsOn):
                standard.HeaderIsOn = True
            standard.HeaderText.String = document_classification
            details = {
                "capability": capability,
                "document_classification": document_classification,
            }
            if capability.endswith("document_and_paragraph.apply"):
                paragraph_classification = arguments.get("paragraph_classification")
                if not isinstance(paragraph_classification, str) or not paragraph_classification:
                    raise ConnectorError("paragraph classification must be non-empty")
                details["paragraph"] = self._apply_paragraph_classification(
                    document, paragraph_classification
                )
            return ConnectorRecord("execute", True, details)
        if capability == "writer.barcode.insert":
            result = self._insert_barcode(document, arguments)
            return ConnectorRecord(
                "execute",
                True,
                {
                    "capability": capability,
                    **result,
                },
            )
        raise ConnectorError(f"Unsupported live-app capability: {capability}")

    def observe(
        self, channel: str, arguments: Mapping[str, Any] | None = None
    ) -> ConnectorRecord:
        arguments = dict(arguments or {})
        document = self._require_document()
        if channel == GENERIC_OBSERVER:
            plan = arguments.get("plan")
            bindings = arguments.get("bindings")
            if not isinstance(plan, Mapping) or not isinstance(bindings, Mapping):
                raise ConnectorError(
                    "generic UNO property observation requires plan and bindings objects"
                )
            state = observe_uno_property_plan(document, plan, bindings)
            return ConnectorRecord(
                "observe", True, {"channel": channel, **state}
            )
        if channel == "writer.paragraph.alignment":
            index = int(arguments.get("paragraph_index", 0))
            paragraph = self._paragraph(document, index)
            numeric = int(paragraph.ParaAdjust)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "paragraph_index": index,
                    "text": str(paragraph.String),
                    "para_adjust": numeric,
                    "alignment": ALIGNMENT_NAMES.get(numeric, f"unknown:{numeric}"),
                },
            )
        if channel == "writer.paragraph.style_name":
            index = int(arguments.get("paragraph_index", 0))
            paragraph = self._paragraph(document, index)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "paragraph_index": index,
                    "style_name": str(paragraph.ParaStyleName),
                },
            )
        if channel == "writer.paragraph_style.parent":
            style_name = arguments.get("style_name")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("paragraph-style parent observer requires style_name")
            styles = document.StyleFamilies.getByName("ParagraphStyles")
            if not styles.hasByName(style_name):
                raise ConnectorError(f"paragraph style does not exist: {style_name}")
            style = styles.getByName(style_name)
            getter = getattr(style, "getParentStyle", None)
            if not callable(getter):
                raise ConnectorError("paragraph style has no XStyle parent getter")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "style_name": style_name,
                    "parent_style": str(getter()),
                },
            )
        if channel == "writer.paragraph_style.outline_list":
            style_name = arguments.get("style_name")
            projection = arguments.get("projection")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("paragraph-style observer requires style_name")
            styles = document.StyleFamilies.getByName("ParagraphStyles")
            if not styles.hasByName(style_name):
                raise ConnectorError(f"paragraph style does not exist: {style_name}")
            style = styles.getByName(style_name)
            getter = getattr(style, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("paragraph style has no property getter")
            if projection == "outline_level":
                value: Any = f"Level {int(getter('OutlineLevel'))}"
            elif projection == "list_style":
                programmatic_name = str(getter("NumberingStyleName"))
                if not programmatic_name:
                    value = "None"
                else:
                    numbering_styles = document.StyleFamilies.getByName(
                        "NumberingStyles"
                    )
                    numbered = numbering_styles.getByName(programmatic_name)
                    value = NUMBERING_STYLE_DISPLAY_NAMES.get(
                        programmatic_name,
                        str(getattr(numbered, "DisplayName", programmatic_name)),
                    )
            elif projection == "restart_line_numbering_at_paragraph":
                value = int(getter("ParaLineNumberStartValue")) > 0
            elif projection == "line_numbering_restart_start":
                value = max(1, int(getter("ParaLineNumberStartValue")))
            else:
                raise ConnectorError(
                    "paragraph-style outline/list projection is invalid"
                )
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "style_name": style_name,
                    "projection": projection,
                    "value": value,
                },
            )
        if channel == "writer.paragraph.metrics":
            metric = arguments.get("metric")
            property_name = PARAGRAPH_METRIC_PROPERTIES.get(metric)
            if property_name is None:
                raise ConnectorError("metric is not a supported paragraph metric")
            paragraphs = self._writer_paragraphs(document)
            if len(paragraphs) != 1:
                raise ConnectorError(
                    "paragraph metrics require exactly one unambiguous paragraph"
                )
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "metric": metric,
                    "value": int(getattr(paragraphs[0], property_name)),
                },
            )
        if channel == "writer.paragraph.metric_display":
            property_name = arguments.get("property")
            metric = {
                "before_text_indent": "left_margin",
                "after_text_indent": "right_margin",
                "first_line_indent": "first_line_indent",
                "spacing_above_paragraph": "top_margin",
                "spacing_below_paragraph": "bottom_margin",
            }.get(property_name)
            if metric is None:
                raise ConnectorError("paragraph metric display property is invalid")
            paragraphs = self._writer_paragraphs(document)
            if len(paragraphs) != 1:
                raise ConnectorError(
                    "paragraph metric display requires one paragraph"
                )
            value = int(getattr(paragraphs[0], PARAGRAPH_METRIC_PROPERTIES[metric]))
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "property": property_name,
                    "text": f"{value / 2540.0:.2f}″",
                },
            )
        if channel == "writer.paragraph.format_option":
            property_name = arguments.get("property")
            paragraph = self._paragraph(document, 0)
            getter = getattr(paragraph, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("paragraph has no property getter")
            uno_property = {
                "automatic_first_line_indent": "ParaIsAutoFirstLineIndent",
                "contextual_spacing": "ParaContextMargin",
                "register_alignment": "ParaRegisterModeActive",
            }.get(property_name)
            if uno_property is not None:
                value = "true" if bool(getter(uno_property)) else "false"
            elif property_name == "line_spacing":
                spacing = getter("ParaLineSpacing")
                value = (
                    "Double"
                    if int(spacing.Mode) == 0 and int(spacing.Height) == 200
                    else f"{int(spacing.Mode)}:{int(spacing.Height)}"
                )
            else:
                raise ConnectorError("paragraph format observer property is invalid")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "property": property_name, "value": value},
            )
        if channel == "writer.paragraph.asian_typography":
            setting = arguments.get("setting")
            property_name = {
                "forbidden_list": "ParaIsForbiddenRules",
                "hanging_punctuation": "ParaIsHangingPunctuation",
                "spacing_application": "ParaIsCharacterDistance",
            }.get(setting)
            if property_name is None:
                raise ConnectorError("Asian typography observer setting is invalid")
            paragraph = self._paragraph(document, 0)
            getter = getattr(paragraph, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("paragraph has no property getter")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "setting": setting,
                    "selected": "true" if bool(getter(property_name)) else "false",
                },
            )
        if channel == "writer.paragraph.alignment_properties":
            property_name = arguments.get("property")
            paragraph = self._paragraph(document, 0)
            getter = getattr(paragraph, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("paragraph has no property getter")
            if property_name == "text_direction":
                value: Any = "Left-to-right (LTR)" if int(getter("WritingMode")) == 0 else "Right-to-left (RTL)"
            elif property_name == "vertical_alignment":
                numeric = int(getter("ParaVertAlignment"))
                value = "Top" if numeric == 2 else str(numeric)
            elif property_name == "justified_alignment_selected":
                value = int(getter("ParaAdjust")) == 2
            elif property_name == "last_line_alignment":
                numeric = int(getter("ParaLastLineAdjust"))
                value = "Justified" if numeric == 2 else str(numeric)
            elif property_name == "single_word_expansion":
                value = bool(getter("ParaExpandSingleWord"))
            elif property_name == "snap_to_text":
                value = bool(getter("SnapToGrid"))
            else:
                raise ConnectorError("paragraph alignment observer property is invalid")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "property": property_name, "value": value},
            )
        if channel == "writer.paragraph.outline_numbering":
            paragraph = self._paragraph(document, 0)
            getter = getattr(paragraph, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("paragraph has no property getter")
            setting = arguments.get("setting")
            if setting == "outline_level":
                value: Any = f"Level {int(getter('OutlineLevel'))}"
            elif setting == "numbering_style":
                programmatic = str(getter("NumberingStyleName"))
                value = NUMBERING_STYLE_DISPLAY_NAMES.get(
                    programmatic, programmatic
                )
            elif setting == "restart_paragraph_count":
                value = (
                    "true"
                    if bool(getter("ParaIsNumberingRestart"))
                    else "false"
                )
            elif setting == "restart_paragraph_value":
                value = str(int(getter("NumberingStartValue")))
            else:
                raise ConnectorError("paragraph numbering setting is invalid")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "setting": setting, "value": value},
            )
        if channel == "writer.paragraph.tab_stop":
            paragraph = self._paragraph(document, 0)
            getter = getattr(paragraph, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("paragraph has no tab-stop getter")
            stops = list(getter("ParaTabStops"))
            if not stops:
                return ConnectorRecord(
                    "observe",
                    True,
                    {"channel": channel, "selected": None, "value": None, "display_text": None},
                )
            stop = stops[0]
            setting = arguments.get("setting")
            if setting == "alignment":
                option = arguments.get("option")
                alignment_name = str(
                    getattr(stop.Alignment, "value", stop.Alignment)
                ).upper()
                value = alignment_name == {
                    "left": "LEFT",
                    "center": "CENTER",
                    "right": "RIGHT",
                    "decimal": "DECIMAL",
                }.get(option)
                details = {"selected": bool(value)}
            elif setting == "leader_style":
                option = arguments.get("option")
                fill = str(getattr(stop.FillChar, "value", stop.FillChar))
                value = fill == {
                    "dots": ".",
                    "dash": "-",
                    "underscore": "_",
                    "custom_character": "p",
                }.get(option)
                details = {"selected": bool(value)}
            elif setting == "decimal_character":
                details = {
                    "value": str(getattr(stop.DecimalChar, "value", stop.DecimalChar))
                }
            elif setting == "leader_character":
                details = {
                    "value": str(getattr(stop.FillChar, "value", stop.FillChar))
                }
            elif setting == "position":
                details = {"display_text": f"{int(stop.Position) / 1000.0:.2f} cm"}
            else:
                raise ConnectorError("tab-stop observer setting is invalid")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "setting": setting, **details},
            )
        if channel == "writer.paragraph.list_rule":
            paragraph = self._paragraph(document, 0)
            rules = paragraph.getPropertyValue("NumberingRules")
            projection = arguments.get("projection")
            supported = {
                "number_format",
                "start_at",
                "character_style",
                "prefix",
                "suffix",
                "all_levels_same",
                "aligned_at",
                "numbering_alignment",
                "at",
                "indent_at",
            }
            if projection not in supported:
                raise ConnectorError("list-rule observer projection is invalid")
            if rules is None:
                default_values = {
                    "number_format": "1, 2, 3, ...",
                    "start_at": "1",
                    "character_style": "None",
                    "prefix": "",
                    "suffix": ".",
                    "all_levels_same": "false",
                }
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "value": default_values.get(projection),
                    },
                )
            level_index = int(paragraph.getPropertyValue("NumberingLevel"))
            if not 0 <= level_index < 10:
                level_index = 0
            values = self._numbering_level_values(rules, level_index)
            if projection == "number_format":
                reverse_formats = {
                    int(
                        self._load_uno().getConstantByName(
                            "com.sun.star.style.NumberingType." + constant
                        )
                    ): label
                    for label, constant in PAGE_NUMBER_FORMATS.items()
                }
                value = reverse_formats.get(int(values["NumberingType"]))
            elif projection == "start_at":
                value = str(int(values["StartWith"]))
            elif projection == "character_style":
                programmatic_name = str(values.get("CharStyleName", ""))
                if not programmatic_name:
                    value = "None"
                else:
                    styles = document.StyleFamilies.getByName("CharacterStyles")
                    style = styles.getByName(programmatic_name)
                    value = str(
                        getattr(style, "DisplayName", programmatic_name)
                    )
            elif projection == "prefix":
                value = str(values.get("Prefix", ""))
            elif projection == "suffix":
                value = str(values.get("Suffix", ""))
            elif projection == "all_levels_same":
                getter = getattr(rules, "getPropertyValue", None)
                if not callable(getter):
                    raise ConnectorError(
                        "numbering rules expose no continuous-numbering getter"
                    )
                value = (
                    "true" if bool(getter("IsContinuousNumbering")) else "false"
                )
            elif projection == "aligned_at":
                value = (
                    f"{(int(values['IndentAt']) + int(values['FirstLineIndent'])) / 100:.1f} mm"
                )
            elif projection == "at":
                value = f"{int(values['ListtabStopPosition']) / 100:.1f} mm"
            elif projection == "indent_at":
                value = f"{int(values['IndentAt']) / 100:.1f} mm"
            else:
                value = {
                    3: "Left",
                    2: "Centered",
                    1: "Right",
                }.get(int(values["Adjust"]))
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "projection": projection,
                    "level_index": level_index,
                    "value": value,
                },
            )
        if channel == "writer.form_field.dropdown_items":
            field = self._unique_form_field(document, ODF_FORMDROPDOWN)
            items = self._dropdown_form_field_items(field)
            projection = arguments.get("projection")
            if projection == "count":
                value: Any = len(items)
                if arguments.get("representation") == "string":
                    value = str(value)
            elif projection == "text":
                index = arguments.get("index")
                if (
                    isinstance(index, bool)
                    or not isinstance(index, int)
                    or not 0 <= index < len(items)
                ):
                    value = None
                else:
                    value = items[index]
            else:
                raise ConnectorError("dropdown observer projection is invalid")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "projection": projection,
                    "value": value,
                },
            )
        if channel == "writer.content_control.list_items":
            projection = arguments.get("projection")
            if projection not in {"list_items.count", "name", "value"}:
                raise ConnectorError(
                    "content-control list-item projection is unsupported"
                )
            controls = self._writer_content_controls(document)
            if len(controls) > 1:
                raise ConnectorError(
                    "content-control operation requires exactly one content control"
                )
            if not controls:
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "projection": projection,
                        "exists": False,
                        "value": None,
                    },
                )
            control = controls[0]
            items = control.ListItems
            if projection == "list_items.count":
                value: Any = len(items)
            else:
                item_index = arguments.get("item_index", 0)
                field_index = arguments.get("field_index", 0)
                if (
                    isinstance(item_index, bool)
                    or not isinstance(item_index, int)
                    or item_index < 0
                    or isinstance(field_index, bool)
                    or not isinstance(field_index, int)
                    or field_index < 0
                ):
                    raise ConnectorError("content-control list-item index is invalid")
                if (
                    item_index >= len(items)
                    or field_index >= len(items[item_index])
                ):
                    return ConnectorRecord(
                        "observe",
                        True,
                        {
                            "channel": channel,
                            "projection": projection,
                            "item_index": item_index,
                            "field_index": field_index,
                            "exists": False,
                            "value": None,
                        },
                    )
                field = items[item_index][field_index]
                value = str(
                    getattr(field, "Name" if projection == "name" else "Value")
                )
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "projection": projection,
                    "value": value,
                },
            )
        if channel == "writer.content_control.properties":
            projection = arguments.get("projection")
            if projection not in {"alias", "tag", "tab_index"}:
                raise ConnectorError("unsupported content-control property")
            control = self._unique_writer_content_control(document)
            value = {
                "alias": str(control.Alias),
                "tag": str(control.Tag),
                "tab_index": int(control.TabIndex),
            }[projection]
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "projection": projection, "value": value},
            )
        if channel == "writer.document.current_page":
            self._process_events_to_idle()
            view_cursor = document.getCurrentController().getViewCursor()
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "current_page": str(int(view_cursor.Page)),
                },
            )
        if channel == "writer.page_style.columns":
            view_cursor = document.getCurrentController().getViewCursor()
            style = document.StyleFamilies.getByName("PageStyles").getByName(
                str(view_cursor.PageStyleName)
            )
            columns = style.TextColumns
            control_id = arguments.get("control_id")
            if control_id == "colsnf":
                value: Any = str(int(columns.getColumnCount()))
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
            elif control_id == "autowidth":
                value = "true" if bool(columns.IsAutomatic) else "false"
            else:
                raise ConnectorError("page-column control identifier is invalid")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "control_id": control_id, "value": value},
            )
        if channel == "writer.selection.text":
            controller = document.getCurrentController()
            selection = controller.getSelection()
            count = getattr(selection, "getCount", None)
            if callable(count):
                selected_text = "".join(
                    str(getattr(selection.getByIndex(index), "String", ""))
                    for index in range(int(count()))
                )
            else:
                selected_text = str(getattr(selection, "String", ""))
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "selected_text": selected_text},
            )
        if channel == "writer.word_count":
            projection = str(arguments.get("projection", ""))
            controller = document.getCurrentController()
            selection = controller.getSelection()
            selection_count = getattr(selection, "getCount", None)
            if callable(selection_count):
                selected_text = "".join(
                    str(getattr(selection.getByIndex(index), "String", ""))
                    for index in range(int(selection_count()))
                )
            else:
                selected_text = str(getattr(selection, "String", ""))
            scope, _, metric = projection.partition(".")
            text_value = (
                selected_text
                if scope == "selection"
                else str(document.Text.String)
            )
            metric = {
                "word_count": "words",
                "character_count_including_spaces": "characters_including_spaces",
                "character_count_excluding_spaces": "characters_excluding_spaces",
                "cjk_character_count": "cjk_characters",
            }.get(metric, metric)
            statistics = {}
            if scope == "document" and not self._document_text_mutated:
                statistics = {
                    str(item.Name): int(item.Value)
                    for item in document.DocumentProperties.DocumentStatistics
                }
            statistic_name = {
                "words": "WordCount",
                "characters_including_spaces": "CharacterCount",
                "characters_excluding_spaces": "NonWhitespaceCharacterCount",
            }.get(metric)
            if statistic_name is not None and statistic_name in statistics:
                value = statistics[statistic_name]
            elif metric == "words":
                value: Any = len(re.findall(r"[^\W_]+", text_value, re.UNICODE))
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
                raise ConnectorError("word-count projection is invalid")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "projection": projection, "value": str(value)},
            )
        if channel == "writer.document.reference_marks":
            projection = arguments.get("projection")
            names = list(document.ReferenceMarks.getElementNames())
            if projection == "count":
                value: Any = str(len(names))
            elif projection == "text":
                index = arguments.get("entry_index")
                if (
                    isinstance(index, bool)
                    or not isinstance(index, int)
                    or not 0 <= index < len(names)
                ):
                    value = None
                else:
                    value = str(names[index])
            else:
                raise ConnectorError("reference-mark projection is invalid")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "projection": projection, "value": value},
            )
        if channel == "writer.document.watermark":
            projection = arguments.get("projection")
            state = (
                self._watermark_state
                if self._watermark_state is not None
                else self._document_watermark_state(document)
            )
            if projection == "text":
                value: Any = str(state["text"])
            elif projection == "angle_display":
                value = f"{int(state['angle'])}°"
            elif projection == "transparency_display":
                value = f"{int(state['transparency'])}%"
            else:
                raise ConnectorError("watermark observer projection is invalid")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "projection": projection, "value": value},
            )
        if channel == "writer.document.page_count":
            self._process_events_to_idle()
            controller = document.getCurrentController()
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "page_count": int(controller.PageCount),
                },
            )
        if channel == "writer.document.font_size":
            cursor = document.getCurrentController().getViewCursor()
            getter = getattr(cursor, "getPropertyValue", None)
            raw_size = (
                getter("CharHeight")
                if callable(getter)
                else getattr(cursor, "CharHeight", None)
            )
            if isinstance(raw_size, bool) or not isinstance(raw_size, (int, float)):
                raise ConnectorError("Writer cursor exposes no CharHeight")
            size = float(raw_size)
            formatted = str(int(size)) if size.is_integer() else f"{size:g}"
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "font_size": size,
                    "font_size_display": f"{formatted} pt",
                },
            )
        if channel == "writer.character_format":
            cursor = document.getCurrentController().getViewCursor()
            getter = getattr(cursor, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("Writer cursor has no character properties")
            projection = arguments.get("projection")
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
                    raise ConnectorError("character observer script is invalid")
                if projection == "font_size_display":
                    size = float(getter(names[0]))
                    display = str(int(size)) if size.is_integer() else f"{size:g}"
                    value: Any = f"{display} pt"
                else:
                    locale = getter(names[1])
                    value = (
                        "[None]"
                        if str(locale.Language) in {"", "zxx"}
                        else self._bcp47_from_locale(locale)
                    )
            elif projection == "effects.case_mapping":
                value = {
                    0: "None",
                    1: "UPPERCASE",
                    2: "lowercase",
                    3: "Capitalize Every Word",
                    4: "Small capitals",
                }.get(int(getter("CharCaseMap")))
            elif projection == "effects.relief":
                value = {0: "None", 1: "Embossed", 2: "Engraved"}.get(
                    int(getter("CharRelief"))
                )
            elif projection == "effects.hidden":
                value = bool(getter("CharHidden"))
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
                value = "Single" if int(getter(property_name)) == 1 else "None"
            elif projection == "effects.emphasis_mark":
                value = "Dot" if int(getter("CharEmphasis")) in {1, 11} else "None"
            elif projection == "effects.emphasis_position":
                value = (
                    "Below text"
                    if int(getter("CharEmphasis")) == 11
                    else "Above text"
                )
            elif projection == "position.superscript":
                value = int(getter("CharEscapement")) > 0
            elif projection == "position.rotation_90_degrees":
                value = int(getter("CharRotation")) == 900
            elif projection == "position.scale_width_display":
                value = f"{int(getter('CharScaleWidth'))}%"
            elif projection == "position.kerning_display":
                points = int(getter("CharKerning")) * 72.0 / 2540.0
                value = f"{points:.1f} pt"
            elif projection == "position.pair_kerning":
                value = bool(getter("CharAutoKerning"))
            elif projection == "position.fit_to_line":
                value = bool(getter("CharRotationIsFitToLine"))
            elif projection == "position.no_hyphenation":
                value = bool(getter("CharNoHyphenation"))
            else:
                raise ConnectorError("character observer projection is invalid")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "projection": projection,
                    "value": value,
                },
            )
        if channel == "writer.document.text":
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "full_text": str(document.Text.String),
                },
            )
        if channel == "writer.document.text_frame":
            frames = document.TextFrames
            names = list(frames.getElementNames())
            projection = arguments.get("projection", "text")
            if projection not in {"text", "size.width_mm100", "border.line_width"}:
                raise ConnectorError("unsupported text-frame projection")
            frame_name = arguments.get("frame_name")
            if frame_name is not None and (
                not isinstance(frame_name, str) or not frame_name
            ):
                raise ConnectorError("text-frame name must be a non-empty string")
            index = arguments.get("frame_index", arguments.get("text_frame_index", 0))
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ConnectorError("text-frame index must be non-negative")
            if frame_name is not None:
                if not frames.hasByName(frame_name):
                    return ConnectorRecord(
                        "observe",
                        True,
                        {
                            "channel": channel,
                            "frame_name": frame_name,
                            "exists": False,
                            (
                                "text"
                                if projection == "text"
                                else "width_mm100"
                                if projection == "size.width_mm100"
                                else "border_line_width"
                            ): None,
                        },
                    )
                frame = frames.getByName(frame_name)
                index = names.index(frame_name)
            elif index >= len(names):
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "frame_index": index,
                        "exists": False,
                        (
                            "text"
                            if projection == "text"
                            else "width_mm100"
                            if projection == "size.width_mm100"
                            else "border_line_width"
                        ): None,
                    },
                )
            else:
                frame = frames.getByName(names[index])
            details = {
                "channel": channel,
                "frame_index": index,
                "frame_name": names[index],
                "exists": True,
            }
            if projection == "text":
                value = str(frame.Text.String)
                if arguments.get("line_ending_normalization") in {
                    "crlf_to_lf",
                    "replace_crlf_with_lf",
                }:
                    value = value.replace("\r\n", "\n")
                details["text"] = value
            elif projection == "size.width_mm100":
                details["width_mm100"] = int(frame.Size.Width)
            else:
                border_side = str(arguments.get("border_side", "left")).lower()
                border_property = {
                    "left": "LeftBorder",
                    "right": "RightBorder",
                    "top": "TopBorder",
                    "bottom": "BottomBorder",
                }.get(border_side)
                if border_property is None:
                    raise ConnectorError("unsupported text-frame border side")
                details["border_line_width"] = int(
                    getattr(frame, border_property).LineWidth
                )
            return ConnectorRecord("observe", True, details)
        if channel == "writer.frame.property":
            if arguments.get("object", "first_text_frame") != "first_text_frame":
                raise ConnectorError("text-frame object must be first_text_frame")
            if arguments.get("property", "is_split_allowed") != "is_split_allowed":
                raise ConnectorError(
                    "text-frame property must be is_split_allowed"
                )
            frame = self._unique_writer_text_frame(document, allow_missing=True)
            if frame is None:
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "object": "first_text_frame",
                        "property": "is_split_allowed",
                        "exists": False,
                        "value": None,
                    },
                )
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "object": "first_text_frame",
                    "property": "is_split_allowed",
                    "exists": True,
                    "value": bool(frame.IsSplitAllowed),
                },
            )
        if channel == "writer.document.object_count":
            object_type = arguments.get("object_type")
            collections = {
                "text_frame": document.TextFrames,
                "graphic_object": document.GraphicObjects,
                "embedded_object": document.EmbeddedObjects,
            }
            if object_type not in collections:
                raise ConnectorError(
                    "document object count requires a supported object_type"
                )
            collection = collections[object_type]
            count = (
                len(collection.getElementNames())
                if object_type == "text_frame"
                else self._collection_count(collection)
            )
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "object_type": object_type,
                    "count": count,
                },
            )
        if channel == "writer.document.index_count":
            indexes = getattr(document, "DocumentIndexes", None)
            if indexes is None:
                getter = getattr(document, "getDocumentIndexes", None)
                indexes = getter() if callable(getter) else None
            if indexes is None:
                raise ConnectorError("Writer document exposes no index collection")
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "count": self._collection_count(indexes)},
            )
        if channel == "writer.document.text_field":
            projection = arguments.get("projection", "field")
            if projection in {"has_more_elements", "has_elements"}:
                fields = document.TextFields.createEnumeration()
                value = bool(fields.hasMoreElements())
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "has_more_elements": value,
                        "has_elements": value,
                    },
                )
            index = arguments.get("index", 0)
            service = arguments.get("service")
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ConnectorError("text field index must be non-negative")
            fields = document.TextFields.createEnumeration()
            current = 0
            field = None
            while fields.hasMoreElements():
                candidate = fields.nextElement()
                if current == index:
                    field = candidate
                    break
                current += 1
            if field is None:
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "index": index,
                        "exists": False,
                        "content": None,
                        "author_trimmed": None,
                        "supports_service": None,
                    },
                )
            if service is not None and (
                not isinstance(service, str) or not service
            ):
                raise ConnectorError("text field service must be a string")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "index": index,
                    "exists": True,
                    "content": str(getattr(field, "Content", "")),
                    "author_trimmed": str(getattr(field, "Author", "")).strip(),
                    "supports_service": (
                        None
                        if service is None
                        else bool(field.supportsService(service))
                    ),
                },
            )
        if channel == "writer.document.comment_state":
            comments = self._annotation_fields(document)
            comment_text = arguments.get("comment_text")
            if comment_text is not None:
                matches = [
                    (index, comment)
                    for index, comment in enumerate(comments)
                    if str(getattr(comment, "Content", "")) == comment_text
                ]
                if len(matches) != 1:
                    return ConnectorRecord(
                        "observe",
                        True,
                        {
                            "channel": channel,
                            "count": len(comments),
                            "exists": False,
                            "text": None,
                            "resolved": None,
                            "author": None,
                            "read_only": None,
                        },
                    )
                index, selected_comment = matches[0]
            else:
                raw_index = arguments.get("comment_index", arguments.get("index"))
                if raw_index is None:
                    comment_id = str(arguments.get("comment_id", ""))
                    match = re.fullmatch(r"Comment([1-9][0-9]*)", comment_id)
                    raw_index = int(match.group(1)) - 1 if match is not None else 0
                index = int(raw_index)
                selected_comment = comments[index] if 0 <= index < len(comments) else None
            details: dict[str, Any] = {
                "channel": channel,
                "count": len(comments),
                "identifiers": [
                    f"Comment{number}"
                    for number in range(1, len(comments) + 1)
                ],
                "index": index,
                "exists": 0 <= index < len(comments),
                "text": None,
                "resolved": None,
                "author": None,
                "read_only": None,
            }
            if details["exists"]:
                comment = selected_comment
                details["text"] = str(getattr(comment, "Content", ""))
                details["resolved"] = (
                    "true" if bool(getattr(comment, "Resolved", False)) else "false"
                )
                details["author"] = str(getattr(comment, "Author", ""))
                comment_read_only = getattr(
                    comment,
                    "IsReadOnly",
                    getattr(comment, "ReadOnly", None),
                )
                if comment_read_only is None:
                    readonly = getattr(document, "isReadonly", None)
                    if not callable(readonly):
                        raise ConnectorError("comment read-only state is unavailable")
                    comment_read_only = readonly()
                details["read_only"] = (
                    "true" if bool(comment_read_only) else "false"
                )
            return ConnectorRecord("observe", True, details)
        if channel == "writer.document.outline":
            tree = self._outline_tree(document)
            if "path" in arguments:
                path = arguments["path"]
                if not isinstance(path, list) or not path or path[0] != "Headings":
                    raise ConnectorError("outline path must start at Headings")
                children = tree
                for label in path[1:]:
                    node = next(
                        (item for item in children if item["label"] == label),
                        None,
                    )
                    if node is None:
                        return ConnectorRecord(
                            "observe", True, {"channel": channel, "child_count": 0}
                        )
                    children = node["children"]
                return ConnectorRecord(
                    "observe",
                    True,
                    {"channel": channel, "child_count": len(children)},
                )
            index_path = arguments.get("index_path")
            if not isinstance(index_path, list) or len(index_path) < 2:
                raise ConnectorError("outline label requires Navigator index_path")
            children = tree
            node = None
            for index in index_path[1:]:
                if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                    raise ConnectorError("outline index_path is invalid")
                if index >= len(children):
                    return ConnectorRecord(
                        "observe", True, {"channel": channel, "label": None}
                    )
                node = children[index]
                children = node["children"]
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "label": None if node is None else node["label"]},
            )
        if channel == "writer.document.date_form_field":
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    **self._date_form_field_state(document),
                },
            )
        if channel == "writer.document.read_only":
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "is_read_only": bool(document.isReadonly()),
                },
            )
        if channel == "writer.document.sections":
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "count": self._collection_count(document.TextSections),
                },
            )
        if channel == "writer.document.section":
            section_name = arguments.get("section_name", arguments.get("section"))
            if not isinstance(section_name, str) or not section_name:
                raise ConnectorError("section_name must be a non-empty string")
            sections = document.TextSections
            if not sections.hasByName(section_name):
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "section_name": section_name,
                        "exists": False,
                        "is_visible": None,
                        "footnotes_collect_at_text_end": None,
                        "endnotes_collect_at_text_end": None,
                    },
                )
            section = sections.getByName(section_name)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "section_name": section_name,
                    "exists": True,
                    "is_visible": bool(section.IsVisible),
                    "footnotes_collect_at_text_end": bool(
                        section.FootnoteIsCollectAtTextEnd
                    ),
                    "endnotes_collect_at_text_end": bool(
                        section.EndnoteIsCollectAtTextEnd
                    ),
                },
            )
        if channel == "writer.page_style.property":
            style_name = arguments.get("page_style")
            property_name = arguments.get("property")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("page_style must be a non-empty string")
            if not isinstance(property_name, str) or not property_name:
                raise ConnectorError("page style property must be a non-empty string")
            style = self._page_style(document, style_name)
            if not hasattr(style, property_name):
                raise ConnectorError(
                    f"page style property is unavailable: {property_name}"
                )
            value = getattr(style, property_name)
            value = getattr(value, "value", value)
            if not isinstance(value, (str, int, float, bool, type(None))):
                raise ConnectorError(
                    f"page style property is not scalar: {property_name}"
                )
            details = {
                "channel": channel,
                "page_style": style_name,
                "property": property_name,
                "value": value,
            }
            if isinstance(value, int) and not isinstance(value, bool):
                details["hex_value"] = f"{value & 0xFFFFFF:06X}"
            return ConnectorRecord(
                "observe",
                True,
                details,
            )
        if channel == "writer.page_style.grid_display":
            view_cursor = document.getCurrentController().getViewCursor()
            style_name = str(
                getattr(view_cursor, "PageStyleName", "")
                or getattr(view_cursor, "PageDescName", "")
                or "Standard"
            )
            style = self._page_style(document, style_name)
            if not hasattr(style, "GridDisplay"):
                raise ConnectorError(
                    f"page style has no GridDisplay property: {style_name}"
                )
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "page_style": style_name,
                    "grid_display_enabled": bool(style.GridDisplay),
                },
            )
        if channel == "writer.page_style.text":
            style_name = arguments.get(
                "style_name",
                arguments.get("page_style", arguments.get("style")),
            )
            projection = arguments.get("projection")
            if not isinstance(style_name, str) or not style_name:
                raise ConnectorError("page style text requires a style name")
            if not isinstance(projection, str):
                raise ConnectorError("page style text requires a projection")
            if projection in {"value", "text", "text_object"}:
                property_name = str(arguments.get("property", ""))
                if property_name in {"header_text", "HeaderText"}:
                    projection = "header.default.text"
                elif property_name in {"footer_text", "FooterText"}:
                    projection = "footer.default.text"
                else:
                    region = str(arguments.get("region", "")).lower()
                    variant = str(arguments.get("variant", "default")).lower()
                    if region in {"header", "footer"} and variant in {
                        "default",
                        "first",
                        "left",
                        "right",
                    }:
                        projection = f"{region}.{variant}.text"
            elif projection == "first_element.text":
                area = str(arguments.get("area", "")).lower()
                if area not in {"header", "footer"}:
                    raise ConnectorError(
                        "page-style first element requires header or footer area"
                    )
                property_name = f"{area.title()}Text"
                style = self._page_style(document, style_name)
                text_object = getattr(style, property_name, None)
                if text_object is None:
                    return ConnectorRecord(
                        "observe",
                        True,
                        {
                            "channel": channel,
                            "page_style": style_name,
                            "projection": projection,
                            "exists": False,
                            "text": None,
                        },
                    )
                elements = text_object.createEnumeration()
                if not elements.hasMoreElements():
                    return ConnectorRecord(
                        "observe",
                        True,
                        {
                            "channel": channel,
                            "page_style": style_name,
                            "projection": projection,
                            "exists": False,
                            "text": None,
                        },
                    )
                first = elements.nextElement()
                value = str(first.String)
                if not value:
                    value = self._page_field_presentation(document, text_object)
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "page_style": style_name,
                        "projection": projection,
                        "exists": True,
                        "text": value,
                    },
                )
            property_name = PAGE_STYLE_TEXT_PROPERTIES.get(projection)
            if property_name is None:
                raise ConnectorError(
                    f"unsupported page style text projection: {projection}"
                )
            style = self._page_style(document, style_name)
            text_object = getattr(style, property_name, None)
            if text_object is None:
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "page_style": style_name,
                        "projection": projection,
                        "text": "",
                    },
                )
            if not hasattr(text_object, "String"):
                raise ConnectorError(
                    f"page style text is unavailable: {projection}"
                )
            value = str(text_object.String)
            if not value:
                value = self._page_field_presentation(document, text_object)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "page_style": style_name,
                    "projection": projection,
                    "text": value,
                },
            )
        if channel == "writer.page_style.header_side":
            style_name = str(arguments.get("page_style", "Standard"))
            side = str(arguments.get("page_side", "default")).lower()
            property_name = {
                "default": "HeaderText",
                "first": "HeaderTextFirst",
                "left": "HeaderTextLeft",
                "right": "HeaderTextRight",
            }.get(side)
            if property_name is None:
                raise ConnectorError("unsupported page header side")
            style = self._page_style(document, style_name)
            text_object = getattr(style, property_name, None)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "page_style": style_name,
                    "side": side,
                    "text": None if text_object is None else str(text_object.String),
                },
            )
        if channel == "writer.command.status":
            command = arguments.get("command")
            if not isinstance(command, str):
                raise ConnectorError("command must be a string")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "command": command,
                    "status": self._command_status(document, command),
                },
            )
        if channel == "writer.paragraph.snapshot":
            paragraph_number = arguments.get("paragraph_index")
            if (
                isinstance(paragraph_number, bool)
                or not isinstance(paragraph_number, int)
                or paragraph_number < 1
            ):
                raise ConnectorError(
                    "paragraph_index must be a positive one-based integer"
                )
            paragraphs = self._writer_paragraphs(document)
            if paragraph_number > len(paragraphs):
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "paragraph_index": paragraph_number,
                        "exists": False,
                        "text": None,
                        "page_style": None,
                    },
                )
            paragraph = paragraphs[paragraph_number - 1]
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "paragraph_index": paragraph_number,
                    "exists": True,
                    "text": str(paragraph.String),
                    "page_style": getattr(paragraph, "PageDescName", None),
                },
            )
        if channel == "writer.paragraph.model":
            paragraph_index = arguments.get("paragraph_index", 0)
            if (
                isinstance(paragraph_index, bool)
                or not isinstance(paragraph_index, int)
                or paragraph_index < 0
            ):
                raise ConnectorError("paragraph_index must be non-negative")
            paragraph = self._paragraph(document, paragraph_index)
            getter = getattr(paragraph, "getPropertyValue", None)
            list_label = (
                getter("ListLabelString")
                if callable(getter)
                else getattr(paragraph, "ListLabelString", "")
            )
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "paragraph_index": paragraph_index,
                    "text": str(paragraph.String),
                    "list_label": str(list_label),
                },
            )
        if channel == "writer.document.text_slice":
            normalize = arguments.get("normalize_line_endings", False)
            table_fallback = arguments.get("table_fallback", True)
            normalization = arguments.get("normalization")
            if normalization is not None:
                if normalization != "crlf_to_lf":
                    raise ConnectorError("unsupported line-ending normalization")
                normalize = True
            line_endings = arguments.get("line_endings")
            if line_endings is not None:
                if line_endings != "normalize_to_lf":
                    raise ConnectorError("unsupported line-ending normalization")
                normalize = True
            start = arguments.get("start_offset", arguments.get("start"))
            end = arguments.get("end_offset", arguments.get("end"))
            length = arguments.get("length")
            if end is None and isinstance(start, int) and isinstance(length, int):
                end = start + length
            if not isinstance(normalize, bool):
                raise ConnectorError("normalize_line_endings must be boolean")
            if not isinstance(table_fallback, bool):
                raise ConnectorError("table_fallback must be boolean")
            if (
                isinstance(start, bool)
                or not isinstance(start, int)
                or start < 0
                or isinstance(end, bool)
                or not isinstance(end, int)
                or end < start
            ):
                raise ConnectorError("text slice offsets are invalid")
            value = str(document.Text.String)
            if not value and table_fallback:
                tables = document.getTextTables()
                names = list(tables.getElementNames())
                if len(names) == 1:
                    table = tables.getByName(names[0])
                    row_count = self._collection_count(table.getRows())
                    column_count = self._collection_count(table.getColumns())
                    cells = []
                    for row_index in range(1, row_count + 1):
                        for column_index in range(column_count):
                            number = column_index + 1
                            column_name = ""
                            while number:
                                number, remainder = divmod(number - 1, 26)
                                column_name = chr(65 + remainder) + column_name
                            cells.append(
                                str(table.getCellByName(f"{column_name}{row_index}").String)
                            )
                    value = "\n".join(cells)
            if normalize:
                value = value.replace("\r\n", "\n").replace("\r", "\n")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "substring": value[start:end],
                    "start_offset": start,
                    "end_offset": end,
                },
            )
        if channel == "writer.checkpoint.bundle":
            routes = arguments.get("routes")
            if not isinstance(routes, list) or not routes:
                raise ConnectorError("checkpoint observer bundle requires routes")
            states: dict[str, dict[str, Any]] = {}
            for route in routes:
                if not isinstance(route, Mapping):
                    raise ConnectorError("checkpoint observer route is invalid")
                checkpoint_id = route.get("checkpoint_id")
                observer = route.get("observer")
                source_projection = route.get("source_projection")
                connector_projection = route.get("connector_projection")
                observer_arguments = route.get("arguments")
                if (
                    not isinstance(checkpoint_id, str)
                    or checkpoint_id in states
                    or not isinstance(observer, str)
                    or observer == channel
                    or not isinstance(source_projection, str)
                    or not isinstance(connector_projection, str)
                    or not isinstance(observer_arguments, Mapping)
                ):
                    raise ConnectorError("checkpoint observer route is invalid")
                observed = self.observe(observer, observer_arguments)
                if not observed.passed or connector_projection not in observed.details:
                    raise ConnectorError(
                        f"checkpoint observer omitted {connector_projection}"
                    )
                states[checkpoint_id] = {
                    source_projection: observed.details[connector_projection]
                }
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "checkpoint_states": states},
            )
        if channel == "writer.document.embedded_objects":
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "count": self._collection_count(document.EmbeddedObjects),
                    "table_count": len(document.getTextTables().getElementNames()),
                },
            )
        if channel == "writer.document.barcode":
            object_index = int(arguments.get("draw_object_index", 0))
            draw_page = document.DrawPage
            if object_index < 0 or object_index >= self._collection_count(draw_page):
                return ConnectorRecord(
                    "observe",
                    True,
                    {
                        "channel": channel,
                        "exists": False,
                        "payload": None,
                        "error_correction": None,
                        "border": None,
                        "type": None,
                    },
                )
            shape = draw_page.getByIndex(object_index)
            properties = getattr(shape, "BarCodeProperties", None)
            if properties is None:
                raise ConnectorError("draw object exposes no BarCodeProperties")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "exists": True,
                    "payload": str(properties.Payload),
                    "error_correction": int(properties.ErrorCorrection),
                    "border": int(properties.Border),
                    "type": int(properties.Type),
                },
            )
        if channel == "writer.document.signature_line":
            object_index = int(arguments.get("draw_object_index", 0))
            draw_page = document.DrawPage
            projections = (
                "SignatureLineSuggestedSignerName",
                "SignatureLineSuggestedSignerTitle",
                "SignatureLineSuggestedSignerEmail",
                "SignatureLineCanAddComment",
                "SignatureLineShowSignDate",
                "SignatureLineSigningInstructions",
            )
            if object_index < 0 or object_index >= self._collection_count(draw_page):
                return ConnectorRecord(
                    "observe",
                    True,
                    {"channel": channel, "exists": False, **{name: None for name in projections}},
                )
            shape = draw_page.getByIndex(object_index)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "exists": True,
                    **{name: getattr(shape, name) for name in projections},
                },
            )
        if channel == "writer.document.bibliography_field":
            property_name = str(arguments.get("field_name", "LocalURL"))
            fields = document.TextFields.createEnumeration()
            values = []
            while fields.hasMoreElements():
                field = fields.nextElement()
                nested = getattr(field, "Fields", ())
                for item in nested:
                    if str(item.Name) == property_name:
                        values.append(str(item.Value))
            return ConnectorRecord(
                "observe", True, {"channel": channel, "values": values}
            )
        if channel == "writer.document.draw_page":
            draw_page = document.DrawPage
            object_count = self._collection_count(draw_page)
            details: dict[str, Any] = {
                "channel": channel,
                "object_count": object_count,
            }
            draw_page_index = int(arguments.get("draw_page_index", 0))
            if draw_page_index != 0:
                raise ConnectorError("Writer exposes exactly one draw page")
            shape_index_value = arguments.get(
                "shape_index", arguments.get("object_index")
            )
            if shape_index_value is not None:
                shape_index = int(shape_index_value)
                if shape_index < 0:
                    raise ConnectorError(
                        "shape_index must be non-negative"
                    )
                if shape_index >= object_count:
                    details["shape_index"] = shape_index
                    details["exists"] = False
                    details["anchor_type"] = None
                    return ConnectorRecord("observe", True, details)
                shape = draw_page.getByIndex(shape_index)
                details["shape_index"] = shape_index
                details["anchor_type"] = self._break_type_name(
                    shape.AnchorType
                )
            return ConnectorRecord("observe", True, details)
        if channel == "writer.document.shape":
            projection = arguments.get("projection")
            if projection not in {"size.width", "size.height", "line_width"}:
                raise ConnectorError("unsupported Writer shape projection")
            shape = self._writer_draw_shape(document, arguments)
            details = {"channel": channel, "projection": projection}
            if projection == "line_width":
                details["line_width"] = int(shape.LineWidth)
            else:
                size = shape.getSize()
                if projection == "size.width":
                    details["width"] = int(size.Width)
                else:
                    details["height"] = int(size.Height)
            return ConnectorRecord("observe", True, details)
        if channel == "writer.document.shape_text_geometry":
            shape = self._writer_draw_shape(document, arguments)
            get_text = getattr(shape, "getText", None)
            if not callable(get_text):
                raise ConnectorError("shape exposes no text frame")
            text_frame = get_text()
            shape_top = int(shape.getPropertyValue("VertOrientPosition"))
            frame_top = int(text_frame.getPropertyValue("VertOrientPosition"))
            shape_height = int(shape.getSize().Height)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "text_frame_top_is_above_shape_bottom": (
                        frame_top < shape_top + shape_height
                    ),
                },
            )
        if channel == "writer.document_index.end_paragraph_text":
            index_name = arguments.get("index_name")
            text = arguments.get("text")
            if not isinstance(index_name, str) or not index_name:
                raise ConnectorError("index_name must be a non-empty string")
            if not isinstance(text, str) or not text:
                raise ConnectorError("text must be a non-empty string")
            indexes = document.DocumentIndexes
            if not indexes.hasByName(index_name):
                raise ConnectorError(f"document index does not exist: {index_name}")
            document_index = indexes.getByName(index_name)
            cursor = document.Text.createTextCursor()
            cursor.gotoRange(document_index.getAnchor().getEnd(), False)
            cursor.gotoStartOfParagraph(True)
            paragraph_text = str(cursor.getString())
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "index_name": index_name,
                    "text": paragraph_text,
                    "contains_text": text in paragraph_text,
                },
            )
        if channel == "writer.paragraph.bullet_character":
            paragraph_index = int(arguments.get("paragraph_index", 0))
            level_index = int(arguments.get("level_index", 0))
            paragraph = self._paragraph(document, paragraph_index)
            rules = paragraph.getPropertyValue("NumberingRules")
            character = None
            if rules is not None:
                level = self._numbering_level(rules, level_index)
                character = next(
                    (
                        item.Value
                        for item in level
                        if item.Name == "BulletChar"
                    ),
                    None,
                )
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "paragraph_index": paragraph_index,
                    "level_index": level_index,
                    "bullet_character": character,
                    "codepoint": (
                        f"U+{ord(character):04X}"
                        if isinstance(character, str)
                        and len(character) == 1
                        else None
                    ),
                },
            )
        if channel == "document.script.resolution":
            if arguments.get("document_type") != "writer":
                raise ConnectorError("script observation currently requires Writer")
            command = str(arguments.get("command", ""))
            script = self._script(command)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "command": command,
                    "resolved": script is not None,
                    "script_uri": SCRIPT_URI % command,
                },
            )
        if channel == "writer.paragraph.classification":
            classification = str(arguments.get("classification", ""))
            record = self._classification_record(classification)
            intellectual_property_part = arguments.get("intellectual_property_part")
            display_text = (
                f"({intellectual_property_part}{record['abbreviation']})"
                if isinstance(intellectual_property_part, str)
                and intellectual_property_part
                else f"({record['abbreviation']})"
            )
            text = str(document.Text.String)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "classification": classification,
                    "abbreviation": record["abbreviation"],
                    "identifier": record["identifier"],
                    "text": text,
                    "text_slice": text[: len(display_text)],
                    "HeaderIsOn": self._standard_page_header_enabled(
                        document
                    ),
                },
            )
        if channel == "writer.document.table_count":
            names = document.getTextTables().getElementNames()
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "count": len(names),
                },
            )
        if channel == "writer.document.table_state":
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            table_index = int(arguments.get("table_index", arguments.get("table", 0)))
            if table_index < 0:
                raise ConnectorError("table_index must be non-negative")
            details: dict[str, Any] = {
                "channel": channel,
                "table_count": len(names),
                "table_index": table_index,
                "table_name": None,
                "rows": None,
                "columns": None,
                "cells": {},
            }
            if not names or table_index >= len(names):
                return ConnectorRecord("observe", True, details)
            table_name = names[table_index]
            table = tables.getByName(table_name)
            details["table_name"] = table_name
            details["rows"] = self._collection_count(table.getRows())
            details["columns"] = self._collection_count(table.getColumns())
            cell_names = arguments.get("cell_names", [])
            if not isinstance(cell_names, list) or not all(
                isinstance(value, str) and value for value in cell_names
            ):
                raise ConnectorError(
                    "table-state observation requires a list of cell_names"
                )
            details["cells"] = {
                cell_name: str(table.getCellByName(cell_name).String)
                for cell_name in cell_names
            }
            details["table"] = {
                "count": len(names),
                "table_index": table_index,
                "tables": [
                    {
                        "index": table_index,
                        "rows": details["rows"],
                        "columns": details["columns"],
                    }
                ],
                "cells": dict(details["cells"]),
            }
            return ConnectorRecord("observe", True, details)
        if channel == "writer.document.table_cell_background":
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            table_index = int(arguments.get("table", arguments.get("table_index", 0)))
            cell_name = str(arguments.get("cell", "A1"))
            if table_index < 0 or table_index >= len(names):
                return ConnectorRecord(
                    "observe",
                    True,
                    {"channel": channel, "exists": False, "background_color_hex": None},
                )
            cell = tables.getByName(names[table_index]).getCellByName(cell_name)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "exists": True,
                    "background_color_hex": f"{int(cell.BackColor) & 0xFFFFFF:06X}",
                },
            )
        if channel == "writer.document.table_background_rgb":
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError("table RGB observation requires one table")
            table = tables.getByName(names[0])
            color = int(table.getCellByName("A1").BackColor) & 0xFFFFFF
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "red": str((color >> 16) & 0xFF),
                    "green": str((color >> 8) & 0xFF),
                    "blue": str(color & 0xFF),
                },
            )
        if channel == "writer.document.table_general_properties":
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError("table properties observation requires one table")
            table = tables.getByName(names[0])
            getter = getattr(table, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("text table has no property getter")
            get_name = getattr(table, "getName", None)
            if not callable(get_name):
                raise ConnectorError("text table has no XNamed getter")
            details: dict[str, Any] = {
                "channel": channel,
                "name": str(get_name()),
                "alignment.free.checked": (
                    "true" if int(getter("HoriOrient")) == 0 else "false"
                ),
            }
            for projection, property_name in (
                ("width", "Width"),
                ("spacing.left", "LeftMargin"),
                ("spacing.right", "RightMargin"),
                ("spacing.above", "TopMargin"),
                ("spacing.below", "BottomMargin"),
            ):
                details[projection] = f"{int(getter(property_name)) / 1000.0:.2f} cm"
            return ConnectorRecord("observe", True, details)
        if channel == "writer.document.table_text_flow":
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError("table text-flow observation requires one table")
            table = tables.getByName(names[0])
            getter = getattr(table, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("text table has no property getter")
            break_type = getter("BreakType")
            break_name = str(getattr(break_type, "value", break_type))
            cell_names = list(table.getCellNames())
            if not cell_names:
                raise ConnectorError("table text-flow observation requires cells")
            cell = table.getCellByName(cell_names[0])
            details = {
                "channel": channel,
                "text_flow.break.selected": (
                    "true" if break_name != "NONE" else "false"
                ),
                "text_flow.break.column.checked": (
                    "true" if break_name.startswith("COLUMN_") else "false"
                ),
                "text_flow.keep_with_next.selected": (
                    "true" if bool(getter("KeepTogether")) else "false"
                ),
                "text_flow.repeat_heading.selected": (
                    "true" if bool(getter("RepeatHeadline")) else "false"
                ),
                "text_flow.text_orientation": (
                    "Vertical (bottom to top)"
                    if int(cell.WritingMode) == 5
                    else str(int(cell.WritingMode))
                ),
                "text_flow.vertical_alignment": (
                    "Bottom" if int(cell.VertOrient) == 3 else str(int(cell.VertOrient))
                ),
            }
            return ConnectorRecord("observe", True, details)
        if channel == "writer.document.table_border_options":
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if len(names) != 1:
                raise ConnectorError("table border observation requires one table")
            table = tables.getByName(names[0])
            getter = getattr(table, "getPropertyValue", None)
            if not callable(getter):
                raise ConnectorError("text table has no property getter")
            selected = bool(getter("CollapsingBorders"))
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "merge_adjacent_line_styles_selected": (
                        "true" if selected else "false"
                    ),
                },
            )
        if channel == "writer.document.table_cell_list":
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            table_index = int(arguments.get("table", arguments.get("table_index", 0)))
            cell_names = arguments.get("cell_names", [])
            if (
                table_index < 0
                or table_index >= len(names)
                or not isinstance(cell_names, list)
                or not all(isinstance(name, str) and name for name in cell_names)
            ):
                return ConnectorRecord(
                    "observe", True, {"channel": channel, "cells": []}
                )
            table = tables.getByName(names[table_index])
            cells = []
            for name in cell_names:
                match = re.fullmatch(r"([A-Z]+)([1-9][0-9]*)", name)
                if match is None:
                    raise ConnectorError("table cell name is invalid")
                cells.append(
                    {
                        "row": int(match.group(2)),
                        "column": match.group(1),
                        "value": str(table.getCellByName(name).String),
                    }
                )
            return ConnectorRecord(
                "observe", True, {"channel": channel, "cells": cells}
            )
        if channel == "writer.document.table_structure_format":
            table_index = int(arguments.get("table_index", 0))
            table = self._table(document, table_index)
            rows = self._collection_count(table.getRows())
            columns = self._collection_count(table.getColumns())
            axis = arguments.get("axis")
            baseline_rows = arguments.get("baseline_rows")
            baseline_columns = arguments.get("baseline_columns")
            dimension_delta = arguments.get("dimension_delta")
            if (
                axis not in {"row", "column"}
                or isinstance(baseline_rows, bool)
                or not isinstance(baseline_rows, int)
                or isinstance(baseline_columns, bool)
                or not isinstance(baseline_columns, int)
                or dimension_delta not in {-1, 1}
            ):
                raise ConnectorError("table structure observer arguments are invalid")
            current_dimension = rows if axis == "row" else columns
            baseline_dimension = baseline_rows if axis == "row" else baseline_columns
            if current_dimension == baseline_dimension:
                cell_name = str(arguments.get("pre_cell", ""))
                phase = "pre"
            elif current_dimension == baseline_dimension + dimension_delta:
                cell_name = str(arguments.get("post_cell", ""))
                phase = "post"
            else:
                raise ConnectorError("table structure dimension is outside the transition")
            if re.fullmatch(r"[A-Z]+[1-9][0-9]*", cell_name) is None:
                raise ConnectorError("table structure observer cell is invalid")
            try:
                cell = table.getCellByName(cell_name)
            except Exception as error:
                raise ConnectorError(
                    f"table structure verification cell does not exist: {cell_name}"
                ) from error
            cursor_factory = getattr(cell, "createTextCursor", None)
            cursor = cursor_factory() if callable(cursor_factory) else cell
            getter = getattr(cursor, "getPropertyValue", None)
            weight = (
                getter("CharWeight")
                if callable(getter)
                else getattr(cursor, "CharWeight", None)
            )
            if isinstance(weight, bool) or not isinstance(weight, (int, float)):
                raise ConnectorError("table verification cell has no character weight")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "table_index": table_index,
                    "cell": cell_name,
                    "phase": phase,
                    "rows": rows,
                    "columns": columns,
                    "font_style": "Bold" if float(weight) >= 150.0 else "Regular",
                },
            )
        if channel == "writer.document.table_pagination":
            table_index = int(arguments.get("table_index", 0))
            table = self._table(document, table_index)
            getter = getattr(table, "getPropertyValue", None)
            break_type = (
                getter("BreakType") if callable(getter) else getattr(table, "BreakType", None)
            )
            page_style = (
                getter("PageDescName")
                if callable(getter)
                else getattr(table, "PageDescName", None)
            )
            style_name = (
                getter("TableTemplateName")
                if callable(getter)
                else getattr(table, "TableTemplateName", None)
            )
            break_name = str(getattr(break_type, "value", break_type))
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "table_index": table_index,
                    "page_break_enabled": (
                        break_name not in {"", "NONE"} or bool(str(page_style or ""))
                    ),
                    "page_style_enabled": bool(str(page_style or "")),
                    "style_name": str(style_name or ""),
                },
            )
        if channel == "writer.document.table_projection":
            tables = document.getTextTables()
            names = list(tables.getElementNames())
            if not names:
                return ConnectorRecord(
                    "observe", True, {"channel": channel, "count": 0, "row_count": 0, "cells": []}
                )
            if len(names) != 1:
                raise ConnectorError("table projection requires one unambiguous table")
            table = tables.getByName(names[0])
            rows = self._collection_count(table.getRows())
            columns = self._collection_count(table.getColumns())
            cells = []
            requested = arguments.get("cell_names")
            if requested is not None:
                if not isinstance(requested, list) or not all(
                    isinstance(name, str) and re.fullmatch(r"[A-Z]+[1-9][0-9]*", name)
                    for name in requested
                ):
                    raise ConnectorError("cell_names must contain valid addresses")
                for name in requested:
                    match = re.fullmatch(r"([A-Z]+)([1-9][0-9]*)", name)
                    column = 0
                    for character in match.group(1):
                        column = column * 26 + ord(character) - 64
                    row = int(match.group(2))
                    cells.append(
                        {"row": row, "column": column, "value": str(table.getCellByName(name).String)}
                    )
            else:
                for row in range(1, rows + 1):
                    for column in range(1, columns + 1):
                        value = str(table.getCellByPosition(column - 1, row - 1).String)
                        if value:
                            cells.append({"row": row, "column": column, "value": value})
            return ConnectorRecord(
                "observe",
                True,
                {"channel": channel, "count": 1, "row_count": rows, "cells": cells},
            )
        if channel == "writer.document.endnote_count":
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "count": self._collection_count(document.Endnotes),
                },
            )
        if channel == "writer.document.note_count":
            note_type = arguments.get("note_type")
            collection = {
                "footnote": document.Footnotes,
                "endnote": document.Endnotes,
            }.get(note_type)
            if collection is None:
                raise ConnectorError("note_type must be footnote or endnote")
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "note_type": note_type,
                    "count": self._collection_count(collection),
                },
            )
        if channel == "writer.document.note_state":
            note_type = arguments.get("note_type")
            collection_name = arguments.get("collection")
            if note_type is None and isinstance(collection_name, str):
                note_type = collection_name.lower().removesuffix("s")
            collection = {
                "footnote": document.Footnotes,
                "endnote": document.Endnotes,
            }.get(note_type)
            if collection is None:
                raise ConnectorError(
                    "note_state requires note_type or collection for footnotes/endnotes"
                )
            count = self._collection_count(collection)
            index = arguments.get("index", 0)
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ConnectorError("note index must be a non-negative integer")
            exists = index < count
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "note_type": note_type,
                    "count": count,
                    "index": index,
                    "exists": exists,
                    "text": (
                        str(collection.getByIndex(index).String)
                        if exists
                        else None
                    ),
                },
            )
        if channel == "writer.document.table_layout":
            table_index = int(arguments.get("table_index", 0))
            table = self._table(document, table_index)
            controller = document.getCurrentController()
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "table_index": table_index,
                    "rows_count": self._collection_count(table.getRows()),
                    "columns_count": self._collection_count(
                        table.getColumns()
                    ),
                    "page_count": int(controller.PageCount),
                    "repeat_headline": bool(table.RepeatHeadline),
                    "header_row_count": int(table.HeaderRowCount),
                },
            )
        if channel == "writer.document.tracked_changes":
            text = str(document.Text.String)
            return ConnectorRecord(
                "observe",
                True,
                {
                    "channel": channel,
                    "text": text,
                    "text_slice": text,
                    "pending_count": self._collection_count(
                        document.Redlines
                    ),
                },
            )
        if channel == "writer.document.draw_object_properties":
            object_index = int(arguments.get("object_index", 0))
            property_paths = arguments.get("property_paths")
            if not isinstance(property_paths, list):
                raise ConnectorError(
                    "draw-object observation requires property_paths"
                )
            state = observe_document_object_properties(
                document,
                collection="draw_page",
                object_index=object_index,
                property_paths=property_paths,
            )
            return ConnectorRecord("observe", True, state)
        raise ConnectorError(f"Unsupported observation channel: {channel}")

    def export_artifact(self, path: Path) -> ConnectorRecord:
        document = self._require_document()
        uno = self._load_uno()
        path = path.resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        filter_property = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
        filter_property.Name = "FilterName"
        filter_property.Value = "writer8"
        overwrite_property = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
        overwrite_property.Name = "Overwrite"
        overwrite_property.Value = True
        document.storeToURL(
            uno.systemPathToFileUrl(str(path)),
            (filter_property, overwrite_property),
        )
        return ConnectorRecord(
            "export_artifact", True, {"path": str(path), "format": "odt"}
        )

    @staticmethod
    def _close_document(document: Any) -> None:
        close = getattr(document, "close", None)
        if callable(close):
            close(True)
            return
        dispose = getattr(document, "dispose", None)
        if callable(dispose):
            dispose()

    def teardown(self) -> ConnectorRecord:
        closed = False
        for source in reversed(self._dde_source_documents):
            self._close_document(source)
        dde_sources_closed = len(self._dde_source_documents)
        self._dde_source_documents.clear()
        if self.document is not None and self.owns_document:
            self._close_document(self.document)
            closed = True
        self.document = None
        self.owns_document = False
        self._seed_artifact_path = None
        if self._seed_bundle is not None:
            self._seed_bundle.cleanup()
            self._seed_bundle = None
        if self._operation_bundle is not None:
            self._operation_bundle.cleanup()
            self._operation_bundle = None
        return ConnectorRecord(
            "teardown",
            True,
            {
                "document_closed": closed,
                "dde_sources_closed": dde_sources_closed,
            },
        )


__all__ = [
    "ALIGNMENTS",
    "CLASSIFICATION_META_FILE",
    "CLASSIFICATION_META_TYPE",
    "LibreOfficeUNOConnector",
    "NUMBERING_TYPE_CHAR_SPECIAL",
    "SCRIPT_URI",
]
