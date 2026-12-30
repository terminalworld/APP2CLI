from __future__ import annotations

from typing import Any


class ContractError(ValueError):
    pass


JSON_SCALAR_SCHEMA: dict[str, Any] = {
    "anyOf": [
        {"type": "string"},
        {"type": "integer"},
        {"type": "number"},
        {"type": "boolean"},
        {"type": "null"},
    ]
}


SEMANTIC_IR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "cases"],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "cases": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "case_id",
                    "source_test",
                    "operation",
                    "obligations",
                    "command",
                    "unsupported",
                ],
                "properties": {
                    "case_id": {"type": "string"},
                    "source_test": {"type": "string"},
                    "operation": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["name", "arguments"],
                        "properties": {
                            "name": {"type": "string"},
                            "arguments": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["name", "value"],
                                    "properties": {
                                        "name": {"type": "string"},
                                        "value": JSON_SCALAR_SCHEMA,
                                    },
                                },
                            },
                        },
                    },
                    "obligations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "expected", "source"],
                            "properties": {
                                "name": {"type": "string"},
                                "expected": JSON_SCALAR_SCHEMA,
                                "source": {"type": "string"},
                            },
                        },
                    },
                    "command": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["argv", "confidence", "rationale"],
                        "properties": {
                            "argv": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                            "confidence": {"type": "number"},
                            "rationale": {"type": "string"},
                        },
                    },
                    "unsupported": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
            },
        },
    },
}


ASSERTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["obligation", "path", "expected"],
    "properties": {
        "obligation": {"type": "string"},
        "path": {"type": "string"},
        "expected": JSON_SCALAR_SCHEMA,
    },
}


CLI_TEST_SPEC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["schema_version", "cases"],
    "properties": {
        "schema_version": {"type": "integer", "const": 1},
        "cases": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "case_id",
                    "setup_argv",
                    "action_argv",
                    "cli_assertions",
                    "export_argv",
                    "artifact_assertions",
                ],
                "properties": {
                    "case_id": {"type": "string"},
                    "setup_argv": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "action_argv": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "cli_assertions": {
                        "type": "array",
                        "items": ASSERTION_SCHEMA,
                    },
                    "export_argv": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "artifact_assertions": {
                        "type": "array",
                        "items": ASSERTION_SCHEMA,
                    },
                },
            },
        },
    },
}


def require_mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ContractError(f"{label} must be an object")
    return value


