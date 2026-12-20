# Desktop application — architecture review

Status: **review for approval. No desktop code exists and none is written by this document.** Facts about the current
code were checked against the repository on 2026-12-04. This review is the gate required before campaign-engine
tasks 12 (typed API/IPC) and 13 (Electron UI); see [campaign-engine.md](campaign-engine.md).

## 1. What the desktop app must respect (current code)

| Fact in the code | Consequence for the desktop app |
|---|---|
| All behaviour lives in Python (`main.py`, `services/`, `backend/`); 493 tests cover it | The UI is a **client** of the Python code. No business rule, safety check or SQL is reimplemented in JavaScript. |
| Safety locks `DRY_RUN` / `ENABLE_EMAIL_SENDING` are read from the env file (`config.py`), default closed | The UI can **show** them but cannot open them in the first version. Sending stays impossible unless the user edits the env file. |
| `RunLock` (`services/run_lock.py`) is an OS file lock, released automatically when the holder dies | The app and the scheduled tasks share it as is. The UI shows "busy: another Polyspan job is running" (it already records pid and start time). |
| Scheduled refresh (every 15 min) and the tracking server (at logon) run from Windows Task Scheduler (`scripts/*.ps1`) | They must keep working **when the app is closed**. The app does not replace them and does not host the tracking server. It shows their health only. |
| `GmailService` uses the OAuth installed-app flow with `run_local_server` (system browser) and writes `token.json` | Sign-in stays in the system browser (Google does not allow sign-in inside embedded web views). The token must be readable by headless Python jobs, so it is stored by Python, not by Electron (section 5). |
| `main.py` contains 75 `print()` calls; `services/logger.py` adds a stream handler (stderr) | stdout cannot carry a protocol unless the sidecar reserves it before importing anything (section 3.3). |
| Paths are mixed: lock and run logs use `BASE_DIR` (`main.py`), but `logs/execution.log`, `logs/tracking.json`, `data/tracking.db` are **relative to the working directory**, and importing `services/logger.py` creates `logs/` in it | A packaged app started from a shortcut would write into an arbitrary folder. A single data-folder setting is a prerequisite (section 6, step D1). |
| `daily.run_daily(..., say=print, ask=input)` takes injectable output and confirmation | Progress reporting for the UI can reuse this pattern instead of parsing text. |
| A send that is interrupted after reservation becomes `uncertain` and is never retried automatically | A run can be stopped (even killed) without risking a double send. Cancellation needs no new safety rule. |

## 2. Options considered

| Option | For | Against | Verdict |
|---|---|---|---|
| **Electron + React, Python sidecar over stdio** | Already on the roadmap; mature tooling for Windows installers; renderer can be fully sandboxed; no network port | Large download (~150 MB with the frozen Python); two languages and toolchains | **Recommended** |
| Tauri (Rust shell) + Python sidecar | Much smaller binary; strict permission model | Adds Rust to a Python project aimed at new contributors; fewer contributors can review it | Fallback if size matters more than contributor reach |
| Local web UI served by Python (browser tab, `localhost`) | No Node toolchain; smallest change | Opens a local HTTP port that any local process or web page can reach: needs auth tokens, CSRF and DNS-rebinding protection; weaker "app" feel | Not recommended |
| Python GUI toolkit (Qt, Tk) | One language | Harder to make modern UIs; packaging Qt is heavy; few contributors | Not recommended |

The rest of this document assumes the recommended option. Decision D-1 in section 8 asks the maintainer to confirm it.

## 3. Process model

```mermaid
flowchart LR
    R["Renderer (React)<br/>sandboxed, no Node"] -- "window.polyspan.*<br/>(preload, typed)" --> M["Electron main<br/>validates + forwards"]
    M -- "NDJSON over stdin/stdout" --> S["Python sidecar<br/>backend/ipc (one per app)"]
    S -- "spawns" --> W["Job worker process<br/>(send, refresh, migrate)"]
    S --> DB[(SQLite<br/>read-only connection)]
    W --> DB
    W --> G[Gmail / Sheets APIs]
    W -. "RunLock" .- T["Scheduled tasks<br/>(refresh, tracking server)"]
    S -- "stderr" --> L[Log file]
```

