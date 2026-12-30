from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Callable


MARKER_NAME = "basic_bootstrap_removed.txt"
DISPATCH_MARKER_NAME = "macro_dispatch_returned.txt"


def _remote_basic_libraries(pipe_name: str) -> Any:
    if not pipe_name:
        raise ValueError("bootstrap cleanup requires a frozen pipe name")
    from scriptforge import CreateScriptService, ScriptForge

    ScriptForge(pipe=pipe_name)
    basic = CreateScriptService("ScriptForge.Basic")
    return basic.GlobalScope.BasicLibraries()


def require_bootstrap_removed(
    output_dir: Path,
    *,
    pipe_name: str,
    timeout_seconds: float = 3.0,
    poll_seconds: float = 0.05,
    library_provider: Callable[[str], Any] = _remote_basic_libraries,
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = time.sleep,
) -> dict[str, Any]:
    if timeout_seconds < 0:
        raise ValueError("bootstrap cleanup timeout cannot be negative")
    if poll_seconds <= 0:
        raise ValueError("bootstrap cleanup poll interval must be positive")
    output_dir = output_dir.resolve()
    dispatch_marker = output_dir / DISPATCH_MARKER_NAME
    marker = output_dir / MARKER_NAME
    deadline = monotonic() + timeout_seconds
    while True:
        if dispatch_marker.is_file():
            value = dispatch_marker.read_text(encoding="utf-8").strip()
            if value != "macro_dispatch_returned":
                raise RuntimeError("invalid Basic macro dispatch marker")
            break
        if monotonic() >= deadline:
            raise RuntimeError(
                "Basic macro return was not verified before bootstrap cleanup"
            )
        sleep(poll_seconds)

    libraries = library_provider(pipe_name)
    if not libraries.isLibraryLoaded("Standard"):
        libraries.loadLibrary("Standard")
    standard = libraries.getByName("Standard")
    was_present = bool(standard.hasByName("GuiCliLauncher"))
    if was_present:
        standard.removeByName("GuiCliLauncher")
    libraries.storeLibraries()
    if standard.hasByName("GuiCliLauncher"):
        raise RuntimeError("Basic bootstrap module remained after storeLibraries")

    marker.write_text("basic_bootstrap_removed\n", encoding="utf-8")
    return {
        "schema_version": 2,
        "passed": True,
        "dispatch_marker": str(dispatch_marker),
        "marker": str(marker),
        "module_was_present": was_present,
        "basis": "injected_module_removed_after_macro_return_via_remote_container",
    }
