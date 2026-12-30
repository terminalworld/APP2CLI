from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import time

import uno

from uitest.framework import UITestCase
from uitest.uihelper.common import type_text


PROJECT_ROOT = Path(
    os.environ.get("GUI_CLI_PROJECT_ROOT", str(Path(__file__).resolve().parents[1]))
)
SEED = (
    PROJECT_ROOT
    / "third_party/gui-vs-cli/task_generator/tasks/"
    "libreoffice_writer_edit_table_data/env/inventory.odt"
)
OUTPUT_DIR = Path(os.environ["GUI_CLI_ACTION_OUTPUT_DIR"])
ARTIFACT_DIR = OUTPUT_DIR / "artifacts"
MANIFEST = OUTPUT_DIR / "gui_artifact_manifest.json"
ACTION_SCOPE = os.environ.get("GUI_CLI_ACTION_SCOPE", "all")


def write_manifest(actions, full_artifact=None, full_state=None):
    MANIFEST.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "provenance": "live_gui",
                "scope": ACTION_SCOPE,
                "actions": actions,
                "full_test_artifact": (
                    str(full_artifact) if full_artifact is not None else None
                ),
                "full_test_direct_state": full_state,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


class WriterTableActionEquivalence(UITestCase):
    @contextmanager
    def artifact_document(self, artifact, *, copy_seed):
        ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
        if copy_seed:
            shutil.copy2(SEED, artifact)

        desktop = self.ui_test.get_desktop()
        for existing in desktop.getComponents():
            try:
                existing.close(False)
            except Exception:
                pass
        document = desktop.loadComponentFromURL(
            uno.systemPathToFileUrl(str(artifact)), "_blank", 0, tuple()
        )
        frame = document.CurrentController.Frame
        desktop.setActiveFrame(frame)
        frame.ContainerWindow.setFocus()

        deadline = time.monotonic() + 15
        writer_edit = None
        while time.monotonic() < deadline:
            window = self.xUITest.getTopFocusWindow()
            try:
                writer_edit = window.getChild("writer_edit")
                break
            except Exception:
                time.sleep(0.1)
        if writer_edit is None:
            self.fail("Writer editing surface did not become available")

        try:
            yield document, writer_edit, artifact
            document.store()
        finally:
            self.ui_test.close_doc()

    @contextmanager
    def fresh_seed_document(self, artifact_name):
        artifact = ARTIFACT_DIR / artifact_name
        with self.artifact_document(artifact, copy_seed=True) as opened:
            yield opened

    def select_cell_text(self, document, cell):
        text_cursor = cell.createTextCursor()
        text_cursor.gotoEnd(True)
        view_cursor = document.CurrentController.ViewCursor
        view_cursor.gotoRange(text_cursor.getStart(), False)
        view_cursor.gotoRange(text_cursor.getEnd(), True)
        document.CurrentController.Frame.ContainerWindow.setFocus()

    def replace_cell_through_gui(self, document, writer_edit, cell_name, value):
        table = document.getTextTables()[0]
        cell = table.getCellByName(cell_name)
        self.select_cell_text(document, cell)
        type_text(writer_edit, value)
        self.assertEqual(value, table.getCellByName(cell_name).getString())

    def append_row_through_gui(self, document, writer_edit, values):
        table = document.getTextTables()[0]
        last_cell = table.getCellByName("C5")
        cursor = last_cell.createTextCursor()
        cursor.gotoEnd(False)
        document.CurrentController.ViewCursor.gotoRange(cursor.getEnd(), False)
        document.CurrentController.Frame.ContainerWindow.setFocus()
        self.xUITest.executeCommand(".uno:InsertRowsAfter")

        table = document.getTextTables()[0]
        self.assertEqual(6, len(table.getRows()))
        for cell_name, value in zip(("A6", "B6", "C6"), values):
            self.replace_cell_through_gui(
                document, writer_edit, cell_name, value
            )

    def direct_table_state(self, document):
        table = document.getTextTables()[0]
        rows = len(table.getRows())
        cols = len(table.getColumns())
        names = [chr(ord("A") + column) + str(row + 1)
                 for row in range(rows) for column in range(cols)]
        data = []
        for row in range(rows):
            data.append([
                table.getCellByName(names[row * cols + column]).getString()
                for column in range(cols)
            ])
        return {"rows": rows, "cols": cols, "data": data}

    def run_case(self, action_id, artifact_name, operation):
        started = time.monotonic()
        with self.fresh_seed_document(artifact_name) as (
            document,
            writer_edit,
            artifact,
        ):
            operation(document, writer_edit)
            state = self.direct_table_state(document)
        return {
            "action_id": action_id,
            "artifact": str(artifact),
            "provenance": "live_gui",
            "duration_seconds": time.monotonic() - started,
            "direct_state": state,
        }

    def run_full_test_on_evolving_artifact(self):
        ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
        artifact = ARTIFACT_DIR / "full_gui_test.odt"
        shutil.copy2(SEED, artifact)
        steps = [
            (
                "set_laptop_stock",
                lambda document, writer_edit: self.replace_cell_through_gui(
                    document, writer_edit, "B2", "75"
                ),
            ),
            (
                "set_mouse_price",
                lambda document, writer_edit: self.replace_cell_through_gui(
                    document, writer_edit, "C4", "30"
                ),
            ),
            (
                "append_webcam_row",
                lambda document, writer_edit: self.append_row_through_gui(
                    document, writer_edit, ["Webcam", "100", "45"]
                ),
            ),
        ]
        state = None
        for action_id, operation in steps:
            with self.artifact_document(artifact, copy_seed=False) as (
                document,
                writer_edit,
                _,
            ):
                operation(document, writer_edit)
                state = self.direct_table_state(document)
            print(f"GUI_CHECKPOINT full_action_complete {action_id}", flush=True)
        return artifact, state

    def test_generate_action_and_full_test_artifacts(self):
        actions = []
        actions.append(
            self.run_case(
                "set_laptop_stock",
                "set_laptop_stock.odt",
                lambda document, writer_edit: self.replace_cell_through_gui(
                    document, writer_edit, "B2", "75"
                ),
            )
        )
        actions.append(
            self.run_case(
                "set_mouse_price",
                "set_mouse_price.odt",
                lambda document, writer_edit: self.replace_cell_through_gui(
                    document, writer_edit, "C4", "30"
                ),
            )
        )
        actions.append(
            self.run_case(
                "append_webcam_row",
                "append_webcam_row.odt",
                lambda document, writer_edit: self.append_row_through_gui(
                    document, writer_edit, ["Webcam", "100", "45"]
                ),
            )
        )

        if ACTION_SCOPE == "actions":
            write_manifest(actions)
            print("GUI_CHECKPOINT action_artifacts_complete", flush=True)
            return

        full_artifact, full_state = self.run_full_test_on_evolving_artifact()
        self.assertEqual("75", full_state["data"][1][1])
        self.assertEqual("30", full_state["data"][3][2])
        self.assertEqual(["Webcam", "100", "45"], full_state["data"][5])

        write_manifest(actions, full_artifact, full_state)
        print("GUI_CHECKPOINT action_artifacts_complete", flush=True)