### 3.1 Roles

- **Renderer**: screens only. `contextIsolation: true`, `sandbox: true`, `nodeIntegration: false`, strict Content
  Security Policy (`default-src 'self'`, no inline scripts, no remote origins). Loads only bundled files. Never sees
  tokens, env values or file paths beyond what a screen displays.
- **Preload**: exposes one frozen object, `window.polyspan`, with one function per allowed operation
  (`templates.list(...)`, `jobs.start(...)`). No generic `invoke(channel, payload)` passthrough.
- **Main process**: owns the window, the sidecar's life cycle and the menu. Validates every request against the
  schema (section 4), checks that it came from the app's own frame, and forwards it. Has no business logic.
- **Python sidecar** (`python -m backend.ipc` in development, a frozen executable when packaged): answers queries
  from a **read-only** SQLite connection (`connect(..., read_only=True)` already exists) and starts jobs. One per
  app instance (`app.requestSingleInstanceLock()`).
- **Job worker**: a separate Python process for anything that writes or talks to Google (send, refresh, migrate,
  template import). It takes the `RunLock`, reports progress to the sidecar, and exits when the job ends.

### 3.2 Why a separate worker process for jobs

- A hung Gmail call cannot be interrupted inside a thread; a process can be stopped. Stopping mid-send is safe
  (the reservation turns into `uncertain`, which is never retried automatically).
- The `RunLock` is released by the OS when the worker exits or crashes, exactly as for the scheduled tasks today.
- The sidecar stays responsive to the UI while a long send or a full scan runs.

### 3.3 Keeping stdout clean

At start-up, **before importing `main.py` or `services/`**, the sidecar duplicates file descriptor 1 for the protocol
and points fd 1 (and `sys.stdout`) at stderr. Any stray `print()` from legacy code then goes to the log and can never
corrupt a protocol line. A test starts the sidecar, triggers a legacy code path that prints, and checks that every
stdout line is valid protocol JSON.

### 3.4 Life cycle

- The sidecar exits when stdin reaches end of file, so it can never outlive a crashed Electron process.
- Main restarts a crashed sidecar with back-off (1 s, 2 s, 4 s, at most 5 tries) and shows the error after that.
  A running job worker is not restarted automatically.
- On quit: main sends `shutdown`; the sidecar asks running jobs to stop at the next safe point, waits up to 30 s,
  then exits. Main kills it after a further 5 s.
- Windows: spawn with `windowsHide: true`; arguments as an array, never through a shell.

## 4. IPC contract

The sidecar runs as `python -m backend.ipc`. The wire contracts live in [contracts](../../contracts/README.md).

### 4.1 Framing and messages

- One UTF-8 JSON object per line (`\n`). Maximum line length 1 MiB; a longer line is rejected with an error and
  skipped. No other output on stdout.
- Request: `{"protocol_version":1,"request_id":"r-17","method":"ping","params":{}}`
- Success: `{"protocol_version":1,"request_id":"r-17","ok":true,"result":{"pong":true}}`
- Failure: `{"protocol_version":1,"request_id":"r-17","ok":false,"error":{"code":"NOT_FOUND",
  "message":"The requested item was not found."}}`
- Job events carry `protocol_version`, `event`, `job_id`, `seq`, `data` and `heartbeat`.
- The first successful exchange is `hello`. It returns the protocol version, app version and database schema
  version. A mismatched protocol version is rejected before dispatch. Other operations require a successful hello.

### 4.2 Errors

A fixed list of codes, each with a human-readable message that never contains a token, an env value or a full
email address: `INVALID_REQUEST`, `UNKNOWN_METHOD`, `VALIDATION_FAILED`, `NOT_FOUND`, `CONFLICT`, `BUSY`
(the `RunLock` is held), `AUTH_REQUIRED` (maps the existing `AuthRequired`), `SENDING_LOCKED` (safety locks
closed), `TIMEOUT`, `INTERNAL`.

