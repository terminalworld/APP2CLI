from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Iterable


CPP_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp"}

_MEMBER_FUNCTION_RE = re.compile(
    r"(?m)^[ \t]*(?:[^;{}()=\n]*?[ \t])?[*& \t]*"
    r"(?P<class>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)::"
    r"(?P<method>~?[A-Za-z_]\w*)\s*"
    r"\((?P<params>[^;{}]*)\)\s*"
    r"(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?(?:final\s*)?\{"
)
_FREE_FUNCTION_RE = re.compile(
    r"(?m)^[ \t]*(?P<prefix>(?:(?:static|inline|extern|constexpr|consteval)\s+)*"
    r"[A-Za-z_][\w:<>, \t*&]*?[ \t*&])"
    r"(?P<method>[A-Za-z_]\w*)\s*\((?P<params>[^;{}]*)\)\s*"
    r"(?:noexcept\s*)?\{"
)
_CALL_RE = re.compile(
    r"(?<![\w])(?P<token>[A-Za-z_]\w*(?:(?:::|->|\.)[A-Za-z_]\w*)*)\s*\("
)
_CALLABLE_RE = re.compile(r"&(?P<symbol>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+)")
_LAMBDA_START_RE = re.compile(
    r"(?:(?:auto|const\s+auto)\s+(?P<name>[A-Za-z_]\w*)\s*=\s*)?"
    r"\[[^\]]*\]\s*(?:\([^;{}]*\))?\s*(?:mutable\s*)?(?:->[^{}]+)?\{"
)

_NON_FUNCTIONS = {
    "if", "for", "while", "switch", "catch", "return", "sizeof", "alignof",
    "static_assert", "emit", "connect", "disconnect",
}
_NON_CALLS = {
    "alignas", "alignof", "asm", "catch", "decltype", "delete", "do", "for",
    "if", "new", "return", "sizeof", "static_assert", "switch", "throw",
    "typeid", "while",
}


@dataclass(frozen=True)
class ObsSourceFunction:
    symbol: str
    class_name: str | None
    method: str
    parameters: str
    path: str
    start_line: int
    end_line: int
    start_offset: int
    body_start_offset: int
    end_offset: int
    text: str
    body: str

    def public(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "class_name": self.class_name,
            "method": self.method,
            "parameters": self.parameters,
            "path": self.path,
            "start_line": self.start_line,
            "end_line": self.end_line,
        }


def stable_id(prefix: str, *parts: object) -> str:
    payload = "\x1f".join(str(part) for part in parts).encode("utf-8")
    return f"{prefix}_{hashlib.sha256(payload).hexdigest()[:16]}"


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def matching_brace(text: str, opening: int) -> int:
    depth = 0
    in_string = False
    in_char = False
    escaped = False
    index = opening
    while index < len(text):
        char = text[index]
        nxt = text[index + 1] if index + 1 < len(text) else ""
        if escaped:
            escaped = False
        elif char == "\\" and (in_string or in_char):
            escaped = True
        elif not in_char and char == '"':
            in_string = not in_string
        elif not in_string and char == "'":
            in_char = not in_char
        elif not in_string and not in_char and char == "/" and nxt == "/":
            newline = text.find("\n", index + 2)
            index = len(text) if newline < 0 else newline
        elif not in_string and not in_char and char == "/" and nxt == "*":
            closing = text.find("*/", index + 2)
            index = len(text) if closing < 0 else closing + 1
        elif not in_string and not in_char:
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return index
        index += 1
    return len(text) - 1


def matching_parenthesis(text: str, opening: int) -> int:
    depth = 0
    in_string = False
    escaped = False
    for index in range(opening, len(text)):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\" and in_string:
            escaped = True
        elif char == '"':
            in_string = not in_string
        elif not in_string and char == "(":
            depth += 1
        elif not in_string and char == ")":
            depth -= 1
            if depth == 0:
                return index
    return len(text) - 1


def iter_source_files(source_root: str | Path) -> Iterable[Path]:
    root = Path(source_root).resolve()
    bases = [root / "frontend", root / "plugins/frontend-tools"]
    seen: set[Path] = set()
    for base in bases:
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix.lower() in CPP_SUFFIXES and path not in seen:
                seen.add(path)
                yield path


