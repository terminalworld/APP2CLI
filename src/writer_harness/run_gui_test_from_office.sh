#!/bin/sh
set -u

HARNESS_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
SOURCE_ROOT=$(dirname -- "$HARNESS_DIR")
BOOTSTRAP="$HARNESS_DIR/gui_test_bootstrap.py"
UNO_PROBE="$HARNESS_DIR/gui/probe_uno.py"

: "${GUI_CLI_LO_PYTHON:?set GUI_CLI_LO_PYTHON to the Python interpreter bundled with LibreOffice}"
: "${GUI_CLI_LO_SOURCE_ROOT:?set GUI_CLI_LO_SOURCE_ROOT to the LibreOffice source checkout}"
: "${GUI_CLI_ACTION_OUTPUT_DIR:?missing GUI_CLI_ACTION_OUTPUT_DIR}"
: "${GUI_CLI_ACTION_PIPE:?missing GUI_CLI_ACTION_PIPE}"

LOG_FILE="$GUI_CLI_ACTION_OUTPUT_DIR/gui_test.log"
PID_FILE="$GUI_CLI_ACTION_OUTPUT_DIR/runner.pid"
EXIT_FILE="$GUI_CLI_ACTION_OUTPUT_DIR/exit_code.txt"

export PYTHONPATH="$GUI_CLI_LO_SOURCE_ROOT/uitest:$GUI_CLI_LO_SOURCE_ROOT:$SOURCE_ROOT${PYTHONPATH:+:$PYTHONPATH}"
printf '%s\n' "$$" > "$PID_FILE"
printf '%s\n' "shell_started" > "$GUI_CLI_ACTION_OUTPUT_DIR/shell_started.txt"

if [ -n "${GUI_CLI_STARTUP_PROBE_DIR:-}" ]; then
    "$GUI_CLI_LO_PYTHON" "$UNO_PROBE" --output-dir "$GUI_CLI_STARTUP_PROBE_DIR" > "$LOG_FILE" 2>&1
    status=$?
    printf '%s\n' "$status" > "$EXIT_FILE"
    exit "$status"
fi

"$GUI_CLI_LO_PYTHON" "$BOOTSTRAP" > "$LOG_FILE" 2>&1
status=$?
printf '%s\n' "$status" > "$EXIT_FILE"
exit "$status"
