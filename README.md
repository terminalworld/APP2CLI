# APP2CLI

APP2CLI generates standalone, parameterized commands for GUI functionalities.
It extracts behavioral semantics along trigger-handler-effect paths, records
them in semantic specifications, constructs CLI templates with skill guidance,
and uses cooperating agents to implement and validate the commands.

The evaluation covers 1,467 target GUI functionalities from 1,003 source units
across 11 application units of 9 applications. Results are reported in the
paper.

## Contents

- `src/generation_pipeline/`: implementation of the three phases and the
  application-specific interfaces under `apps/<app>/`.
- `src/writer_harness/`: task specification extraction and the LibreOffice
  Writer GUI execution harness.
- `skills/command-generation/`: the skill that guides CLI template
  construction.
- `scripts/`: entry points.
- `configs/`: pipeline configuration template.
- `commands/`: generated CLI functionality index and implementation entry
  points.
- `docs/PAPER_TO_CODE.md`: map from the paper's concepts to the code.
- `environment/`: application selection, versions, model settings, and
  system requirements.
- `vm/`: VM reconstruction notes and base provisioning script.

## Setup

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r environment/requirements.txt
export PYTHONPATH="$PWD/src"
cp configs/pipeline_config.example.json configs/pipeline_config.json
```

## Entry points

```bash
python scripts/run_single_intent.py --run-id <id> \
  --task-spec <task_spec.json> --gui-observations <observations.json> \
  --verifier <verifier.py>

python scripts/run_batch_generation.py --batch-id <id> \
  --phase-b-directory <dir> --phase-c-directory <dir>
```

The inputs of the batch entry point are produced by
`scripts/run_phase_b_task_specs.py` and `scripts/run_phase_c_gui.py`; see
`REPRODUCE.md`.

Outputs are written under `runs/`. See `REPRODUCE.md` for the external
dependencies and environment variables.

## License

Original code is licensed under Apache-2.0 and original documentation under
CC BY 4.0. See `licenses/README.md` and `THIRD_PARTY_NOTICES.md`.
