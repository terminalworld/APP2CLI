from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any

from generation_pipeline.gui_case_capsules import validate_case_capsules


_SAFE_RUN_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_COUNTS = {
    "tests_run": re.compile(r"(?m)^Tests run:\s*(\d+)\s*$"),
    "tests_failed": re.compile(r"(?m)^Tests failed:\s*(\d+)(?:/\d+)?\s*$"),
    "tests_errors": re.compile(r"(?m)^Tests errors:\s*(\d+)(?:/\d+)?\s*$"),
}


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _load_case(capsule_root: Path, case_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    case_dir = capsule_root / "cases" / case_id
    manifest = _read_json(case_dir / "MANIFEST.json")
    context = _read_json(case_dir / "CONTEXT.json")
    return manifest, context


def parse_uitest_counts(output: str) -> dict[str, int | None]:
    return {
        name: int(match.group(1)) if (match := pattern.search(output)) else None
        for name, pattern in _COUNTS.items()
    }


def _prepare_run(
    capsule_root: Path,
    run_id: str,
    case_id: str,
    backend: str,
    source_root: Path,
    lo_app: Path | None,
) -> tuple[Path, Path]:
    if not _SAFE_RUN_ID.fullmatch(run_id):
        raise ValueError("run ID must use lowercase letters, digits, '.', '_' or '-'")
    run_root = capsule_root / "runs" / run_id
    case_root = run_root / "cases" / case_id
    if case_root.exists():
        raise FileExistsError(f"case result already exists: {case_root}")
    run_root.mkdir(parents=True, exist_ok=True)
    config_path = run_root / "RUN_CONFIG.json"
    config = {
        "schema_version": 1,
        "run_id": run_id,
        "backend": backend,
        "source_root": str(source_root),
        "lo_app": str(lo_app) if lo_app else None,
    }
    if config_path.exists() and _read_json(config_path) != config:
        raise ValueError(f"run configuration differs from existing {config_path}")
    if not config_path.exists():
        _write_json(config_path, config)
    case_root.mkdir(parents=True)
    return run_root, case_root


def _resolved_definitions(
    source_root: Path, manifest: dict[str, Any]
) -> list[str]:
    definitions: list[str] = []
    for item in manifest["official_uitest"]["definitions"]:
        value = (
            str(source_root / item["source_path"])
            if "source_path" in item
            else item["value"]
        )
        definitions.append(f"{item['name']}={value}")
    return definitions


def _installed_command(
    *,
    source_root: Path,
    lo_app: Path,
    profile: Path,
    source_path: Path,
    oneprocess: bool,
) -> list[str]:
    from writer_harness.gui.upstream_uitest import (
        build_command,
    )

    command = build_command(source_root, lo_app, profile, source_path)
    if not oneprocess:
        command.remove("--oneprocess")
    return command


def _run_installed_linux(
    *,
    manifest: dict[str, Any],
    source_root: Path,
    lo_app: Path,
    case_root: Path,
    timeout_seconds: float,
) -> tuple[list[str], str, int, bool]:
    from writer_harness.gui.upstream_uitest import (
        build_environment,
        terminate_group,
        user_session_environment,
    )

    source_path = source_root / manifest["source"]["path"]
    profile = case_root / "profile"
    profile_user = profile / "user"
    profile_user.mkdir(parents=True)
    shutil.copy2(
        source_root / "qadevOOo/qa/registrymodifications.xcu",
        profile_user / "registrymodifications.xcu",
    )
    selector = manifest["official_uitest"]["selector"]
    environment = build_environment(
        source_root,
        lo_app,
        case_root,
        selector,
        session_environment=user_session_environment(),
        definitions=_resolved_definitions(source_root, manifest),
    )
    command = _installed_command(
        source_root=source_root,
        lo_app=lo_app,
        profile=profile,
        source_path=source_path,
        oneprocess=manifest["official_uitest"]["oneprocess"],
    )
    process = subprocess.Popen(
        command,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    timed_out = False
    try:
        output, _ = process.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
        terminate_group(process)
        output, _ = process.communicate()
    return command, output, int(process.returncode), timed_out


def _run_official_make(
    *,
    manifest: dict[str, Any],
    source_root: Path,
    timeout_seconds: float,
) -> tuple[list[str], str, int, bool]:
    official = manifest["official_uitest"]
    command = [
        "make",
        official["make_target"],
        f"UITEST_TEST_NAME={official['selector']}",
    ]
    timed_out = False
    try:
        completed = subprocess.run(
            command,
            cwd=source_root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout_seconds,
        )
        output = completed.stdout
        returncode = completed.returncode
    except subprocess.TimeoutExpired as error:
        timed_out = True
        output = (error.stdout or "") + (error.stderr or "")
        returncode = 124
    return command, output, returncode, timed_out


def run_case(
    *,
    capsule_root: Path,
    source_root: Path,
    case_id: str,
    run_id: str,
    backend: str,
    lo_app: Path | None,
    timeout_seconds: float,
    validation_done: bool = False,
) -> dict[str, Any]:
    capsule_root = capsule_root.resolve()
    source_root = source_root.resolve()
    if not validation_done:
        validation = validate_case_capsules(
            capsule_root=capsule_root, source_root=source_root
        )
        if validation["status"] != "pass":
            raise ValueError(
                "capsule validation failed: " + "; ".join(validation["errors"][:5])
            )
    manifest, _ = _load_case(capsule_root, case_id)
    if timeout_seconds <= 0:
        raise ValueError("timeout must be positive")
    if backend == "installed-linux" and lo_app is None:
        raise ValueError("installed-linux requires --lo-app")
    run_root, case_root = _prepare_run(
        capsule_root, run_id, case_id, backend, source_root, lo_app
    )
    if backend == "installed-linux":
        command, output, returncode, timed_out = _run_installed_linux(
            manifest=manifest,
            source_root=source_root,
            lo_app=lo_app.resolve(),
            case_root=case_root,
            timeout_seconds=timeout_seconds,
        )
    elif backend == "official-make":
        command, output, returncode, timed_out = _run_official_make(
            manifest=manifest,
            source_root=source_root,
            timeout_seconds=timeout_seconds,
        )
    else:
        raise ValueError(f"unsupported backend: {backend}")
    counts = parse_uitest_counts(output)
    passed = (
        not timed_out
        and returncode == 0
        and counts == {"tests_run": 1, "tests_failed": 0, "tests_errors": 0}
    )
    result = {
        "schema_version": 1,
        "run_id": run_id,
        "case_id": case_id,
        "backend": backend,
        "selector": manifest["official_uitest"]["selector"],
        "passed": passed,
        "timed_out": timed_out,
        "returncode": returncode,
        **counts,
        "command": command,
    }
    (case_root / "UITEST.log").write_text(output, encoding="utf-8")
    _write_json(case_root / "RESULT.json", result)
    with (run_root / "TERMINAL_LEDGER.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n")
    return result


def _batch_summary(
    *,
    run_id: str,
    case_ids: list[str],
    run_root: Path,
    elapsed_seconds: float,
) -> dict[str, Any]:
    results = []
    for case_id in case_ids:
        path = run_root / "cases" / case_id / "RESULT.json"
        if path.is_file():
            results.append(_read_json(path))
    complete = len(results) == len(case_ids)
    infrastructure_errors = sum(
        item.get("terminal_kind") == "infrastructure_error" for item in results
    )
    return {
        "schema_version": 1,
        "run_id": run_id,
        "execution": "serial",
        "status": (
            "complete_with_infrastructure_errors"
            if complete and infrastructure_errors
            else "complete"
            if complete
            else "running"
        ),
        "total": len(case_ids),
        "completed": len(results),
        "passed": sum(item.get("passed") is True for item in results),
        "failed": sum(
            item.get("passed") is False
            and item.get("terminal_kind", "test_result") == "test_result"
            for item in results
        ),
        "timed_out": sum(item.get("timed_out") is True for item in results),
        "infrastructure_errors": infrastructure_errors,
        "elapsed_seconds": round(elapsed_seconds, 3),
    }


def run_batch(
    *,
    capsule_root: Path,
    source_root: Path,
    run_id: str,
    backend: str,
    lo_app: Path | None,
    timeout_seconds: float,
) -> dict[str, Any]:
    capsule_root = capsule_root.resolve()
    source_root = source_root.resolve()
    validation = validate_case_capsules(
        capsule_root=capsule_root, source_root=source_root
    )
    if validation["status"] != "pass":
        raise ValueError(
            "capsule validation failed: " + "; ".join(validation["errors"][:5])
        )
    if backend == "installed-linux" and lo_app is None:
        raise ValueError("installed-linux requires --lo-app")
    index = _read_json(capsule_root / "CASE_INDEX.json")
    case_ids = [item["case_id"] for item in index["cases"]]
    run_root = capsule_root / "runs" / run_id
    started = time.monotonic()
    for position, case_id in enumerate(case_ids, start=1):
        result_path = run_root / "cases" / case_id / "RESULT.json"
        if result_path.is_file():
            result = _read_json(result_path)
            print(
                f"[{position}/{len(case_ids)}] {case_id}: "
                f"resume-{('pass' if result.get('passed') else 'fail')}"
            )
            continue
        incomplete = result_path.parent
        if incomplete.exists():
            shutil.rmtree(incomplete)
        try:
            result = run_case(
                capsule_root=capsule_root,
                source_root=source_root,
                case_id=case_id,
                run_id=run_id,
                backend=backend,
                lo_app=lo_app,
                timeout_seconds=timeout_seconds,
                validation_done=True,
            )
        except Exception as error:
            run_root.mkdir(parents=True, exist_ok=True)
            incomplete.mkdir(parents=True, exist_ok=True)
            result = {
                "schema_version": 1,
                "run_id": run_id,
                "case_id": case_id,
                "backend": backend,
                "terminal_kind": "infrastructure_error",
                "passed": False,
                "timed_out": False,
                "error_type": type(error).__name__,
                "error": str(error),
            }
            _write_json(result_path, result)
            with (run_root / "TERMINAL_LEDGER.jsonl").open(
                "a", encoding="utf-8"
            ) as stream:
                stream.write(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n")
        state = "pass" if result.get("passed") else result.get(
            "terminal_kind", "fail"
        )
        print(f"[{position}/{len(case_ids)}] {case_id}: {state}", flush=True)
        progress = _batch_summary(
            run_id=run_id,
            case_ids=case_ids,
            run_root=run_root,
            elapsed_seconds=time.monotonic() - started,
        )
        _write_json(run_root / "BATCH_PROGRESS.json", progress)
    summary = _batch_summary(
        run_id=run_id,
        case_ids=case_ids,
        run_root=run_root,
        elapsed_seconds=time.monotonic() - started,
    )
    _write_json(run_root / "BATCH_PROGRESS.json", summary)
    _write_json(run_root / "BATCH_SUMMARY.json", summary)
    return summary


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--capsule-root",
        type=Path,
        default=Path(sys.argv[0]).resolve().parent,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("list")
    show = subparsers.add_parser("show")
    show.add_argument("case_id")
    validate = subparsers.add_parser("validate")
    validate.add_argument("--source-root", type=Path)
    run = subparsers.add_parser("run")
    run.add_argument("--case-id", required=True)
    run.add_argument("--run-id", required=True)
    run.add_argument("--source-root", type=Path, required=True)
    run.add_argument(
        "--backend", choices=("installed-linux", "official-make"), required=True
    )
    run.add_argument("--lo-app", type=Path)
    run.add_argument("--timeout-seconds", type=float, default=120.0)
    batch = subparsers.add_parser("batch")
    batch.add_argument("--run-id", required=True)
    batch.add_argument("--source-root", type=Path, required=True)
    batch.add_argument(
        "--backend", choices=("installed-linux", "official-make"), required=True
    )
    batch.add_argument("--lo-app", type=Path)
    batch.add_argument("--timeout-seconds", type=float, default=120.0)
    return parser


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    capsule_root = args.capsule_root.resolve()
    try:
        if args.command == "list":
            index = _read_json(capsule_root / "CASE_INDEX.json")
            for item in index["cases"]:
                print(f"{item['case_id']}\t{item['selector']}")
            return 0
        if args.command == "show":
            manifest, context = _load_case(capsule_root, args.case_id)
            print(json.dumps({"manifest": manifest, "context": context}, indent=2))
            return 0
        if args.command == "validate":
            result = validate_case_capsules(
                capsule_root=capsule_root, source_root=args.source_root
            )
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["status"] == "pass" else 1
        if args.command == "batch":
            result = run_batch(
                capsule_root=capsule_root,
                source_root=args.source_root,
                run_id=args.run_id,
                backend=args.backend,
                lo_app=args.lo_app,
                timeout_seconds=args.timeout_seconds,
            )
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["status"] == "complete" else 1
        result = run_case(
            capsule_root=capsule_root,
            source_root=args.source_root,
            case_id=args.case_id,
            run_id=args.run_id,
            backend=args.backend,
            lo_app=args.lo_app,
            timeout_seconds=args.timeout_seconds,
        )
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result["passed"] else 1
    except (FileNotFoundError, FileExistsError, OSError, ValueError) as error:
        parser.error(str(error))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