### 4.3 Schemas

- One JSON Schema file per method in `contracts/` (request params, result, events). This is the single source.
- TypeScript types are generated from it for the renderer and the preload; a check fails if the generated files are
  out of date.
- Python validates every request against the same files before calling a handler (defence in depth: main
  validates too). A small validator for the subset of JSON Schema in use avoids a new dependency; if the subset grows,
  `jsonschema` is the fallback (pinned and justified).
- Shared example fixtures in `contracts/examples/` are checked by tests in both languages.

### 4.4 Jobs

- Queries (lists, previews, status) answer directly. Anything that writes or calls Google is a **job**:
  `jobs.start` returns a job id at once; progress arrives as `job.progress` events; the end is a `job.finished`
  event with the result. `jobs.list` and `jobs.get` let a reopened window catch up. Job state is stored in SQLite in a
  new `jobs` table (a new numbered migration, additive only), so it survives a restart. Per-recipient results keep
  going to `send_log` and `messages` as planned.
- `jobs.cancel` is cooperative: the worker stops at the next recipient boundary, never between reservation and
  the Gmail call. If the worker does not stop within the time limit, main may stop the process (see 3.2).
- Each query has a time limit (default 10 s). A job has none, but it must report progress at least every 30 s or the
  UI shows "not responding" with a stop button.

The Python sidecar currently uses D2's `protocol_version` and `request_id`
envelope. It accepts the following `params` for job methods:

| Method | Parameters | Result |
| --- | --- | --- |
| `jobs.start` | `kind`, optional nested `params` for the operation | `job_id` |
| `jobs.get` | `job_id` | Job snapshot with result, if available |
| `jobs.list` | Optional `limit` (default 50, maximum 100) and `cursor` | `jobs` and `next_cursor` |
| `jobs.cancel` | `job_id` | Updated job snapshot |

Supported kinds are `auth.sign_in`, `sheets.inspect` (`url`, optional
`worksheet` and `template_id`), and `campaign.plan`, `campaign.refresh`,
and `campaign.send` (`campaign_id`). Sending also requires
`plan_job_id`, `plan_token` and `confirm_count`. Database preparation still happens
before the job API can be used.

Events carry `protocol_version`, `event`, `job_id`, `seq`, `data`,
and `heartbeat`. The sidecar emits a heartbeat for an unchanged active
job without writing a new row version. A heartbeat reports that the job is
still active. It does not establish that a Google request is responding.
Queued jobs can be cancelled immediately. Once a send reservation is made,
the worker completes that attempt before checking cancellation again. An
interrupted worker's unresolved reservation becomes uncertain when the
sidecar reconciles the job, and stays blocked from automatic retries.

### 4.5 Sending: two steps, decided in Python

1. `campaigns.plan` (a job) returns what a send would do now (recipients, skips, attention items) and a
   **plan token**: a hash of the plan contents plus an expiry (10 minutes).
2. `campaigns.send` requires that token and the number of emails the user confirmed. The worker recomputes the plan
   under the `RunLock`; if the hash differs or the token has expired it refuses (`CONFLICT`) and nothing is sent.
3. The existing rules still apply inside the worker: safety locks, refresh-before-send (fails closed), reservation,
   last-moment re-check, per-run limit, `uncertain` never retried.

The renderer never sends a recipient list to Python to be emailed. It only names a campaign and confirms a plan
that Python computed.

## 5. Credentials and secrets

- **Where the token lives.** Starter issue 14 (OS keychain via the `keyring` library) is a **prerequisite**. Electron's
  `safeStorage` is not used for the Google token, because scheduled Python jobs must read it while the app is closed.
- **Size check for Windows.** Windows Credential Manager stores at most 2,560 bytes per secret, and `keyring` stores
  text as UTF-16 there. Store only what is needed to refresh (refresh token, client id, scopes, account), not the
  short-lived access token, and add a test with a token of realistic size.
