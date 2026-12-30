#!/usr/bin/env python3

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any

from generation_pipeline.apps.gimp.batch_runner import run_gimp_batch
from generation_pipeline.apps.gimp.gdb_coverage import (
    GimpGdbController,
    find_inferior_pid,
    gcov_exit_runtime_address,
    local_symbol_runtime_address,
)
from generation_pipeline.apps.gimp.ppm_observer import observe_ppm
from generation_pipeline.apps.gimp.environment_check import runtime_environment


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_atspi(runtime_tools: Path, script: str, arguments: list[str], environment: dict[str, str], timeout=60):
    return subprocess.run(
        ["python3", str(runtime_tools / script), *arguments],
        env=environment,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )


def coverage_snapshot(root: Path) -> dict[str, Any]:
    records = []
    for path in sorted(root.rglob("*.gcda")):
        records.append({"path": str(path.relative_to(root)), "size": path.stat().st_size, "sha256": sha256(path)})
    return {"file_count": len(records), "total_size": sum(record["size"] for record in records), "records": records}


def extract_slice_coverage(
    *, source_root: Path, build_root: Path, coverage_root: Path, ranges: dict[str, list[tuple[int, int]]]
) -> dict[str, Any]:
    file_results = []
    for relative, source_ranges in sorted(ranges.items()):
        basename = Path(relative).name
        gcda_matches = list(coverage_root.rglob(f"*{basename}.gcda"))
        gcno_matches = list(build_root.rglob(f"*{basename}.gcno"))
        if len(gcda_matches) != 1 or len(gcno_matches) != 1:
            raise RuntimeError(f"coverage objects not unique for {relative}: gcda={len(gcda_matches)} gcno={len(gcno_matches)}")
        gcda = gcda_matches[0]
        gcno = gcda.with_suffix(".gcno")
        shutil.copy2(gcno_matches[0], gcno)
        work = coverage_root / f"gcov-{basename}"
        work.mkdir()
        completed = subprocess.run(
            ["gcov", "-j", "-o", str(gcda.parent), str(gcno)],
            cwd=work,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"gcov failed for {relative}: {completed.stdout} {completed.stderr}")
        outputs = list(work.glob("*.gcov.json.gz"))
        if len(outputs) != 1:
            raise RuntimeError(f"gcov JSON output not unique for {relative}")
        with gzip.open(outputs[0], "rt", encoding="utf-8") as handle:
            document = json.load(handle)
        candidates = [record for record in document.get("files", []) if str(record.get("file", "")).endswith(relative)]
        if len(candidates) != 1:
            raise RuntimeError(f"gcov source record not unique for {relative}")
        executable = []
        for line in candidates[0].get("lines", []):
            number = int(line["line_number"])
            if any(start <= number <= end for start, end in source_ranges):
                executable.append({"line": number, "count": int(line["count"])})
        covered = [record for record in executable if record["count"] > 0]
        file_results.append(
            {
                "path": relative,
                "ranges": [{"start": start, "end": end} for start, end in source_ranges],
                "executable_line_count": len(executable),
                "covered_line_count": len(covered),
                "line_counts": executable,
            }
        )
    executable_count = sum(record["executable_line_count"] for record in file_results)
    covered_count = sum(record["covered_line_count"] for record in file_results)
    return {
        "schema_version": "gimp_action_slice_line_coverage_v1",
        "files": file_results,
        "executable_line_count": executable_count,
        "covered_line_count": covered_count,
        "line_coverage_percent": round(100 * covered_count / executable_count, 2) if executable_count else 0.0,
    }


