# System Requirements

## Experimental VM

- Ubuntu 22.04, aarch64.
- 4 virtual CPUs.
- 8 GB memory.
- 512 GB storage.
- Graphical session with D-Bus, AT-SPI, Xvfb, and SSH.

## Software

- Python 3.10 or newer.
- Codex CLI 0.153.4 for regeneration.
- Model `gpt-5.6-sol` with high reasoning effort.
- Common tools: `git`, `jq`, `rsync`, `xvfb-run`, `lcov`,
  `cmake`, `ninja`, GCC/G++, and `pkg-config`.
- Application runtimes in `applications.json`, including their Python
  bindings (UNO, FreeCAD, GIMP, Krita), which are provided by each
  application installation rather than PyPI.
- CLI-Anything's LibreOffice harness on `PYTHONPATH` for LibreOffice command
  execution. Its source is obtained from the upstream project and is not
  redistributed here.

Regeneration requires provider credentials supplied through the user's secure configuration.
Coverage reproduction additionally requires compatible instrumented application
builds. Raw counters, build trees, and install trees are intentionally omitted.