- **Sign-in.** Started by a job (`auth.sign_in`); Python opens the **system browser** with the existing
  `run_local_server` loopback flow. The renderer only sees "signed in as …" or `AUTH_REQUIRED`.
- **OAuth client.** Today every user creates their own Google Cloud OAuth client (`credentials.json`). A single
  shared client inside the installer would need Google verification: `gmail.readonly` is a restricted scope and
  needs a security assessment, while `gmail.send` and `spreadsheets` are sensitive scopes. Also, an app left in Google's
  "Testing" status issues refresh tokens that expire after 7 days. **Recommendation: keep "bring your own OAuth
  client" for the first desktop version**, with a guided import of `credentials.json`. Re-check Google's policy
  before deciding otherwise (decision D-2).
- **Scopes** stay as decided for the campaign engine: Sheets read-only by pasted URL; write-back and Gmail read-only
  are requested only when the feature that needs them is turned on.
- **Never across IPC:** tokens, client secrets, env values, full file contents of `credentials.json`. Logs mask email
  addresses (starter issue 06 should land first).

## 6. Data location, configuration and migration

- **One data folder.** Add `POLYSPAN_HOME`: in a source checkout it defaults to the repository folder (today's
  behaviour, so tests and current users see no change). In the packaged app it is the per-user app-data folder
  (`%APPDATA%\Polyspan` on Windows). All relative paths (`logs/`, `data/`, templates, env file, lock) are resolved
  against it, never against the working directory. `services/logger.py` must stop creating `logs/` at import.
- **Configuration.** The env file stays the source for the safety locks. Other settings (tracking options, limits)
  can later move to a settings table, and are changed only through validated operations.
- **Moving an existing installation.** An explicit "import existing data" job copies supported data files,
  credentials, tokens, templates, assets and the database into the data folder, runs migrations (backing up before
  upgrades) and **never deletes or changes the originals**. It never copies `.env`: safety locks and environment
  settings remain under the user's control and must be configured separately. Existing destination files are skipped,
  and an empty destination database is kept as a timestamped side copy before the imported database is installed.
  Source paths are selected by a dialog owned by Electron main; Python still validates that the selected path exists.
- **Scheduled tasks** (`scripts/install_*.ps1`) gain a parameter for the packaged executable and keep their
  "plan only unless `-Install`" behaviour.

## 7. Packaging and updates

- **Python:** PyInstaller in one-folder mode (one-file mode unpacks into a temporary folder on every start, which is
  slower and more often flagged by antivirus software). Shipped with Electron as an extra resource.
- **Installer:** electron-builder, NSIS, per-user install (no administrator rights). Windows first; macOS and Linux
  are not planned until there is demand.
- **Hardening:** Electron fuses (disable `RunAsNode` and `NODE_OPTIONS`, enable ASAR integrity checks),
  navigation and new windows blocked, `shell.openExternal` only for `https:` links the app created.
- **Signing:** unsigned builds trigger SmartScreen warnings. A code-signing certificate costs money and is the
  maintainer's decision (D-4); until then, builds are for local testing only.
- **Updates:** no auto-update in the first version (it requires signed builds and an update feed). The app checks
  the database schema version on start and refuses to open a newer database, as `db migrate` already does.

## 8. Decisions needed from the maintainer

1. **D-1** Confirm Electron + React with a Python sidecar over stdio (section 2).
2. **D-2** OAuth client: bring-your-own (recommended) vs. a shared, Google-verified client.
3. **D-3** Windows-only for the first desktop version.
4. **D-4** Code signing: buy a certificate later, or stay with local unsigned builds for now.
5. **D-5** Safety locks stay editable only in the env file (recommended for the first version).
6. **D-6** Packaged data folder under `%APPDATA%\Polyspan`, with an explicit import that never deletes originals.
7. **D-7** Explicit **Quit** while a job is running (section 11.2): ask the user (recommended), or always let the job
   finish in the background, or always stop it at the next safe point.