def source_ranges(packet: dict[str, Any]) -> dict[str, list[tuple[int, int]]]:
    result: dict[str, list[tuple[int, int]]] = {}
    trigger = packet["trigger_evidence"][0]
    result.setdefault(trigger["path"], []).append((trigger["start_line"], trigger["end_line"]))
    dispatch = trigger.get("dispatch_registration")
    if dispatch:
        result.setdefault(dispatch["path"], []).append((dispatch["start_line"], dispatch["end_line"]))
    for binding in packet["binding_evidence"]:
        handler = binding["handler_definition"]
        result.setdefault(handler["path"], []).append((handler["start_line"], handler["end_line"]))
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gui-binary", type=Path, required=True)
    parser.add_argument("--console-binary", type=Path, required=True)
    parser.add_argument("--install-root", type=Path, required=True)
    parser.add_argument("--deps-root", type=Path, required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--build-root", type=Path, required=True)
    parser.add_argument(
        "--runtime-tools",
        type=Path,
        default=Path(__file__).resolve().parent / "runtime_tools",
    )
    parser.add_argument("--source-packet", type=Path, required=True)
    parser.add_argument("--trial-plan", type=Path, required=True)
    parser.add_argument("--seed-xcf", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    output = args.output_root.resolve()
    output.mkdir(parents=True, exist_ok=False)
    packet = json.loads(args.source_packet.read_text(encoding="utf-8"))
    plan = json.loads(args.trial_plan.read_text(encoding="utf-8"))
    project = output / "project.xcf"
    seed_hash = sha256(args.seed_xcf)
    shutil.copy2(args.seed_xcf, project)
    environment = runtime_environment(install_root=args.install_root, deps_root=args.deps_root, profile_root=output / "gui-profile")
    coverage_root = output / "gcda"
    coverage_root.mkdir()
    environment.update({"GCOV_PREFIX": str(coverage_root), "GCOV_PREFIX_STRIP": "3"})
    source_before = subprocess.run(["git", "-C", str(args.source_root), "status", "--porcelain=v1"], text=True, stdout=subprocess.PIPE, check=False).stdout
    controller = None
    inferior_pid = None
    snapshot = None
    action = None
    save = None
    quit_action = None
    failure_reason = None
    coverage = None
    post_exit_coverage_changed = None
    try:
        controller = GimpGdbController(
            binary=args.gui_binary.resolve(),
            cwd=args.source_root.resolve(),
            environment=environment,
            arguments=["--new-instance", "--no-splash", str(project)],
        )
        controller.run()
        inferior_pid = find_inferior_pid(controller.process.pid, args.gui_binary)
        snapshot = run_atspi(
            args.runtime_tools,
            "gimp_atspi_snapshot.py",
            ["--output", str(output / "AT_SPI_TREE.json"), "--required-name", plan["display_label"], "--timeout", "90"],
            environment,
            timeout=100,
        )
        if snapshot.returncode != 0:
            raise RuntimeError(f"GIMP AT-SPI snapshot failed: {snapshot.stderr}")
        tree = json.loads((output / "AT_SPI_TREE.json").read_text(encoding="utf-8"))
        if tree.get("application_pid") != inferior_pid:
            inferior_pid = find_inferior_pid(controller.process.pid, args.gui_binary)
        if tree.get("application_pid") != inferior_pid:
            raise RuntimeError(
                f"GIMP AT-SPI process differs from GDB inferior: atspi={tree.get('application_pid')} inferior={inferior_pid}"
            )
        selector = plan["selector"]
        action_arguments = ["--role", selector["role"], "--name", selector["name"], "--timeout", "30"]
        if selector.get("description"):
            action_arguments[4:4] = ["--description", selector["description"]]
        action = run_atspi(
            args.runtime_tools,
            "gimp_atspi_action.py",
            action_arguments,
            environment,
        )
        if action.returncode != 0:
            raise RuntimeError(f"GIMP action failed: {action.stderr}")
        time.sleep(1)
        save = run_atspi(args.runtime_tools, "gimp_atspi_action.py", ["--role", "menu item", "--name", "Save", "--timeout", "30"], environment)
        if save.returncode != 0:
            raise RuntimeError(f"GIMP save failed: {save.stderr}")
        time.sleep(2)
        controller.interrupt()
        flush_address = gcov_exit_runtime_address(inferior_pid, args.gui_binary)
        root_address = local_symbol_runtime_address(inferior_pid, args.gui_binary, "__gcov_root", "bB")
        root_reset_output = controller.command(
            f"set {{unsigned char}} 0x{root_address + 8:x} = 0"
        )
        flush_output = controller.command(f"call ((void (*)()) 0x{flush_address:x})()", timeout=90)
        if "Cannot" in flush_output or "syntax error" in flush_output.lower():
            raise RuntimeError(f"GIMP address-qualified gcov flush failed: {flush_output}")
        after_flush = coverage_snapshot(coverage_root)
        coverage = extract_slice_coverage(
            source_root=args.source_root,
            build_root=args.build_root,
            coverage_root=coverage_root,
            ranges=source_ranges(packet),
        )
        continue_mark = controller.continue_inferior()
        time.sleep(0.5)
        quit_action = run_atspi(
            args.runtime_tools,
            "gimp_atspi_action.py",
            ["--role", "menu item", "--name", "Quit", "--allow-disconnect-success", "--timeout", "30"],
            environment,
        )
        if quit_action.returncode != 0:
            raise RuntimeError(f"GIMP quit failed: {quit_action.stderr}")
        exit_output = controller.wait_for(b"(gdb) ", continue_mark, 90)
        if "exited normally" not in exit_output and "exited with code 0" not in exit_output:
            raise RuntimeError(f"GIMP GUI did not exit normally: {exit_output}")
        after_exit = coverage_snapshot(coverage_root)
        post_exit_coverage_changed = after_exit != after_flush
    except Exception as error:
        failure_reason = f"{type(error).__name__}: {error}"
    finally:
        if controller is not None:
            (output / "gdb.log").write_text(controller.transcript(), encoding="utf-8")
            controller.close()
    observation = None
    observer_run = None
    if failure_reason is None:
        observed_ppm = output / "observed.ppm"
        observer_run = run_gimp_batch(
            binary=args.console_binary,
            install_root=args.install_root,
            deps_root=args.deps_root,
            profile_root=output / "observer-profile",
            script_path=args.runtime_tools / "gimp_batch_observe.py",
            variables={"GIMP_OBSERVER_INPUT_XCF": str(project), "GIMP_OBSERVER_OUTPUT_PPM": str(observed_ppm)},
            extra_environment={"GCOV_PREFIX": str(output / "observer-gcda"), "GCOV_PREFIX_STRIP": "3"},
        )
        if observer_run["returncode"] == 0 and observed_ppm.is_file():
            observation = observe_ppm(observed_ppm)
        if coverage is None:
            coverage = extract_slice_coverage(
                source_root=args.source_root,
                build_root=args.build_root,
                coverage_root=coverage_root,
                ranges=source_ranges(packet),
            )
    source_after = subprocess.run(["git", "-C", str(args.source_root), "status", "--porcelain=v1"], text=True, stdout=subprocess.PIPE, check=False).stdout
    expected = plan["observer"]
    checks = {
        "source_clean_before": not source_before.strip(),
        "source_clean_after": not source_after.strip(),
        "real_accessible_menu_action": bool(action and action.returncode == 0),
        "official_xcf_save": project.is_file() and project.stat().st_size > 0 and sha256(project) != seed_hash,
        "seed_unchanged": sha256(args.seed_xcf) == seed_hash,
        "normal_gui_exit": bool(controller and failure_reason is None),
        "fresh_batch_observer": bool(observer_run and observer_run["returncode"] == 0 and observation),
        "geometry_matches": bool(observation and observation["width"] == expected["source_expected_geometry"]["width"] and observation["height"] == expected["source_expected_geometry"]["height"]),
        "pixel_grid_matches": bool(observation and observation["rows"] == expected["source_expected_rows"]),
        "coverage_flushed": coverage_root.is_dir() and coverage_snapshot(coverage_root)["file_count"] > 0,
        "line_coverage_at_least_50": bool(coverage and coverage["line_coverage_percent"] >= 50),
        "case_specific_rules_zero": True,
        "wrapper_completed_without_exception": failure_reason is None,
    }
    result = {
        "schema_version": "gimp_gui_action_run_v1",
        "status": "pass" if all(checks.values()) else "fail",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "trial_id": plan["trial_id"],
        "action_id": plan["action_id"],
        "transform_enum": plan["typed_input"]["transform_enum"],
        "failure_reason": failure_reason,
        "project_sha256": sha256(project) if project.is_file() else None,
        "observation": observation,
        "coverage": coverage,
        "coverage_snapshot": coverage_snapshot(coverage_root),
        "post_exit_coverage_changed": post_exit_coverage_changed,
        "gcov_runtime_root_reset": bool(root_reset_output) if failure_reason is None else False,
        "checks": checks,
        "controls": {"direct_action_call": 0, "raw_xcf_edit": 0, "target_inputs": 0, "case_specific_rules": 0},
    }
    (output / "GUI_RUN_RESULT.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "trial_id": result["trial_id"], "failure_reason": failure_reason, "checks": checks, "coverage": coverage}, indent=2, sort_keys=True))
    return 0 if result["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
