# VM Reconstruction

The original full VM image is not distributed because it contains large
third-party build/install trees and host-specific state. Reconstruct an Ubuntu
22.04 aarch64 VM with:

1. 4 vCPUs, 8 GB memory, and 512 GB storage.
2. A graphical session, D-Bus, AT-SPI, Xvfb, and SSH.
3. Python 3.10+ and `environment/requirements.txt`.
4. Codex CLI 0.153.4 when regenerating artifacts.
5. The application versions in `environment/applications.json`.
6. Coverage-instrumented builds only when recomputing coverage.
7. Isolated per-run application profiles and neutral fixtures.

Use symbolic variables rather than fixed paths:

- `REPO_ROOT`: package checkout.
- `VM_HOME`: guest home directory.
- `VM_HOST`: guest SSH host.
- `VM_WORKSPACE`: external application source/build workspace.

Run application preflight and a canary before scale execution. Preflight
validates revisions, public interfaces, fixtures, runtime paths, and observers.
Do not alter a generated command, semantic specification, assertion, or
evaluation outcome to make a case pass.