def require_list(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise ContractError(f"{label} must be an array")
    return value


def require_string_list(value: Any, label: str) -> list[str]:
    items = require_list(value, label)
    if not all(isinstance(item, str) for item in items):
        raise ContractError(f"{label} must contain only strings")
    return items


def expected_by_case(static_report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        case["case_id"]: {
            obligation["name"]: obligation["expected"]
            for obligation in case["obligations"]
        }
        for case in static_report["cases"]
    }


def _require_exact_case_ids(
    cases: list[dict[str, Any]], expected: dict[str, dict[str, Any]], label: str
) -> None:
    ids = [case.get("case_id") for case in cases]
    if len(ids) != len(set(ids)):
        raise ContractError(f"{label} contains duplicate case identifiers")
    if set(ids) != set(expected):
        raise ContractError(
            f"{label} cases {sorted(ids)} do not match source cases "
            f"{sorted(expected)}"
        )


def validate_semantic_ir(
    semantic_ir: dict[str, Any],
    static_report: dict[str, Any],
    cli_catalog: dict[str, Any],
) -> None:
    semantic_ir = require_mapping(semantic_ir, "semantic_ir")
    if semantic_ir.get("schema_version") != 1:
        raise ContractError("semantic_ir.schema_version must equal 1")
    cases = require_list(semantic_ir.get("cases"), "semantic_ir.cases")
    expected = expected_by_case(static_report)
    source_tests = {
        case["case_id"]: case["source_test"] for case in static_report["cases"]
    }
    writer_commands = set(
        cli_catalog["groups"]["writer"]["commands"].keys()
    )
    _require_exact_case_ids(cases, expected, "semantic_ir")
    for case in cases:
        case_id = case["case_id"]
        if case.get("source_test") != source_tests[case_id]:
            raise ContractError(f"semantic_ir.{case_id} changed source_test")
        obligations = require_list(
            case.get("obligations"), f"semantic_ir.{case_id}.obligations"
        )
        actual = {item.get("name"): item.get("expected") for item in obligations}
        if actual != expected[case_id]:
            raise ContractError(
                f"semantic_ir.{case_id} changed source obligations: "
                f"expected {expected[case_id]!r}, got {actual!r}"
            )
        command = require_mapping(
            case.get("command"), f"semantic_ir.{case_id}.command"
        )
        argv = require_string_list(
            command.get("argv"), f"semantic_ir.{case_id}.command.argv"
        )
        if not argv:
            raise ContractError(f"semantic_ir.{case_id} has no CLI command")
        if len(argv) < 4 or argv[:3] != ["--project", "{project}", "writer"]:
            raise ContractError(
                f"semantic_ir.{case_id} action must start exactly with "
                "['--project', '{project}', 'writer']; the runtime supplies "
                "the Python interpreter and module"
            )
        if argv[3] not in writer_commands:
            raise ContractError(
                f"semantic_ir.{case_id} selected unknown Writer command "
                f"{argv[3]!r}"
            )
        unsupported = require_string_list(
            case.get("unsupported"), f"semantic_ir.{case_id}.unsupported"
        )
        if unsupported:
            raise ContractError(
                f"semantic_ir.{case_id} has unsupported obligations: {unsupported}"
            )


def _assertion_values(
    assertions: Any, label: str
) -> tuple[dict[str, Any], dict[str, str]]:
    values: dict[str, Any] = {}
    paths: dict[str, str] = {}
    for index, assertion in enumerate(require_list(assertions, label)):
        assertion = require_mapping(assertion, f"{label}[{index}]")
        obligation = assertion.get("obligation")
        path = assertion.get("path")
        if not isinstance(obligation, str) or not isinstance(path, str):
            raise ContractError(f"{label}[{index}] needs string obligation/path")
        if obligation in values:
            raise ContractError(f"{label} repeats obligation {obligation!r}")
        values[obligation] = assertion.get("expected")
        paths[obligation] = path
    return values, paths


def validate_cli_test_spec(
    test_spec: dict[str, Any],
    static_report: dict[str, Any],
    semantic_ir: dict[str, Any],
) -> None:
    test_spec = require_mapping(test_spec, "test_spec")
    if test_spec.get("schema_version") != 1:
        raise ContractError("test_spec.schema_version must equal 1")
    cases = require_list(test_spec.get("cases"), "test_spec.cases")
    expected = expected_by_case(static_report)
    _require_exact_case_ids(cases, expected, "test_spec")
    ir_commands = {
        case["case_id"]: case["command"]["argv"]
        for case in semantic_ir["cases"]
    }
    for case in cases:
        case_id = case["case_id"]
        setup = require_string_list(
            case.get("setup_argv"), f"test_spec.{case_id}.setup_argv"
        )
        action = require_string_list(
            case.get("action_argv"), f"test_spec.{case_id}.action_argv"
        )
        export = require_string_list(
            case.get("export_argv"), f"test_spec.{case_id}.export_argv"
        )
        if setup[:2] != ["document", "new"]:
            raise ContractError(
                f"{case_id}: setup must start with ['document', 'new']; "
                "the runtime supplies the interpreter/module"
            )
        if "--project" in setup:
            raise ContractError(
                f"{case_id}: setup cannot open a project before creating it"
            )
        if not _has_option_value(setup, ("-o", "--output"), "{project}"):
            raise ContractError(f"{case_id}: setup must write to {{project}}")
        if not _has_option_value(setup, ("--type",), "writer"):
            raise ContractError(f"{case_id}: setup must create a Writer document")
        if action != ir_commands[case_id]:
            raise ContractError(
                f"{case_id}: action command diverged from semantic alignment"
            )
        if export[:5] != [
            "--project",
            "{project}",
            "export",
            "render",
            "{artifact}",
        ]:
            raise ContractError(
                f"{case_id}: export must start with --project {{project}} "
                "export render {artifact}"
            )
        if not _has_option_value(export, ("-p", "--preset"), "odt"):
            raise ContractError(f"{case_id}: export must select the ODT preset")
        if "--overwrite" not in export:
            raise ContractError(f"{case_id}: export must allow artifact overwrite")
        if "{project}" not in setup or "{project}" not in action:
            raise ContractError(f"{case_id}: project placeholder is required")
        if "{project}" not in export or "{artifact}" not in export:
            raise ContractError(f"{case_id}: export placeholders are required")
        cli_values, cli_paths = _assertion_values(
            case.get("cli_assertions"), f"test_spec.{case_id}.cli_assertions"
        )
        artifact_values, artifact_paths = _assertion_values(
            case.get("artifact_assertions"),
            f"test_spec.{case_id}.artifact_assertions",
        )
        if cli_values != expected[case_id]:
            raise ContractError(
                f"{case_id}: CLI assertions do not exactly preserve obligations"
            )
        if artifact_values != expected[case_id]:
            raise ContractError(
                f"{case_id}: artifact assertions do not exactly preserve obligations"
            )
        expected_cli_paths = {
            name: "type" if name == "semantic_type" else name
            for name in expected[case_id]
        }
        expected_artifact_paths = {
            name: name for name in expected[case_id]
        }
        if cli_paths != expected_cli_paths:
            raise ContractError(f"{case_id}: CLI assertion paths are invalid")
        if artifact_paths != expected_artifact_paths:
            raise ContractError(f"{case_id}: artifact assertion paths are invalid")


def _has_option_value(
    argv: list[str], option_names: tuple[str, ...], expected: str
) -> bool:
    for index, value in enumerate(argv[:-1]):
        if value in option_names and argv[index + 1] == expected:
            return True
    return False
