# Reproduction

## Install

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r environment/requirements.txt
export PYTHONPATH="$PWD/src"
cp configs/pipeline_config.example.json configs/pipeline_config.json
```

Edit `configs/pipeline_config.json`; relative paths are resolved against the
`configs/` directory. The configured provider can be overridden with
`--provider` or `GUI_CLI_LLM_PROVIDER`.

## Configuration

- Model: `gpt-5.6-sol`.
- Client: Codex CLI 0.153.4.
- Reasoning effort: high (the Codex CLI default).
- Timeout: 360 seconds per invocation (`timeout_seconds` in the configuration).
- Concurrent workers: 5.
- At most two specification/template reviews and two construction attempts per
  target.
- VM: Ubuntu 22.04 aarch64, 4 vCPUs, 8 GB memory, and 512 GB storage.

See `environment/experiment.json`, `environment/applications.json`, and
`vm/README.md`.

## External dependencies

| Dependency | Configuration |
|---|---|
| Model provider credentials | `GUI_CLI_LLM_API_KEY` (optional overrides: `GUI_CLI_LLM_PROVIDER`, `GUI_CLI_LLM_MODEL`, `GUI_CLI_LLM_BASE_URL`) |
| CLI-Anything LibreOffice harness | `harness_root` in the configuration or `GUI_CLI_HARNESS_ROOT` |
| Python interpreter for command execution | `python_executable` in the configuration or `GUI_CLI_PYTHON_EXECUTABLE` |
| LibreOffice installation | `GUI_CLI_TRUSTED_LO_APP` |
| Python interpreter bundled with LibreOffice | `GUI_CLI_LO_PYTHON` |
| LibreOffice source checkout (UI tests) | `GUI_CLI_LO_SOURCE_ROOT` |
| Qualified UI-test profile | `GUI_CLI_QUALIFIED_UITEST_PROFILE` |

When these variables are unset, the Writer harness looks for third-party
checkouts under `src/third_party/` (`LibreOffice-core`, `gui-vs-cli`, and
`python-packages`).

## Batch pipeline

The batch pipeline runs in three steps:

```bash
python scripts/run_phase_b_task_specs.py --batch-id <id> --cohort <cohort.json>
python scripts/run_phase_c_gui.py --batch-id <id> \
  --phase-b-directory runs/phase_b/<id> \
  --runtime-app <libreoffice> --profile-template <profile>
python scripts/run_batch_generation.py --batch-id <id> \
  --phase-b-directory runs/phase_b/<id> --phase-c-directory runs/phase_c/<id>
```

The cohort file lists the source GUI tests to process. It can be produced
with `build_inventory` in `src/generation_pipeline/upstream_inventory.py`.
Phase letters name internal pipeline steps and do not correspond to the
phases in the paper.

Coverage reproduction requires matching instrumented application builds. Raw
coverage counters and third-party build/install trees are not included.