8. **D-8** Start with Windows (section 11.1): **off by default and offered once** after the first successful set-up
   (recommended), or on by default.

## 9. Order of work (each step reviewable on its own)

| Step | Work | Depends on | Writes desktop code? |
|---|---|---|---|
| D1 | `POLYSPAN_HOME` path layer; no cwd-relative paths; logger does not create folders at import | - | no |
| D2 | Issue 18 sidecar to this contract: `hello`, `ping`, `status`, read-only, stdout guard (3.3) | D1 | no |
| D3 | Issue 14 keychain token storage, including the size check (section 5) | - | no |
| D4 | Job runner: worker process, progress events, cancel, job state in SQLite | D2, campaign task 1 | no |
| D5 | `contracts/` schemas + TypeScript generation + shared fixtures (campaign task 12) | D2, campaign tasks 3, 7, 9 | no |
| D6 | Electron shell, read-only screens (status, templates list) | D5, D-1 | **yes, first** |
| D7 | Packaging spike: PyInstaller + electron-builder, unsigned, local only | D6 | yes |
| D8 | Write screens (templates, sources, campaign builder, send with plan token) | D6, campaign tasks 3-10 | yes |

D1, D3 and campaign tasks 3, 4, 5 are independent of each other and of any Electron work.

The performance and start-up requirements (section 11) are built **into** these steps, not added afterwards: a
benchmark harness (step D5b) is written before the first screen, so that every later step is measured against it.

| Step | Work | Depends on | Writes desktop code? |
|---|---|---|---|
| D5b | Benchmark harness and baseline numbers for the Python side (section 11.7) | D2 | no |
| D6b | Tray-only start, single instance, start with Windows setting (section 11.1) | D6, D-8 | yes |
| D7b | Idle sidecar shutdown, job survives closed window (section 11.2) | D4, D6 | yes |
| D9 | Soak test (8-12 h) and release-gate review of the targets (section 11.7) | D6b, D7b | no |

## 10. Threats and mitigations

| Threat | Mitigation |
|---|---|
| Script injection in the renderer (e.g. a template or a contact name containing HTML) | React escapes text by default; strict CSP; no `dangerouslySetInnerHTML` (lint rule); sandboxed renderer without Node |
| A compromised renderer sends arbitrary IPC | Fixed operation list in preload; schema validation in main **and** Python; sending needs a Python-computed plan token; safety locks not settable over IPC |
| Another local program talks to the backend | No network port; stdio pipes belong to the app's own child process |
| Token theft from disk | OS keychain (issue 14); never sent to the renderer; never logged |
| Double send after a crash, kill or restart | Existing reservation and `uncertain` rules; one `RunLock` shared with scheduled jobs; plan re-checked under the lock |
| Corrupting stdout framing | fd-level stdout guard before legacy imports (3.3), with a test |
| Opening a database from a newer version | Existing refusal in `migrations.py`; `hello` reports the schema version |
| Tampered packaged app | Electron fuses + ASAR integrity; code signing once D-4 is decided |

## 11. Performance, start-up and resource efficiency

The app is meant to be a **small, daily-use Windows program** that costs almost nothing while it is not being used.
The goals below are **targets to measure**, not claims; nothing in the website, README or release notes may state a
number until section 11.7 has produced it.

### 11.1 Start with Windows, tray, one instance

- **Start with Windows** is a setting inside the app, using the per-user login item of Windows (`HKCU` Run key through
  `app.setLoginItemSettings`). It needs **no administrator rights**, and no Windows service is installed. The
  start-up entry passes `--hidden`.
- With `--hidden` (and after any start with Windows), Electron main creates **only the tray icon**. The renderer
  window is created the first time the user opens Polyspan, and destroyed again when it is closed after a grace period.
- Closing the window **hides to the tray**. The tray menu offers *Open Polyspan*, *Start with Windows* (check box) and
  *Quit*.
