from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Iterable


CPP_SUFFIXES = {".cpp", ".h"}

_FUNCTION_RE = re.compile(
    r"(?m)^[ \t]*(?:[^;{}()=\n]*?[ \t])?[*& \t]*"
    r"(?P<class>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)::"
    r"(?P<method>~?[A-Za-z_]\w*)\s*"
    r"\((?P<params>[^;{}]*)\)\s*"
    r"(?:const\s*)?(?:noexcept\s*)?(?:override\s*)?\{"
)
_CALL_RE = re.compile(
    r"(?<![\w])(?P<token>[A-Za-z_]\w*(?:(?:::|->|\.)[A-Za-z_]\w*)*)\s*\("
)
_CALLABLE_RE = re.compile(r"&(?P<symbol>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)+)")
_CASE_RE = re.compile(r"\b(?:case\s+(?P<case>[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)|(?P<default>default))\s*:")
_IF_CONSTANT_RE = re.compile(
    r"\b(?:if|else\s+if)\s*\([^{};]{0,240}?"
    r"(?:==|!=)\s*(?P<constant>[A-Z][A-Z0-9_]*(?:::[A-Z][A-Z0-9_]*)*)"
    r"[^{};]{0,240}?\)\s*\{"
)

_NON_CALLS = {
    "alignas", "alignof", "asm", "catch", "decltype", "delete", "do",
    "for", "if", "new", "return", "sizeof", "static_assert", "switch",
    "throw", "typeid", "while",
}

_CONDITION_RANGE_CACHE: dict[
    tuple[str, int, int, str, int, str, str],
    tuple[tuple[int, int, str], ...],
] = {}


@dataclass(frozen=True)
class SourceFunction:
    symbol: str
    class_name: str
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


