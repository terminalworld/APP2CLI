from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Iterable


SOURCE_BASES = ("app/actions", "app/core", "app/gegl", "app/operations", "app/text", "app/pdb")
_FUNCTION_RE = re.compile(
    r"(?m)^[ \t]*(?:static\s+)?(?:[A-Za-z_]\w*[ \t\n*]+)+(?P<name>[A-Za-z_]\w*)\s*"
    r"\((?P<params>[^;{}]*)\)\s*\{"
)
_CALL_RE = re.compile(r"(?<![\w])(?P<token>[A-Za-z_]\w*)\s*\(")
_NON_FUNCTIONS = {"if", "for", "while", "switch", "catch"}
_NON_CALLS = _NON_FUNCTIONS | {"return", "sizeof", "G_CALLBACK", "G_N_ELEMENTS"}


@dataclass(frozen=True)
class GimpFunction:
    symbol: str
    parameters: str
    path: str
    start_line: int
    end_line: int
    body: str

    def public(self) -> dict[str, object]:
        return {
            "symbol": self.symbol,
            "parameters": self.parameters,
            "path": self.path,
            "start_line": self.start_line,
            "end_line": self.end_line,
        }


def stable_id(prefix: str, *parts: object) -> str:
    digest = hashlib.sha256("\x1f".join(map(str, parts)).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}.{digest}"


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def matching_delimiter(text: str, opening: int, left: str = "{", right: str = "}") -> int:
    depth = 0
    quote = None
    escaped = False
    index = opening
    while index < len(text):
        char = text[index]
        nxt = text[index + 1] if index + 1 < len(text) else ""
        if escaped:
            escaped = False
        elif quote and char == "\\":
            escaped = True
        elif quote and char == quote:
            quote = None
        elif not quote and char in {'"', "'"}:
            quote = char
        elif not quote and char == "/" and nxt == "/":
            newline = text.find("\n", index + 2)
            index = len(text) if newline < 0 else newline
        elif not quote and char == "/" and nxt == "*":
            closing = text.find("*/", index + 2)
            index = len(text) if closing < 0 else closing + 1
        elif not quote and char == left:
            depth += 1
        elif not quote and char == right:
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return len(text) - 1


def iter_direct_braces(text: str, opening: int, closing: int):
    depth = 0
    quote = None
    index = opening + 1
    while index < closing:
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in {'"', "'"}:
            quote = char
        elif char == "{":
            if depth == 0:
                end = matching_delimiter(text, index)
                yield index, end
                index = end
            else:
                depth += 1
        index += 1


def split_arguments(text: str) -> list[str]:
    result = []
    start = 0
    depths = {"(": 0, "{": 0, "[": 0}
    pairs = {")": "(", "}": "{", "]": "["}
    quote = None
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in {'"', "'"}:
            quote = char
        elif char in depths:
            depths[char] += 1
        elif char in pairs:
            depths[pairs[char]] -= 1
        elif char == "," and all(value == 0 for value in depths.values()):
            result.append(text[start:index].strip())
            start = index + 1
        index += 1
    result.append(text[start:].strip())
    return result


def iter_source_files(source_root: str | Path) -> Iterable[Path]:
    root = Path(source_root).resolve()
    for relative in SOURCE_BASES:
        base = root / relative
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix.lower() in {".c", ".h"}:
                yield path


def extract_functions(source_root: str | Path) -> list[GimpFunction]:
    root = Path(source_root).resolve()
    records = []
    for path in iter_source_files(root):
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        occupied: list[tuple[int, int]] = []
        for match in _FUNCTION_RE.finditer(text):
            if match.group("name") in _NON_FUNCTIONS or any(start <= match.start() < end for start, end in occupied):
                continue
            opening = text.find("{", match.start(), match.end())
            closing = matching_delimiter(text, opening)
            occupied.append((match.start(), closing + 1))
            records.append(
                GimpFunction(
                    symbol=match.group("name"),
                    parameters=" ".join(match.group("params").split()),
                    path=relative,
                    start_line=line_number(text, match.start()),
                    end_line=line_number(text, closing),
                    body=text[opening + 1 : closing],
                )
            )
    return sorted(records, key=lambda record: (record.path, record.start_line, record.symbol))


def function_calls(function: GimpFunction) -> list[dict[str, object]]:
    records = []
    for match in _CALL_RE.finditer(function.body):
        token = match.group("token")
        if token in _NON_CALLS:
            continue
        closing = function.body.find(")", match.end())
        records.append(
            {
                "token": token,
                "line": function.start_line + function.body.count("\n", 0, match.start()),
                "expression": function.body[match.start() : closing + 1].strip() if closing >= 0 else token,
            }
        )
    return records