- `app.requestSingleInstanceLock()`: a second launch opens (or creates) the window of the first instance and exits.
  Only one sidecar can exist, because only one main process can exist.
- The setting is written by Electron main to its own user-data folder, not to the env file, and never touches the
  safety locks.

### 11.2 Background life cycle

| Situation | Behaviour |
|---|---|
| App started with Windows | Tray only. No window, **no Python at all**. |
| User opens a screen that needs data | Main starts the sidecar on first request (lazy), then answers from a read-only connection. |
| No request for **5 minutes** and no job running | Main sends `shutdown`; the sidecar exits. The next request starts it again. The idle timer is armed only after a request finishes and is cleared when one starts. |
| Window closed | Hide to tray. A running job is **not** affected. |
| Job running, window and tray both fine | The job worker keeps running. The sidecar stays up while a job is running (it relays events). |
| Electron main crashes while a job runs | The sidecar exits on end of input (3.4), but the **worker is a separate process that finishes its job** (it holds the `RunLock` and writes to SQLite). A restarted app catches up through `jobs.list`. Safe because a send interrupted at a bad moment becomes `uncertain` and is never retried. |
| Explicit **Quit**, no job | Clean shutdown: sidecar `shutdown`, then tray removed, then process exit. |
| Explicit **Quit**, job running | Decision D-7. Recommended: ask. *Let it finish in the background* keeps the worker (nothing else of the app stays); *Stop at the next safe point* uses the cooperative cancel (4.4). |

Changes to earlier sections: 3.4 gains "the sidecar is started on demand and may also exit after 5 idle minutes; a
restart for that reason is not a crash and does not count against the back-off"; 3.1 gains "the worker is not a child
that dies with the sidecar" (spawned detached, hidden, own process group on Windows).

### 11.3 CPU

- **Events instead of polling.** Job progress and completion arrive as events over the pipe (4.1). The renderer never
  runs a timer to ask "is it done yet".
- **Dashboard refresh.** Data is read when a screen opens, when the window gets focus, and when the user presses
  *Refresh*. The scheduled refresh task also writes the database while the app is open; to show its news without
  polling, main watches the **data folder** with an operating-system file-change notification (`fs.watch`), debounced
  to at most one re-query per 2 seconds, and only while the window is visible. No watcher runs while the window is
  hidden. If this proves unreliable in measurement, fall back to "refresh on focus" only.
- **No idle timers.** The only timers are the 5-minute idle shutdown and short debounces. Each is a single `setTimeout`
  that is cleared when it is no longer needed.
- **Heavy work stays off the main thread.** Electron main only forwards messages. Parsing, SQL, rendering a large
  preview and all network calls happen in Python or in the renderer, never in main.
