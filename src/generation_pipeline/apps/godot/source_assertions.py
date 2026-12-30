from __future__ import annotations

from typing import Any, Callable


def _approximately_equal(actual: Any, expected: Any, abs_tol: float) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return abs(float(actual) - float(expected)) <= abs_tol
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _approximately_equal(left, right, abs_tol)
            for left, right in zip(actual, expected)
        )
    if isinstance(actual, dict) and isinstance(expected, dict):
        return set(actual) == set(expected) and all(
            _approximately_equal(actual[key], expected[key], abs_tol)
            for key in actual
        )
    return actual == expected


def evaluate_source_assertion(
    observer: dict[str, Any],
    assertion: dict[str, Any],
    resolver: Callable[[Any, str], Any],
) -> dict[str, Any]:
    path = str(assertion["json_path"])
    has_equals = "equals" in assertion
    has_approximately = "approximately" in assertion
    is_absent = assertion.get("absent") is True
    if sum((has_equals, has_approximately, is_absent)) != 1:
        raise ValueError("source assertion requires exactly one of equals, approximately, or absent=true")
    abs_tol = assertion.get("abs_tol", 1e-6)
    if has_approximately and (not isinstance(abs_tol, (int, float)) or isinstance(abs_tol, bool) or abs_tol <= 0):
        raise ValueError("approximately assertion requires a positive numeric abs_tol")
    expected: Any = assertion["equals"] if has_equals else assertion["approximately"] if has_approximately else {"absent": True}
    try:
        actual = resolver(observer, path)
    except (KeyError, IndexError) as exc:
        return {
            "json_path": path,
            "expected": expected,
            "actual": None,
            "passed": is_absent,
            "error": None if is_absent else f"{type(exc).__name__}: {exc}",
        }
    except (TypeError, ValueError) as exc:
        return {
            "json_path": path,
            "expected": expected,
            "actual": None,
            "passed": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
    return {
        "json_path": path,
        "expected": expected,
        "actual": actual,
        "passed": actual == expected if has_equals else _approximately_equal(actual, expected, float(abs_tol)) if has_approximately else False,
        "error": None,
    }
