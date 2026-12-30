from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
from typing import Any, Iterable, Mapping, MutableMapping

from generation_pipeline.content_cache import ContentAddressedJSONCache, content_key
from generation_pipeline.evidence_cache import gui_evidence_cache_key


PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_TRUSTED_GUI_APP = (
    Path(os.environ["GUI_CLI_TRUSTED_LO_APP"])
    if os.environ.get("GUI_CLI_TRUSTED_LO_APP")
    else None
)
DEFAULT_QUALIFIED_SOURCE_PROFILE = (
    Path(os.environ["GUI_CLI_QUALIFIED_UITEST_PROFILE"])
    if os.environ.get("GUI_CLI_QUALIFIED_UITEST_PROFILE")
    else None
)


def apply_environment_definitions(
    environment: MutableMapping[str, str], definitions: Iterable[str]
) -> None:
    for definition in definitions:
        name, separator, value = definition.partition("=")
        if not separator or not name or not value:
            raise ValueError(f"invalid environment definition: {definition}")
        environment[name] = value


def resolve_libreoffice_executable(runtime: Path) -> Path:
    runtime = runtime.expanduser().resolve()
    candidates = (
        runtime / "Contents/MacOS/soffice",
        runtime / "program/soffice",
        runtime,
    )
    for candidate in candidates:
        if candidate.is_file() and candidate.name == "soffice":
            return candidate
    raise ValueError(f"invalid LibreOffice runtime: {runtime}")


def libreoffice_program_dir(runtime: Path) -> Path:
    return resolve_libreoffice_executable(runtime).parent


def resolve_libreoffice_process_executable(runtime: Path) -> Path:
    launcher = resolve_libreoffice_executable(runtime)
    binary = launcher.with_name("soffice.bin")
    return binary if binary.is_file() else launcher


