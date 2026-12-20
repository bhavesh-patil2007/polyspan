# Desktop IPC contracts

Python uses the JSON Schemas in this directory to validate requests before dispatch. TypeScript consumers use
`ipc.generated.ts` for types and `validate.ts` for runtime checks. A method's schema defines its parameter and
result shapes. The protocol schema defines the envelopes, version, and public error catalog. Job event contracts
also cover the job snapshots returned by `jobs.get`, `jobs.cancel`, and `jobs.list`.

## Framing and handshake

Send one UTF-8 JSON object per line to `python -m backend.ipc`. The payload limit is 1 MiB, excluding the LF or
CRLF terminator. An oversized request produces one `INVALID_REQUEST` response and is drained before reading
the next line. Stdout is reserved for JSON lines. Diagnostics go to stderr.

Start with `{"protocol_version":1,"request_id":"r-1","method":"hello","params":{}}`. A successful response returns
the protocol, application, and database schema versions. Another protocol version is rejected before any method
can run. Requests always include `protocol_version`, `request_id`, `method`, and `params`.
Responses include `protocol_version`, `request_id`, `ok`, and either `result` or `error`. An unreadable
request has a null response ID. Events carry the version but have no request ID.

Public error messages come only from the schema catalog. Provider or application exception text is never forwarded
as an IPC error. Existing internal job states are preserved, including the interrupted status.

`jobs.list` defaults to 50 jobs, accepts a maximum of 100, and returns `next_cursor`, which is null at the end.
`jobs.start` also supports `setup.prepare_database` (no parameters), `setup.import_installation` and
`setup.import_client` (each receives a `source` path selected by an Electron main-process file dialog). Setup jobs
run in the Python worker under the shared `RunLock`; the import job emits progress stages. The renderer never
supplies a raw filesystem path. The setup functions verify that the selected source is an existing folder or file,
never copy `.env`, and never return OAuth client contents. `setup.prepare_database` and `setup.import_installation`
return the migration versions, applied migrations, backup path, copied items, skipped items and notes as appropriate.

Send via `jobs.start` with kind `campaign.send` only after planning. The nested params require the campaign ID,
completed plan job ID, plan token, and confirmed count. The Python worker checks these against the stored plan and
continues to recompute the plan before any send. Job-specific progress and successful result payloads are JSON objects
inside the typed snapshot. A result that cannot fit in a frame returns `INTERNAL`. A terminal event can omit an
oversized result while retaining the job status.

## Verify changes

Use Python 3.13 and Node.js 22.18 or newer. Run from the repository root:

```sh
python scripts/generate-ipc-types.py
python scripts/generate-ipc-types.py --check
python -m pytest tests/test_ipc_contracts.py tests/test_backend_ipc.py tests/test_backend_jobs.py
node --test contracts/contracts.test.ts
```

Commit schema edits and regenerated output together. Both test suites read `examples/messages.json`, and the
contract workflow checks generated output, tests the shared examples, and type-checks the TypeScript contract.
The supported schema keywords are references to local definitions, exact alternatives, literals, enums, closed
or open objects, arrays, bounded strings and safe integers, booleans, and null. Expand the validators and shared
fixtures together when adding a keyword.