- **Incremental updates.** Events carry the changed item (a job's counters, one recipient row) so the renderer updates
  that row, not the whole list.

### 11.4 Memory

- Routes and heavy components (campaign builder, preview, charts) are loaded with `React.lazy`; the first window
  contains only the shell.
- **Every list method takes `limit` and a cursor** and has a maximum page size (default 50, maximum 200). A method that
  could return a whole history or the full contact list is rejected in review. Counts come from `COUNT(*)` queries, not
  from loading rows.
- Records live in one place. The renderer keeps a keyed cache (id to record) and views are built from it; lists hold
  ids, not copies. Large previews are rendered on demand and dropped when the screen closes.
- Every `addEventListener`, subscription, `setTimeout` and `fs.watch` has a matching clean-up in the same component or
  module. A lint rule (`react-hooks/exhaustive-deps` as an error) and a test that mounts and unmounts each screen
  and asserts that the listener count returns to zero back this up.
- Leaks are found by measurement (11.7), not by guessing: heap snapshots before and after repeated open/close cycles.

### 11.5 Python and SQLite

- Python stays the **only** place with business rules (section 1). Nothing here moves a rule into JavaScript.
- The sidecar uses **read-only** connections (`connect(..., read_only=True)`), opened per request or kept for a short
  time and closed with the sidecar. A status query reads indexed columns or `COUNT(*)`, never scans a table to filter in
  Python. A test pins this with `EXPLAIN QUERY PLAN` for each status query.
- Anything that writes or calls Google runs in a **worker process** that exits when its job ends. A test asserts that no
  worker process remains after success, failure and cancel.
- No background writes: the sidecar writes nothing while idle (no heartbeat rows, no "last seen" updates). Job state is
  written only when it changes.
- The `RunLock` is the only coordination between the app, workers and the scheduled tasks. No second lock, no extra
  lock file.

### 11.6 Windows integration

- The scheduled refresh (every 15 minutes) and the tracking server (at logon) are **not changed or replaced**, and keep
  working when the app is closed or not installed. The app shows their health only (section 1).
- All child processes are started with `windowsHide: true` and an argument array (3.4); no console window ever appears.
- Install is **per user** (NSIS, section 7): no administrator rights, no Windows service, no driver, no system-wide
  registry key. Start with Windows uses the `HKCU` Run key only; uninstalling removes it.

### 11.7 Measuring it

A script (`scripts/bench/`) and a short manual checklist produce the numbers below on a real Windows machine. Results
are stored in `docs/design/benchmarks.md` with the machine, versions and date. Python-side numbers are measured first
(D5b), Electron-side after D6.

| What | How | Target to validate (not a claim) |
|---|---|---|
| Cold start to tray icon | Time from process start to tray ready, 10 runs, first run after reboot noted separately | Recorded; goal is well under the time a user notices |
| First dashboard paint | Time from *Open Polyspan* to data on screen, including lazy sidecar start | Recorded; sidecar start reported separately |
| Idle CPU | Average CPU of the whole process tree over 10 minutes, after start-up settles (first 2 minutes ignored) | About 0 % |
| Idle memory | Working set of every Polyspan process, tray only and with window hidden | Recorded; goal: no Python process at all when idle |
| Idle processes | Process count 6 minutes after the last request | No sidecar, no worker; exactly one main |
| Idle network | A packet capture (or `netstat` sampling) of 10 idle minutes | No connection initiated by the app |
| Idle disk writes | File-system activity of the data folder over 10 idle minutes (Process Monitor) | No writes by the app |
| Campaign run | Wall time, peak memory and CPU of a plan and a (dry-run) send of 1,000 and 10,000 recipients | Recorded; memory must not grow with the recipient count beyond the page size |
| Large preview | Time and peak memory to render a preview for a 10,000-row source | Recorded; paged |
| Soak, 8-12 hours | Window opened and closed every 15 minutes, scheduled refresh running, one dry-run job per hour; memory sampled every minute | Memory returns to a stable level; no sustained growth; no duplicate or stuck process |

A target that is missed is reported and fixed or explicitly accepted by the maintainer; it is not edited out.

### 11.8 Safeguards that do not change

`DRY_RUN` and `ENABLE_EMAIL_SENDING` stay closed by default and are not settable over IPC. Duplicate-send prevention
(`tab|email` keys, reservation, last-moment re-check) is untouched. An uncertain send is never retried automatically.
The `RunLock` and the scheduled tasks keep today's behaviour. No Python business logic is rewritten in JavaScript. The
518-test baseline stays green, and each item above comes with its own tests (idle shutdown with a fake clock, a job that
survives a closed window, no leftover workers, page-size limits, listener clean-up).

### 11.9 Honest limits

- An Electron process that stays resident in the tray has a memory floor of tens of megabytes, because it carries a
  browser runtime. The design reduces what it adds (no window, no Python, no timers) but cannot reach zero memory. The
  alternative that does is no resident process, relying on the scheduled tasks only; Tauri (section 2) is smaller but
  adds Rust. If measurement shows the resident cost is unacceptable, the fallback is "no tray: start the app only when
  the user opens it".
- Operating-system file notifications can be missed on some network or cloud-synced folders. The data folder under
  `%APPDATA%` is local, which is why this design needs that location (D-6).
