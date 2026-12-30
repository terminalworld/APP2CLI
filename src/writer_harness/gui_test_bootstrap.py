import atexit
import json
import os
from pathlib import Path
import sys
import types

if os.environ.get("GUI_CLI_DIRECT_UITEST_LOG") == "1":
    direct_output_dir = os.environ["GUI_CLI_ACTION_OUTPUT_DIR"]
    direct_log_path = os.path.join(
        direct_output_dir, "gui_test.log"
    )
    direct_log = open(direct_log_path, "w", encoding="utf-8", buffering=1)
    sys.stdout = direct_log
    sys.stderr = direct_log

    def mark_direct_child_returned():
        marker = os.path.join(direct_output_dir, "direct_child_returned.txt")
        with open(marker, "w", encoding="utf-8") as marker_file:
            marker_file.write("direct_child_returned\n")

    atexit.register(mark_direct_child_returned)

import uno


PROJECT = os.environ.get(
    "GUI_CLI_PROJECT_ROOT",
    str(Path(__file__).resolve().parents[1]),
)
CORE = os.environ.get(
    "GUI_CLI_LO_SOURCE_ROOT",
    str(Path(PROJECT) / "third_party/LibreOffice-core"),
)
QUALIFICATION_DIR = (
    PROJECT + "/writer_harness/gui"
)
TEST_MAIN = CORE + "/uitest/test_main.py"
TEST_MODE = os.environ.get("GUI_CLI_UITEST_MODE", "full")
TEST_FILES = {
    "full": PROJECT + "/writer_harness/source_gui_action_test.py",
    "startup": (
        PROJECT
        + "/writer_harness/gui/minimal_uitest.py"
    ),
}
TEST_FILE_OVERRIDE = os.environ.get("GUI_CLI_TEST_FILE")
if TEST_FILE_OVERRIDE:
    TEST_FILE = TEST_FILE_OVERRIDE
elif TEST_MODE not in TEST_FILES:
    raise RuntimeError(f"Unsupported GUI_CLI_UITEST_MODE: {TEST_MODE!r}")
else:
    TEST_FILE = TEST_FILES[TEST_MODE]
if not os.path.isfile(TEST_FILE):
    raise RuntimeError(f"GUI test file does not exist: {TEST_FILE}")
PIPE_NAME = os.environ["GUI_CLI_ACTION_PIPE"]

sys.path.insert(0, PROJECT)
sys.path.insert(0, CORE)
sys.path.insert(0, CORE + "/uitest")
sys.path.insert(0, QUALIFICATION_DIR)

