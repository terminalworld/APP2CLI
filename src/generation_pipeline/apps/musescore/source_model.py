from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Iterable


CPP_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hpp"}
SOURCE_BASES = ("mscore", "libmscore", "importexport", "global", "msynth", "synthesizer")

_MEMBER_RE = re.compile(
    r"(?m)^[ \t]*(?:[^;{}()=\n]*?[ \t])?[*& \t]*"
    r"(?P<class>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)::"
    r"(?P<method>~?[A-Za-z_]\w*)\s*\((?P<params>[^;{}]*)\)\s*"
    r"(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?(?:final\s*)?\{"
)
_FREE_RE = re.compile(
    r"(?m)^[ \t]*(?P<prefix>(?:(?:static|inline|extern|constexpr)\s+)*"
    r"[A-Za-z_][\w:<>, \t*&]*?[ \t*&])(?P<method>[A-Za-z_]\w*)\s*"
    r"\((?P<params>[^;{}]*)\)\s*(?:noexcept\s*)?\{"
)
_CALL_RE = re.compile(r"(?<![\w])(?P<token>[A-Za-z_]\w*(?:(?:::|->|\.)[A-Za-z_]\w*)*)\s*\(")
_NON_FUNCTIONS = {"if", "for", "while", "switch", "catch"}
_NON_CALLS = _NON_FUNCTIONS | {"return", "sizeof", "emit", "connect", "disconnect", "new", "delete"}


@dataclass(frozen=True)
class MusescoreFunction:
    symbol: str
    class_name: str | None
    method: str
    parameters: str
    path: str
    start_line: int
    end_line: int
    body_start_offset: int
    body: str
    text: str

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
    digest = hashlib.sha256("\x1f".join(map(str, parts)).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}.{digest}"


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def matching_brace(text: str, opening: int) -> int:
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
        elif not quote and char == "{":
            depth += 1
        elif not quote and char == "}":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return len(text) - 1


def iter_direct_braces(text: str, opening: int, closing: int):
    index = opening + 1
    while index < closing:
        if text[index] == "{":
            child_closing = matching_brace(text, index)
            yield index, child_closing
            index = child_closing + 1
        else:
            index += 1


def iter_source_files(source_root: str | Path) -> Iterable[Path]:
    root = Path(source_root).resolve()
    for name in SOURCE_BASES:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix.lower() in CPP_SUFFIXES:
                yield path


def extract_functions(source_root: str | Path) -> list[MusescoreFunction]:
    root = Path(source_root).resolve()
    functions = []
    for path in iter_source_files(root):
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        matches = []
        matches.extend((match, match.group("class"), match.group("method")) for match in _MEMBER_RE.finditer(text))
        matches.extend(
            (match, None, match.group("method"))
            for match in _FREE_RE.finditer(text)
            if match.group("method") not in _NON_FUNCTIONS
        )
        occupied = []
        for match, class_name, method in sorted(matches, key=lambda item: item[0].start()):
            if any(start <= match.start() < end for start, end in occupied):
                continue
            opening = text.find("{", match.start(), match.end())
            if opening < 0:
                continue
            closing = matching_brace(text, opening)
            occupied.append((match.start(), closing + 1))
            functions.append(
                MusescoreFunction(
                    symbol=f"{class_name}::{method}" if class_name else method,
                    class_name=class_name,
                    method=method,
                    parameters=" ".join(match.group("params").split()),
                    path=relative,
                    start_line=line_number(text, match.start()),
                    end_line=line_number(text, closing),
                    body_start_offset=opening + 1,
                    body=text[opening + 1 : closing],
                    text=text,
                )
            )
    return sorted(functions, key=lambda item: (item.path, item.start_line, item.symbol))


def calls_in_text(text: str, *, base_line: int = 1) -> list[dict[str, object]]:
    calls = []
    for match in _CALL_RE.finditer(text):
        token = match.group("token")
        method = re.split(r"::|->|\.", token)[-1]
        if method in _NON_CALLS:
            continue
        calls.append(
            {
                "token": token,
                "method": method,
                "line": base_line + text.count("\n", 0, match.start()),
                "expression": text[match.start() : text.find(")", match.end()) + 1].strip(),
            }
        )
    return calls


def function_calls(function: MusescoreFunction) -> list[dict[str, object]]:
    return calls_in_text(function.body, base_line=function.start_line)
