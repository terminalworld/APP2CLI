# Generated CLI Functionality

APP2CLI generates parameterized command artifacts for target GUI
functionalities. Generated targets do not correspond one-to-one to source
files: multiple intents can share one reusable command implementation.

Application-specific implementations are organized under
`src/generation_pipeline/apps/<app>/`:

- `capability_registry.py` defines supported operations and arguments.
- `adapter.py` or `connector.py` executes the operation.
- `requests.py` or `request_compiler.py` binds command arguments.
- `target_contract.py` validates the public-interface request.
- observer modules expose the resulting application state.

`catalog.csv` lists the implementation entry points and target
functionality counts for each application unit.