def validate_macos_gui_app(
    app: Path,
    *,
    runner: Any = subprocess.run,
    platform_name: str | None = None,
) -> dict[str, Any]:
    app = app.resolve()
    executable = resolve_libreoffice_executable(app)
    platform_name = platform_name or sys.platform
    result = {
        "app": str(app),
        "executable": str(executable),
        "platform": platform_name,
        "strict_code_signature": "not_applicable",
    }
    if platform_name != "darwin":
        return result
    bundle_executable = app / "Contents/MacOS/soffice"
    if executable != bundle_executable:
        raise ValueError(
            "macOS GUI qualification requires a LibreOffice.app bundle: "
            f"{app}"
        )
    completed = runner(
        ["codesign", "--verify", "--deep", "--strict", str(app)],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise ValueError(
            "LibreOffice app failed strict code-signature qualification: "
            f"{app}: {detail or 'codesign returned non-zero'}"
        )
    result["strict_code_signature"] = "passed"
    return result


def validate_initialized_source_profile(profile: Path) -> dict[str, Any]:
    profile = profile.resolve()
    user = profile / "user"
    if not user.is_dir():
        raise ValueError(f"profile has no user directory: {profile}")
    initialization_marker = user / "extensions/buildid"
    if not initialization_marker.is_file():
        raise ValueError(
            "source GUI profile is not initialized/qualified: "
            f"missing {initialization_marker}"
        )
    return {
        "profile": str(profile),
        "initialization_marker": str(initialization_marker),
        "initialized": True,
    }


def qualify_source_gui_environment(
    app: Path,
    profile: Path,
    *,
    runner: Any = subprocess.run,
    platform_name: str | None = None,
) -> dict[str, Any]:
    return {
        "app": validate_macos_gui_app(
            app,
            runner=runner,
            platform_name=platform_name,
        ),
        "profile": validate_initialized_source_profile(profile),
    }


def sha256_tree(root: Path) -> str:
    if not root.is_dir():
        raise FileNotFoundError(root)
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def classify_gui_probe(
    *,
    returncode: int | None,
    timed_out: bool,
    probe: Mapping[str, Any] | None,
    target_intent_id: str | None = None,
) -> tuple[str, str, str]:
    if timed_out:
        return "failed", "gui_execution_timeout", "40 second GUI budget reached"
    if returncode != 0 or not isinstance(probe, Mapping):
        return (
            "failed",
            "gui_execution_failed",
            "GUI launcher failed or produced no probe result",
        )
    if target_intent_id is not None:
        uitest_checks = probe.get("uitest_checks")
        required_source_checks = (
            "one_test_run",
            "zero_errors",
            "zero_failures",
        )
        if not isinstance(uitest_checks, Mapping) or not all(
            uitest_checks.get(name) is True for name in required_source_checks
        ):
            return (
                "failed",
                "gui_execution_failed",
                "source GUI Test did not complete with one passing test",
            )
        observation = probe.get("intent_observation")
        checks = (
            observation.get("checks")
            if isinstance(observation, Mapping)
            else None
        )
        if (
            not isinstance(checks, Mapping)
            or checks.get("source_test_unchanged") is not True
        ):
            return (
                "failed",
                "gui_evidence_incomplete",
                "source GUI Test integrity was not established",
            )
        evidence = observation.get("evidence")
        intents = evidence.get("intents") if isinstance(evidence, Mapping) else None
        matches = (
            [
                item
                for item in intents
                if isinstance(item, Mapping)
                and item.get("intent_id") == target_intent_id
            ]
            if isinstance(intents, list)
            else []
        )
        if len(matches) != 1 or matches[0].get("status") != "evidence_complete":
            return (
                "failed",
                "gui_evidence_incomplete",
                f"target intent boundary evidence is incomplete: {target_intent_id}",
            )
        return "passed", "", ""
    observation = probe.get("intent_observation")
    checks = (
        observation.get("checks")
        if isinstance(observation, Mapping)
        else None
    )
    observation_incomplete = (
        not isinstance(checks, Mapping)
        or not checks
        or not all(value is True for value in checks.values())
    )
    if (
        probe.get("classification") == "intent_observation_failure"
        and observation_incomplete
    ):
        return (
            "failed",
            "gui_evidence_incomplete",
            "source test ran but intent boundary evidence is incomplete",
        )
    if probe.get("passed") is not True:
        return (
            "failed",
            "gui_execution_failed",
            str(probe.get("classification", "source GUI Test failed")),
        )
    if observation_incomplete:
        return (
            "failed",
            "gui_evidence_incomplete",
            "source test passed but intent boundary evidence is incomplete",
        )
    return "passed", "", ""


def classify_upstream_uitest_result(
    *,
    returncode: int | None,
    timed_out: bool,
    result: Mapping[str, Any] | None,
) -> tuple[str, str, str]:
    if timed_out or (
        isinstance(result, Mapping) and result.get("timed_out") is True
    ):
        return "failed", "gui_execution_timeout", "official UITest budget reached"
    if not isinstance(result, Mapping):
        return (
            "failed",
            "gui_execution_failed",
            "official UITest produced no result",
        )
    if result.get("source_test_passed") is not True:
        return (
            "failed",
            "gui_execution_failed",
            "source GUI Test did not complete with one passing test",
        )
    observation = result.get("intent_observation")
    checks = (
        observation.get("checks")
        if isinstance(observation, Mapping)
        else None
    )
    if not isinstance(checks, Mapping) or not checks or not all(
        value is True for value in checks.values()
    ):
        return (
            "failed",
            "gui_evidence_incomplete",
            "source test passed but intent boundary evidence is incomplete",
        )
    if returncode != 0 or result.get("passed") is not True:
        return (
            "failed",
            "gui_execution_failed",
            "official UITest runner returned an inconsistent result",
        )
    return "passed", "", ""


class WriterGUIEvidenceCache:
    def __init__(self, root: Path):
        self.cache = ContentAddressedJSONCache(
            root,
            "gui_evidence_v1",
            audit_log=root / "cache_events.jsonl",
            identity_fields=("source_id",),
        )

    @staticmethod
    def key(
        *,
        source_id: str,
        source_method_sha256: str,
        libreoffice_revision: str,
        profile_sha256: str,
        observation_plan: Mapping[str, Any],
        seed_assets: list[str],
    ) -> dict[str, Any]:
        return gui_evidence_cache_key(
            source_id=source_id,
            source_method_sha256=source_method_sha256,
            libreoffice_revision=libreoffice_revision,
            profile_sha256=profile_sha256,
            observer_contract_sha256=content_key(observation_plan),
            seed_assets_sha256=content_key(seed_assets),
        )

    def load(self, key: Mapping[str, Any]) -> dict[str, Any] | None:
        cached = self.cache.load(key)
        if cached is None:
            return None
        value = cached["value"]
        evidence = Path(str(value.get("evidence", "")))
        if not evidence.is_file():
            return None
        for raw in value.get("artifacts", []):
            if not Path(str(raw)).is_file():
                return None
        return value

    def store(
        self, key: Mapping[str, Any], value: Mapping[str, Any]
    ) -> Path:
        return self.cache.store(key, value)


def copy_probe_evidence(
    *,
    probe_run: Path,
    destination: Path,
) -> dict[str, Any]:
    destination.mkdir(parents=True, exist_ok=False)
    copied = {}
    for name in (
        "attempt.json",
        "probe_result.json",
        "result.json",
        "intent_gui_observations.json",
        "gui_test.log",
        "uitest.log",
        "control_action_journal.json",
        "external_writer_action.json",
    ):
        source = probe_run / name
        if source.is_file():
            target = destination / name
            shutil.copy2(source, target)
            copied[name] = str(target.resolve())
    artifacts = []
    source_artifacts = probe_run / "intent_artifacts"
    if source_artifacts.is_dir():
        target_artifacts = destination / "intent_artifacts"
        shutil.copytree(source_artifacts, target_artifacts)
        artifacts = [
            str(path.resolve())
            for path in sorted(target_artifacts.rglob("*.odt"))
        ]
        evidence_path = Path(
            copied.get("intent_gui_observations.json", "")
        )
        if evidence_path.is_file():
            evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
            for intent in evidence.get("intents", []):
                for field in ("pre_artifact", "post_artifact"):
                    raw = intent.get(field)
                    if not isinstance(raw, str) or not raw:
                        continue
                    source_path = Path(raw).resolve()
                    try:
                        relative = source_path.relative_to(
                            source_artifacts.resolve()
                        )
                    except ValueError as error:
                        raise ValueError(
                            f"GUI evidence artifact escapes probe run: {source_path}"
                        ) from error
                    copied_path = (target_artifacts / relative).resolve()
                    if not copied_path.is_file():
                        raise FileNotFoundError(copied_path)
                    intent[field] = str(copied_path)
            evidence_path.write_text(
                json.dumps(
                    evidence,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
    return {
        "files": copied,
        "artifacts": artifacts,
        "evidence": copied.get("intent_gui_observations.json"),
    }


def run_gui_launcher(
    argv: list[str],
    *,
    cwd: Path,
    timeout_seconds: int,
) -> tuple[subprocess.CompletedProcess[str] | None, bool, str, str]:
    process = subprocess.Popen(
        argv,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout_seconds)
        completed = subprocess.CompletedProcess(
            argv,
            process.returncode,
            stdout,
            stderr,
        )
        return completed, False, completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as error:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            stdout, stderr = process.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            try:
                stdout, stderr = process.communicate(timeout=2)
            except subprocess.TimeoutExpired as final_error:
                stdout = final_error.stdout or ""
                stderr = final_error.stderr or ""
                if process.stdout is not None:
                    process.stdout.close()
                if process.stderr is not None:
                    process.stderr.close()
                process.wait(timeout=2)
        stdout = stdout or (
            error.stdout.decode()
            if isinstance(error.stdout, bytes)
            else error.stdout or ""
        )
        stderr = stderr or (
            error.stderr.decode()
            if isinstance(error.stderr, bytes)
            else error.stderr or ""
        )
        return None, True, stdout, stderr