def extract_functions(
    source_root: str | Path,
) -> tuple[list[ObsSourceFunction], dict[str, str]]:
    root = Path(source_root).resolve()
    functions: list[ObsSourceFunction] = []
    texts: dict[str, str] = {}
    for path in iter_source_files(root):
        relative = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        texts[relative] = text
        matches: list[tuple[re.Match[str], str | None, str]] = []
        for match in _MEMBER_FUNCTION_RE.finditer(text):
            matches.append((match, match.group("class"), match.group("method")))
        for match in _FREE_FUNCTION_RE.finditer(text):
            method = match.group("method")
            if method not in _NON_FUNCTIONS:
                matches.append((match, None, method))
        occupied: list[tuple[int, int]] = []
        for match, class_name, method in sorted(matches, key=lambda item: item[0].start()):
            if any(start <= match.start() < end for start, end in occupied):
                continue
            opening = text.find("{", match.start(), match.end())
            if opening < 0:
                continue
            closing = matching_brace(text, opening)
            occupied.append((match.start(), closing + 1))
            symbol = f"{class_name}::{method}" if class_name else method
            functions.append(
                ObsSourceFunction(
                    symbol=symbol,
                    class_name=class_name,
                    method=method,
                    parameters=" ".join(match.group("params").split()),
                    path=relative,
                    start_line=line_number(text, match.start()),
                    end_line=line_number(text, closing),
                    start_offset=match.start(),
                    body_start_offset=opening + 1,
                    end_offset=closing,
                    text=text,
                    body=text[opening + 1 : closing],
                )
            )
    functions.sort(key=lambda item: (item.path, item.start_line, item.symbol))
    return functions, texts


def function_calls(function: ObsSourceFunction) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []
    seen: set[tuple[int, str]] = set()
    lambdas = lambda_ranges(function)
    for match in _CALL_RE.finditer(function.body):
        token = match.group("token")
        method = re.split(r"::|->|\.", token)[-1]
        if method in _NON_CALLS:
            continue
        absolute = function.body_start_offset + match.start()
        containing_lambda = next(
            (
                item
                for item in lambdas
                if int(item["start_offset"]) <= absolute <= int(item["end_offset"])
            ),
            None,
        )
        key = (absolute, token)
        if key in seen:
            continue
        seen.add(key)
        opening = function.text.find("(", absolute, function.end_offset)
        closing = matching_parenthesis(function.text, opening) if opening >= 0 else absolute
        calls.append(
            {
                "token": token,
                "method": method,
                "path": function.path,
                "line": line_number(function.text, absolute),
                "offset": absolute,
                "expression": function.text[absolute : closing + 1].strip(),
                "inside_lambda": containing_lambda is not None,
                "lambda_name": containing_lambda.get("name") if containing_lambda else None,
            }
        )
    for match in _CALLABLE_RE.finditer(function.body):
        symbol = match.group("symbol")
        absolute = function.body_start_offset + match.start()
        containing_lambda = next(
            (
                item
                for item in lambdas
                if int(item["start_offset"]) <= absolute <= int(item["end_offset"])
            ),
            None,
        )
        calls.append(
            {
                "token": symbol,
                "method": symbol.rsplit("::", 1)[-1],
                "path": function.path,
                "line": line_number(function.text, absolute),
                "offset": absolute,
                "expression": symbol,
                "callable_reference": True,
                "inside_lambda": containing_lambda is not None,
                "lambda_name": containing_lambda.get("name") if containing_lambda else None,
            }
        )
    calls.sort(key=lambda item: (int(item["line"]), str(item["token"])))
    return calls


def lambda_ranges(function: ObsSourceFunction) -> list[dict[str, object]]:
    result = []
    for match in _LAMBDA_START_RE.finditer(function.body):
        absolute_start = function.body_start_offset + match.start()
        opening = function.text.find(
            "{", absolute_start, function.body_start_offset + match.end()
        )
        if opening < 0:
            continue
        closing = matching_brace(function.text, opening)
        result.append(
            {
                "name": match.group("name"),
                "start_offset": absolute_start,
                "body_start_offset": opening + 1,
                "end_offset": closing,
                "start_line": line_number(function.text, absolute_start),
                "end_line": line_number(function.text, closing),
            }
        )
    return result


def containing_function(
    functions: Iterable[ObsSourceFunction], path: str, line: int
) -> ObsSourceFunction | None:
    candidates = [
        function
        for function in functions
        if function.path == path and function.start_line <= line <= function.end_line
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda item: item.end_line - item.start_line)
