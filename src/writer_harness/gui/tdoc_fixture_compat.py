from __future__ import annotations

from pathlib import Path
import shutil


class TDOCFixtureError(RuntimeError):
    pass


def _safe_relative_fixture(file_name: str) -> Path:
    fixture = Path(file_name)
    if (
        not file_name
        or fixture.is_absolute()
        or any(part in {"", ".", ".."} for part in fixture.parts)
    ):
        raise TDOCFixtureError(f"unsafe TDOC fixture path: {file_name!r}")
    return fixture


def _source_local_data_directory(source_test_path: Path, core_root: Path) -> Path | None:
    source = source_test_path.resolve()
    core = core_root.resolve()
    try:
        source.relative_to(core)
    except ValueError as error:
        raise TDOCFixtureError(
            f"source GUI Test is outside the LibreOffice tree: {source}"
        ) from error
    for parent in source.parents:
        if parent == core.parent:
            break
        candidate = parent / "data"
        if candidate.is_dir():
            return candidate
        if parent == core:
            break
    return None


def resolve_tdoc_fixture(
    file_name: str,
    *,
    core_root: Path,
    source_test_path: Path,
) -> Path:
    fixture = _safe_relative_fixture(file_name)
    local_data = _source_local_data_directory(source_test_path, core_root)
    if local_data is not None:
        candidate = local_data / fixture
        if candidate.is_file():
            return candidate.resolve()

    matches = sorted(
        path.resolve()
        for path in core_root.glob("*/qa/uitest/data/**/" + fixture.as_posix())
        if path.is_file()
    )
    if not matches:
        raise TDOCFixtureError(
            f"TDOC fixture not found for {source_test_path}: {file_name}"
        )
    if len(matches) != 1:
        raise TDOCFixtureError(
            f"TDOC fixture is ambiguous for {source_test_path}: "
            f"{file_name}: {len(matches)} matches"
        )
    return matches[0]


def copy_tdoc_fixture(
    file_name: str,
    *,
    core_root: Path,
    source_test_path: Path,
    output_dir: Path,
) -> str:
    fixture = _safe_relative_fixture(file_name)
    source = resolve_tdoc_fixture(
        file_name,
        core_root=core_root,
        source_test_path=source_test_path,
    )
    destination = (output_dir / "tdoc_fixtures" / fixture).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return str(destination)