def line_number(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def column_number(text: str, offset: int) -> int:
    newline = text.rfind("\n", 0, offset)
    return offset - newline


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


def iter_editor_source_files(source_root: str | Path) -> Iterable[Path]:
    root = Path(source_root).resolve()
    editor = root / "editor"
    if not editor.is_dir():
        raise FileNotFoundError(f"Godot editor source is missing: {editor}")

    bases = [editor]
    modules = root / "modules"
    if modules.is_dir():
        bases.extend(path for path in sorted(modules.glob("*/editor")) if path.is_dir())

    seen: set[Path] = set()
    for base in bases:
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix in CPP_SUFFIXES and path not in seen:
                seen.add(path)
                yield path


def extract_functions(source_root: str | Path) -> tuple[list[SourceFunction], dict[str, str]]:
    root = Path(source_root).resolve()
    functions: list[SourceFunction] = []
    texts: dict[str, str] = {}
    for path in iter_editor_source_files(root):
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        texts[relative] = text
        for match in _FUNCTION_RE.finditer(text):
            opening = text.find("{", match.start(), match.end())
            if opening < 0:
                continue
            closing = matching_brace(text, opening)
            class_name = match.group("class")
            method = match.group("method")
            functions.append(
                SourceFunction(
                    symbol=f"{class_name}::{method}",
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


def containing_function(
    functions: Iterable[SourceFunction], path: str, offset: int
) -> SourceFunction | None:
    candidates = [
        function
        for function in functions
        if function.path == path and function.start_offset <= offset <= function.end_offset
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda item: item.end_offset - item.start_offset)


def function_calls(function: SourceFunction) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []
    for match in _CALL_RE.finditer(function.body):
        token = match.group("token")
        method = re.split(r"::|->|\.", token)[-1]
        if method in _NON_CALLS or token.isupper():
            continue
        absolute = function.body_start_offset + match.start()
        calls.append(
            {
                "token": token,
                "method": method,
                "path": function.path,
                "line": line_number(function.text, absolute),
                "offset": absolute,
                "control_scopes": list(control_scopes(function, absolute)),
            }
        )
    for match in _CALLABLE_RE.finditer(function.body):
        symbol = match.group("symbol")
        absolute = function.body_start_offset + match.start()
        calls.append(
            {
                "token": symbol,
                "method": symbol.rsplit("::", 1)[-1],
                "path": function.path,
                "line": line_number(function.text, absolute),
                "offset": absolute,
                "control_scopes": list(control_scopes(function, absolute)),
                "callable_reference": True,
            }
        )
    calls.sort(key=lambda item: (int(item["line"]), str(item["token"])))
    return calls


def resolve_call(
    caller: SourceFunction,
    call: dict[str, object],
    functions: Iterable[SourceFunction],
) -> list[SourceFunction]:
    token = str(call["token"])
    method = str(call["method"])
    pool = list(functions)
    qualified = token.replace("->", "::").replace(".", "::")

    if "::" in token and not ("->" in token or "." in token):
        exact = [item for item in pool if item.symbol == token]
        if exact:
            return exact

    same_class = [
        item
        for item in pool
        if item.class_name == caller.class_name and item.method == method
    ]
    if len(same_class) == 1:
        return same_class

    if qualified.startswith("this::"):
        local = [item for item in pool if item.class_name == caller.class_name and item.method == method]
        if local:
            return local

    same_file = [item for item in pool if item.path == caller.path and item.method == method]
    if len(same_file) == 1:
        return same_file

    global_matches = [item for item in pool if item.method == method]
    return global_matches if len(global_matches) == 1 else []


def case_scopes(function: SourceFunction, absolute_offset: int) -> tuple[str, ...]:
    relative = absolute_offset - function.body_start_offset
    if relative < 0 or relative > len(function.body):
        return ()
    candidates = [match for match in _CASE_RE.finditer(function.body, 0, relative)]
    if not candidates:
        return ()
    latest = candidates[-1]
    token = latest.group("case") or "default"
    prefix = function.body[: latest.start()]
    case_depth = prefix.count("{") - prefix.count("}")
    suffix = function.body[latest.end() : relative]
    depth = case_depth
    for char in suffix:
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < case_depth:
                return ()

    group = [f"case:{token}"]
    cursor = latest
    for previous in reversed(candidates[:-1]):
        between = function.body[previous.end() : cursor.start()]
        between = re.sub(r"//[^\n]*|/\*.*?\*/|\[\[fallthrough\]\]\s*;", "", between, flags=re.DOTALL)
        if between.strip():
            break
        previous_token = previous.group("case") or "default"
        group.append(f"case:{previous_token}")
        cursor = previous
    return tuple(reversed(group))


def case_scope(function: SourceFunction, absolute_offset: int) -> str | None:
    scopes = case_scopes(function, absolute_offset)
    return scopes[-1] if scopes else None


def control_scopes(function: SourceFunction, absolute_offset: int) -> tuple[str, ...]:
    scopes = list(case_scopes(function, absolute_offset))
    relative = absolute_offset - function.body_start_offset
    if relative < 0 or relative > len(function.body):
        return tuple(scopes)
    cache_key = (
        function.path,
        function.start_line,
        function.end_line,
        function.symbol,
        len(function.body),
        function.body[:128],
        function.body[-128:],
    )
    ranges = _CONDITION_RANGE_CACHE.get(cache_key)
    if ranges is None:
        built = []
        for match in _IF_CONSTANT_RE.finditer(function.body):
            opening = function.body.find("{", match.start(), match.end())
            if opening < 0:
                continue
            built.append(
                (
                    opening,
                    matching_brace(function.body, opening),
                    f"condition:{match.group('constant')}",
                )
            )
        ranges = tuple(built)
        _CONDITION_RANGE_CACHE[cache_key] = ranges
    for opening, closing, scope in ranges:
        if opening < relative <= closing:
            scopes.append(scope)
    return tuple(dict.fromkeys(scopes))


def source_snippet(text: str, line: int, radius: int = 0) -> str:
    lines = text.splitlines()
    start = max(0, line - 1 - radius)
    end = min(len(lines), line + radius)
    return "\n".join(item.strip() for item in lines[start:end])[:600]