if os.environ.get("GUI_CLI_REQUIRE_BOOTSTRAP_CLEANUP") == "1":
    from bootstrap_profile_contract import require_bootstrap_removed

    bootstrap_cleanup = require_bootstrap_removed(
        Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"]),
        pipe_name=PIPE_NAME,
    )
    bootstrap_cleanup_path = (
        Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"])
        / "bootstrap_profile_contract.json"
    )
    bootstrap_cleanup_path.write_text(
        json.dumps(bootstrap_cleanup, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

intent_observer = None
intent_observation_plan = os.environ.get("GUI_CLI_INTENT_OBSERVATION_PLAN")
if intent_observation_plan:
    from generation_pipeline.intent_observation import RestrictedLineObserver

    with open(intent_observation_plan, encoding="utf-8") as plan_file:
        intent_observer = RestrictedLineObserver(
            json.load(plan_file),
            journal_path=(
                Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"])
                / "intent_gui_observations.json"
            ),
            artifact_directory=(
                Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"])
                / "intent_artifacts"
            ),
            artifact_phases=("pre",),
        )

control_state_diagnostic = None
control_state_plan = os.environ.get("GUI_CLI_UI_CONTROL_DIAGNOSTIC_PLAN")
if control_state_plan:
    from generation_pipeline.ui_control_state_diagnostic import (
        UIControlStateDiagnostic,
    )

    with open(control_state_plan, encoding="utf-8") as plan_file:
        control_state_diagnostic = UIControlStateDiagnostic(
            json.load(plan_file),
            journal_path=(
                Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"])
                / "ui_control_state_diagnostic.json"
            ),
        )

source_test_path = os.environ.get("GUI_CLI_SOURCE_TEST_PATH")
if source_test_path:
    from uno_import_compat import install_source_uno_singletons

    singleton_compat = install_source_uno_singletons(
        Path(source_test_path), uno.getComponentContext()
    )
    compat_path = os.path.join(
        os.environ["GUI_CLI_ACTION_OUTPUT_DIR"], "uno_singleton_compat.json"
    )
    with open(compat_path, "w", encoding="utf-8") as compat_file:
        json.dump(singleton_compat, compat_file, indent=2, sort_keys=True)
        compat_file.write("\n")
    if not singleton_compat["passed"]:
        raise RuntimeError("source UNO singleton compatibility failed")

source_progress = None
if (
    source_test_path
    and intent_observer is None
    and control_state_diagnostic is None
):
    from generation_pipeline.source_progress import SourceProgressJournal

    source_progress = SourceProgressJournal(
        source_path=Path(source_test_path),
        symbol=os.environ["GUI_CLI_TEST_SYMBOL"],
        journal_path=(
            Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"])
            / "source_progress.json"
        ),
    )


def register_source_package(name, path):
    package = types.ModuleType(name)
    package.__package__ = name
    package.__path__ = [path]
    sys.modules[name] = package
    return package


register_source_package("uitest", CORE + "/uitest/uitest")
libreoffice = register_source_package("libreoffice", CORE + "/uitest/libreoffice")
libreoffice_uno = register_source_package(
    "libreoffice.uno", CORE + "/uitest/libreoffice/uno"
)
libreoffice.uno = libreoffice_uno

org = register_source_package("org", "")
org_libreoffice = register_source_package("org.libreoffice", "")
org_unotest = types.ModuleType("org.libreoffice.unotest")

from tdoc_fixture_compat import copy_tdoc_fixture


def make_copy_from_tdoc(file_name):
    if not source_test_path:
        raise RuntimeError("TDOC fixtures require a source GUI Test path")
    return copy_tdoc_fixture(
        file_name,
        core_root=Path(CORE),
        source_test_path=Path(source_test_path),
        output_dir=Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"]),
    )


org_unotest.makeCopyFromTDOC = make_copy_from_tdoc
org_unotest.systemPathToFileUrl = uno.systemPathToFileUrl
sys.modules["org.libreoffice.unotest"] = org_unotest
org.libreoffice = org_libreoffice
org_libreoffice.unotest = org_unotest

uitest_test_path = CORE + "/uitest/uitest/test.py"
with open(uitest_test_path, encoding="utf-8") as source_file:
    uitest_test_source = source_file.read()
uitest_test_source = uitest_test_source.replace(
    "from com.sun.star.awt import Toolkit",
    """try:
    from com.sun.star.awt import Toolkit
except ImportError:
    class Toolkit:
        @staticmethod
        def create(context):
            return context.ServiceManager.createInstanceWithContext(
                "com.sun.star.awt.Toolkit", context
            )""",
)
uitest_test = types.ModuleType("uitest.test")
uitest_test.__file__ = uitest_test_path
uitest_test.__package__ = "uitest"
sys.modules["uitest.test"] = uitest_test
exec(compile(uitest_test_source, uitest_test_path, "exec"), uitest_test.__dict__)

if os.environ.get("GUI_CLI_INSTALLED_UITEST_COMPAT") == "1":
    from installed_uitest_compat import (
        install_installed_uitest_compatibility,
    )

    install_installed_uitest_compatibility(uitest_test.UITest)

if os.environ.get("GUI_CLI_ADAPTED_WRITER_CREATION") == "1":
    from adapted_writer_creation import install_adapted_writer_creation

    install_adapted_writer_creation(uitest_test.UITest)

if os.environ.get("GUI_CLI_CONTROL_ACTION_JOURNAL") == "1":
    from control_action_journal import install_control_action_journal
    from uitest.framework import UITestCase

    install_control_action_journal(UITestCase)

sys.argv = [
    TEST_MAIN,
    "--soffice=connect:pipe,name=" + PIPE_NAME,
    "--file=" + TEST_FILE,
]

with open(TEST_MAIN, encoding="utf-8") as test_main_file:
    test_main_source = test_main_file.read()
if intent_observer is not None:
    intent_observer.install()
if control_state_diagnostic is not None:
    control_state_diagnostic.install()
if source_progress is not None:
    source_progress.install()
try:
    exec(compile(test_main_source, TEST_MAIN, "exec"), globals(), globals())
finally:
    if source_progress is not None:
        source_progress.uninstall()
        source_progress.write_result()
    if control_state_diagnostic is not None:
        control_state_diagnostic.uninstall()
        control_state_diagnostic.write_result()
    if intent_observer is not None:
        intent_observer.uninstall()
        intent_observer.write_result(
            Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"])
            / "intent_gui_observations.json"
        )
