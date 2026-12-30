# APP2CLI output contract

The caller supplies the authoritative JSON schema. The following semantics constrain that schema:

- The top-level artifact has one opaque `generation_unit_id`, a terminal `status`, zero or more `command_entries`, and a `failure_reason` only for non-generated terminals.
- Each command entry contains a stable command name, an argv-style CLI template, typed parameters, one instantiation manifest, an executable implementation, public-interface evidence references, and a generality declaration.
- A generated entry must expose every source-required target value as a typed runtime parameter. Parameters may include a source-backed example/default only when the schema permits it; examples are not constants in the implementation.
- The executable implementation may call only the supplied public application interface. It must not read evaluation artifacts, expected values, hidden fixtures, or another treatment's files.
- `unsupported` has no command entries. It is the correct output when the allowed evidence does not uniquely establish a complete implementation.
- Do not output Markdown, shell commentary, tests, verifier logic, or prose outside the JSON fields.
