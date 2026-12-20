# Desktop application: milestone specifications

Status: **proposal, written 2026-12-09. No desktop code exists.** Work happens on the `desktop-app` branch and is
merged into `main` after the MVP. This file turns the milestones of the tracking issue into guidance a contributor can
build from. Read [desktop-architecture.md](desktop-architecture.md) first: it decides the process model, the IPC
contract, credentials, packaging and the performance rules (section 11). Nothing here overrides it.

**How to use this file.** Every milestone has the same sections: goal, screens (UI), operations (logic), data and
safety, performance, tests, done when, and not included. A task issue links to the section it implements. Milestones
M1 and M2 are specified in full. M3 to M8 are outlined only; each is specified in detail, and reviewed, **before**
its first task issue is opened, because they depend on decisions that are not made yet.

## 0. Rules for every milestone

- **Python owns the rules.** A screen shows data and asks for operations. It never recomputes a count, a status, a
  skip reason or a send decision. If a number is needed, add it to the Python side and the contract.
- **Safety locks are read-only in the app.** `DRY_RUN` and `ENABLE_EMAIL_SENDING` are shown, never changed. The text
  that explains how to change them points to the env file.
- **No secrets in the renderer.** Tokens, client secrets, env values and full contents of `credentials.json` never cross
  the IPC boundary. Logs and error messages carry no full email addresses.
- **Every list is paginated** (`limit`, cursor; default 50, maximum 200) and every route and heavy component is
  lazy-loaded.
- **No polling, no idle timers.** Data loads when a screen opens, when the window gets focus, on an event, or on
  *Refresh*.
- **Every operation is either a query or a job.** A query is a read and answers directly. Anything that writes, takes
  the `RunLock` or calls Google is a job with progress events and a job id (design document, 4.4).
- **Every state is designed.** Each screen has: loading, empty, error, busy (another job holds the lock) and normal.
  Error text says what happened and what to do, in plain words.
- **Tests with fakes only.** No real email, no real Google, no real `.env`. The existing tests (518 at the time of
  writing) stay green. Each milestone adds tests and updates `docs/IMPLEMENTATION_STATUS.md`.
- **Numbers are measured, not promised.** A performance figure goes into documentation only after the benchmark
  harness (D5b) has produced it.

### UI conventions (all milestones)

- **Look.** Reuse the project's brand: paper `#F8F7F2`, ink `#171717`, lime `#C7F464`, lavender `#B9A5FF`. Lime and
  lavender are **fills behind ink text only**, never text on paper. Green `#4CAF50`, orange `#FF9800` and red
  `#FF5252` mark real states only, and always with a text label as well (never colour alone).
- **Layout.** A fixed left navigation (Status, Templates, then later items), a content area, and a status line that
  shows "busy" when a job holds the lock. Minimum window 900 x 600; no horizontal scrolling at that size.
- **Accessibility.** Everything works with the keyboard; focus is always visible; text meets WCAG 2.2 AA contrast;
  controls have labels; animation respects the system "reduce motion" setting; no information only in an icon.
- **Text.** Plain English, short sentences, no jargon (say "sign in", not "OAuth flow"). All text lives in one place so
  it can be reviewed and translated later.
- **No remote content.** No web fonts from the internet, no analytics, no external images. Bundle everything.

### Backend that already exists (draft, untested)

`backend/application/` contains early versions of `setup.py` (`app_status`, `prepare_database`, `import_client`,
`sign_in`, `inspect_sheet`, `import_installation`), `templates.py`, `campaigns.py`, `history.py` and `runner.py`, and
`backend/jobs/`. They are **not tested** and have no contract. Contributors treat them as a starting point: read
them, write tests for what you use (roadmap Phase 1), and change them where this file says so.

## M0. Foundations (tasks D1 to D5b)

Goal: the pieces every screen needs. Not repeated here; see the task issues. Done when: `POLYSPAN_HOME` resolves all
paths, the read-only status service answers `hello`, `ping` and `status`, the job runner works with worker processes,
the contracts and generated types exist, and the benchmark harness records a Python-side baseline.

## M1. Shell: an app that opens and shows read-only data

**Goal.** A Windows application that starts to the tray, opens a window on request, and shows two read-only screens:
**Status** and **Templates**. It proves the whole chain (React, preload, main, sidecar, SQLite) and the performance
rules, with no write path at all.

### Screens

1. **Status** (home).
   - A list of checks with an icon, a short label and one line of explanation: database, Google client, Google sign-in,
     tracking. Data: the `checks` and `ready` fields of the status service.
   - A "Safety" card showing `DRY_RUN` and sending as *on* or *off*, with the sentence "These can only be changed in the
     settings file" and the path of that file. No toggle.
   - A "Busy" banner when another job holds the lock ("Another Polyspan job is running. This is normal during the
     scheduled refresh.").
   - States: loading (skeleton), error (sidecar not reachable, with a *Try again* button), ready.
2. **Templates** (read-only list).
   - Table: name, subject, number of variables, last changed. Paginated, 50 per page, with Previous / Next. A search
     box that filters in Python (not in the renderer).
   - Empty state: "No templates yet. Templates are added in a later version; for now they are read from your templates
     folder."
   - Selecting a row opens a read-only detail panel with the subject and the variable names. The body is shown as plain
     text inside a bounded, scrollable box (never as HTML).
3. **Tray menu** (no window needed): *Open Polyspan*, *Quit*. The *Start with Windows* item arrives in task D6b.

### Operations (contract methods)

| Method | Kind | Params | Result | Note |
|---|---|---|---|---|
| `hello` | query | none | protocol version, app version, schema version | First exchange; mismatch shows "reinstall". |
| `app.status` | query | none | the status structure (home, safety, database, google, checks, ready) | Already drafted as `app_status`. Never returns a secret or a setting's value other than the two safety flags. |
| `templates.list` | query | `limit`, `cursor`, `search` | `items`, `next_cursor`, `total` | The draft `list_templates` has no paging: **add it**. |
| `templates.get` | query | `id` | name, subject, body, variables | Read-only. |

New or changed Python code in this milestone: paging for `templates.list`, a `search` filter in SQL, and the contract
files and examples for the four methods above.

### Data and safety

- The renderer receives only what the screen shows. The `home` and `env_file` paths are shown on the Status screen
  and nowhere else.
- The sidecar opens SQLite **read-only**. M1 contains no job and no write.
- The window is created only when the user opens it (design document, 11.1). A start with `--hidden` shows nothing.

### Performance (what to build, what to record)

- First route contains only the shell; **Status** and **Templates** are separate lazy chunks.
- Templates are paged and searched in SQL: opening the screen never loads all templates.
- No timers. Status is read on open, on window focus and on *Refresh*.
- Record, with the benchmark harness (D5b): time from tray ready to first paint of Status, sidecar start time, memory of
  every Polyspan process with the window open and hidden, and the number of processes six minutes after the last
  request. Report the numbers; do not claim them.

### Tests

- Contract: JSON examples for each method validate in Python and TypeScript.
- Python: `app.status` with a demo home (no secrets in the result); `templates.list` paging, search and empty case;
  `templates.get` for a missing id returns `NOT_FOUND`.
- Renderer: each screen in each state (loading, error, empty, ready, busy) with a faked preload; keyboard path through
  the navigation; a test that mounts and unmounts each screen and checks the listener count returns to zero.
- Security: the preload exposes only the four methods; renderer cannot reach `require`, `process` or `fs`; the Content
  Security Policy blocks inline script and remote origins.
- Process: starting with `--hidden` creates no window and no Python process; after closing the window and waiting for
  the idle limit, no sidecar remains.

### Done when

- [ ] `npm run dev` (or the documented command) starts the app on Windows, and the Status and Templates screens work
      against a demo home.
- [ ] No window and no Python process exist after a `--hidden` start.
- [ ] All five states of each screen are implemented and tested.
- [ ] Contract files, generated types and examples are checked in; CI fails if they are stale.
- [ ] The renderer is sandboxed with a strict Content Security Policy, and the preload is a fixed list.
- [ ] Benchmark numbers for the items above are recorded in `docs/design/benchmarks.md`.
- [ ] 518 existing tests still pass, plus the new ones.

### Not included

Writing anything, sign-in, templates editing, start with Windows, packaging, any send.

## M2. Set-up: first run without a terminal

**Goal.** A new or existing user gets from "installed" to "ready" through a guided screen: choose or import the data,
prepare the database, add the Google client file, sign in, and see the health of the scheduled tasks. Nothing is sent.

### Screens

The **Set-up** screen is a short guided list. Each step shows its current state (*done*, *to do*, *blocked: why*) and
can be reopened later from Status. The steps are:

1. **Data folder.** Shows the folder in use. Two choices: *Start empty*, or *Import an existing Polyspan folder*
   (a folder picker; the main process opens the dialog and passes only the chosen path to Python). A result panel lists
   what was copied, what was skipped and why, and the notes, in the words the Python side returns. It states that the
   original folder was not changed and that the `.env` file is **not** copied.
2. **Prepare the database.** One button. Shows the schema version before and after, and the path of the backup if an
   existing database was upgraded.
3. **Google client file.** A *Choose credentials.json* button (file dialog). The file is checked in Python; the
   screen shows only "accepted" or the first problem ("This is not a usable OAuth client file: ..."). The contents are
   never displayed. A short help text explains where to get the file and links to the README section.
4. **Sign in to Google.** A *Sign in* button starts a job. The system browser opens (Google does not allow sign-in in an
   embedded window). The screen shows "Waiting for you in the browser", a *Cancel* button, and then "Signed in" or a
   plain error. If a permission is missing it says "Sign in again: a permission is missing".
5. **Scheduled tasks.** Read-only health of the two Windows scheduled tasks (refresh every 15 minutes and the
   tracking server): found or not found, last run and last result. A line says that these keep running when the app is
   closed and that Polyspan does not change them from here.
6. **Summary.** A checklist matching Status, and the safety card from M1. Text: "Sending is off until you change the
   settings file yourself."

### Operations (contract methods)

| Method | Kind | Params | Result | Note |
|---|---|---|---|---|
| `setup.prepare_database` | job | none | from/to version, applied, backup path | Takes the `RunLock`; backs up before upgrading. Draft: `prepare_database`. |
| `setup.import_installation` | job | `source` (folder) | copied, skipped, notes | Emits `job.progress` stages. Never deletes or changes the source, never overwrites, never copies `.env`. Draft: `import_installation`. |
| `setup.import_client` | query-with-write | `source` (file) | imported, unchanged, backup path | Small and quick; if it keeps a backup it is still a write, so run it as a job to keep one rule. Draft: `import_client`. |
| `setup.sign_in` | job | none | signed in, scopes ok | Opens the system browser. Cancellable. Draft: `sign_in`. |
| `schedule.status` | query | none | per task: found, last run, last result | **New.** Reads the Windows Task Scheduler (`schtasks /query`, read-only). It creates, changes and deletes nothing. |

Errors map to the fixed codes: `BUSY` when the lock is held, `AUTH_REQUIRED` when Google needs a sign-in,
`VALIDATION_FAILED` for a bad file, `NOT_FOUND` for a missing folder.

**Safety decision:** the import deliberately does **not** copy `.env`, so the user alone controls the safety locks.
The design document now matches this behaviour. The main process owns the folder and file dialogs; only the selected
paths are passed to Python, which validates the source before importing.

### Data and safety

- The renderer never receives the contents of `credentials.json`, the token, or any env value.
- `source` paths come from a dialog opened by the main process; the renderer cannot supply an arbitrary path.
- Import never overwrites: an existing file is skipped and reported. An empty database is set aside, not deleted.
- `schedule.status` is read-only. Creating or removing scheduled tasks stays in the PowerShell scripts.
- No step enables sending or opens a safety lock.

### Performance

- The Set-up screen is its own lazy chunk. Nothing runs until a button is pressed.
- Long steps (import, sign-in) are jobs with events, not polling. Closing the window does not stop a running import; the
  reopened window shows the job's current state.
- Record the memory and process count during an import of a large database, and confirm the worker process has exited
  afterwards.

### Tests

- Python: import of a demo folder (copied and skipped lists, `.env` not copied, source untouched, existing files not
  overwritten, empty database set aside); `import_client` with a valid, invalid, oversized and identical file;
  `prepare_database` on a new and an old database with a backup; `schedule.status` against a recorded `schtasks`
  output (no real task needed).
- Jobs: the `RunLock` is released after success, failure and cancel; `BUSY` is returned when the lock is held; no worker
  remains afterwards.
- Renderer: each step in each state; the sign-in waiting and cancel states; error texts are plain and contain no path
  other than the one the user chose; keyboard path through the whole guided list.
- Security: the contents of a test `credentials.json` never appear in any IPC message or log (assert on captured
  traffic).

### Done when

- [ ] A user with a new folder and a user with an existing folder can both reach "ready" using only the app.
- [ ] Import never changes or deletes the original and never copies `.env`.
- [ ] The Google client file and sign-in work against the real Google flow on the maintainer's machine, and against
      fakes in the tests.
- [ ] The scheduled-task health shows correctly when the tasks exist, are missing, or have failed.
- [ ] A running import survives closing the window.
- [ ] Documentation: README "set up the desktop app" section, and the design document corrected as noted above.
- [ ] 518 existing tests still pass, plus the new ones.

### Not included

Creating or editing scheduled tasks, editing the settings file, enabling sending, templates editing, campaigns, a shared
OAuth client, a Google-verified app.

## How the milestones relate to the older campaign-engine plan

[campaign-engine.md](campaign-engine.md) (section 6) lists backend tasks 1 to 14. The milestones below are the
desktop view of the same work. Do not do a task twice: where a milestone says "builds on task N", the backend part is
that task, and the milestone adds the contract methods and the screens.

| Milestone | Builds on campaign-engine task | Draft code in `backend/application/` (untested) |
|---|---|---|
| M3 Templates | 3 (template CRUD); 2 is done | `templates.py` |
| M4 Sources and campaigns | 4 (CSV provider), 5 (Sheets provider), 6 (column mapping), 7 (campaign configuration) | `campaigns.py`, `setup.inspect_sheet` |
| M5 Plan and send | 8 (preview), 9 (execution) | `runner.py`, `backend/jobs/` |
| M6 History and tracking | none new; reuses `services/reports.py` | `history.py` |
| M7 Packaging | none | none |
| M8 Performance sign-off | none | none |
| (not in the MVP) | 10 (follow-up steps), 11 (legacy migration) | none |

Task 12 (typed contracts) is D5 in the tracking issue. Task 13 (Electron UI) is M1 to M6. Task 14 (regression tests) is
continuous: the existing suite stays green in every milestone.

**Facts about the draft code that the milestones depend on** (read on 2026-12-09; none of it is tested):
- `campaigns.py` supports **Google Sheets only**. There is no CSV provider yet.
- Campaign types are `recruiter`, `founder`, `cold`, `followup`, `other`. The default send limit is 50, the
  maximum 500. The status column defaults to `Merge status`.
- Duplicate-send keys stay `<worksheet name>|<email>`, so anyone already emailed from a tab with that name is never
  emailed again from it, whatever started the send.
- A campaign cannot be changed while it runs, and it cannot be deleted once it has sending history.
- `plan_campaign` is a dry run that returns a plan token (a hash of the campaign version and the rows that would be
  sent), an expiry 10 minutes ahead, and a `sending_allowed` flag. `send_campaign` refuses unless the safety locks are
  open, the plan belongs to the campaign, has not expired, was not made stale by an edit, and the confirmed number
  equals the plan's number of unique recipients.
- `history.send_log` and `history.runs` take a `limit` but have **no cursor**. `list_campaigns` and
  `list_templates` take no paging at all. Paging is added by the milestone that first needs it.
- Open-rate, reply and bounce counts are **not** in `history.summary`; they come from `services/reports.py`
  (`track report`).

**Writes are jobs.** Section 4.4 of the design document says anything that writes or calls Google is a job. Small local
writes (saving a template) are the one open question. D5 decides whether short local writes may be direct calls. Until
then, the milestones below call them jobs.

## M3. Templates: create, edit, preview

**Goal.** Create, edit, duplicate, preview and delete templates in the app, with the existing template engine
checking them. A template is plain text (a subject and a body with `{{ variable }}` placeholders), never HTML.

**Builds on** campaign-engine task 3 and `backend/application/templates.py` (`save_template`, `validate`, `preview`,
`delete_template`, `import_folder`), and the template engine in `backend/domain/`.

### Screens
1. **Templates list** (from M1) gains *New*, *Duplicate*, *Delete* and *Import from folder*.
2. **Editor.** Fields: name, description, subject, body. A read-only panel lists the variables found in the text. A
   problems list shows what the engine rejected, in plain words. A banner warns when the text still contains the
   sample marker (for example "[Your Name]"), because a send is refused while it does.
3. **Preview panel.** One input per variable, pre-filled with an example, and the rendered subject and body, plain
   text only. It reports missing variables and values the engine does not allow.
4. **Dialogs.** Unsaved changes; delete confirmation, which explains when a template is used by campaigns and cannot
   be deleted; "a campaign that uses this template is running" when saving is blocked.

### Operations
| Method | Kind | Result | Note |
|---|---|---|---|
| `templates.save` | job (see "Writes are jobs") | the stored template | Create without `id`, update with `id`. Conflicts: duplicate name; a running campaign uses it. |
| `templates.delete` | job | `deleted` id | Refused while any campaign uses it. |
| `templates.import_folder` | job | imported, skipped with reasons | Reads `<name>.txt` and `<name>_subject.txt` pairs; never changes the files. |
| `templates.preview` | query | ok, problems, variables, missing, subject, body | Pure: nothing is stored. |

### Data and safety
- Text is shown and edited as plain text. The body is never rendered as HTML, and there is no
  `dangerouslySetInnerHTML`.
- Validation and rendering happen only in Python. The renderer never decides whether a template is valid.
- A template with sample text cannot be sent (checked again at send time in M5).
- Imports never delete or change the original files.

### Performance
- The editor sends at most one preview request per half second, as a single debounced call, and none while the
  window is hidden. The contract sets a maximum body size; the task decides the number.
- The editor route is lazy-loaded.

### Tests
Python: save, update, duplicate name, delete while used, import skipping existing names and missing subject files,
preview with missing and disallowed values. Renderer: each dialog and state; HTML in a template is shown as text;
unsaved-changes prompt; keyboard path; listener clean-up.

### Done when
- [ ] A template can be created, edited, previewed, duplicated, deleted and imported from the app.
- [ ] Every rule listed under "Data and safety" is covered by a test.
- [ ] The existing tests still pass, plus the new ones.

### Not included
HTML or rich-text templates, attachments, variable defaults, a template library, sharing.

## M4. Sources and campaigns: build a campaign

**Goal.** Build and save a campaign: choose a Google Sheet by pasting its address, pick the worksheet, choose a
template, map columns to variables, and set the options. Nothing is sent.

**Builds on** campaign-engine tasks 4 to 7, `backend/application/campaigns.py` and `setup.inspect_sheet`. The draft
supports Google Sheets only. **Open decision:** whether CSV contacts are part of the MVP. CSV needs a provider that
stores contacts in SQLite (task 4); if it is out, M4 is Sheets only and CSV moves to the roadmap.

### Screens
1. **Campaigns list.** Paged table with name, type, template, worksheet, sent count and the last job's state.
2. **Campaign builder**, as steps: (1) name, description and type; (2) source: paste the spreadsheet address, then
   choose the worksheet from the list the app reads; (3) template; (4) column mapping, with suggested matches
   (names match when equal ignoring case, spaces and underscores), the email column guessed from the headers, and the
   status column (default `Merge status`) that must differ from the email column; (5) options: attach resume
   (yes or no) and the send limit (1 to 500, default 50); (6) review and save.
3. **Problems** are shown next to the field they belong to, from the list the Python side returns, for example "choose
   the column that holds the email address".
4. **Conflicts:** a name already used; the campaign is running; deleting a campaign that has sending history is
   refused with the reason.

### Operations
| Method | Kind | Note |
|---|---|---|
| `sheets.inspect` | job (reads Google) | Returns worksheets, headers and a few sample rows only. Read-only scope. |
| `campaigns.list` | query | Paged (`limit`, cursor). The draft returns everything: add paging. |
| `campaigns.get` | query | One campaign with its mappings. |
| `campaigns.save` | job | Create or update; runs in one transaction; refused while the campaign runs. |
| `campaigns.delete` | job | Refused when it has sending history. |

### Data and safety
- The spreadsheet is chosen by pasted address, parsed on the Python side; only `docs.google.com` addresses and bare ids
  are accepted. The app asks for the read-only Sheets permission; there is no Drive access.
- Duplicate-send keys stay `<worksheet name>|<email>`. Saving a campaign never changes the keys of existing history.
- The renderer sees headers and a few sample rows, never a whole sheet.
- Safety locks are not shown as settings anywhere in the builder.

### Performance
- Lists are paged. Inspecting a sheet reads headers and a bounded number of rows, not the whole worksheet.
- The builder is lazy-loaded and keeps one copy of the campaign draft in state.

### Tests
Python: address parsing (valid, invalid, bare id), auto-mapping, email-column guess, every validation problem, save
and update in a transaction, name conflict, update while running, delete with and without history. Renderer: each
step and state, problems shown beside the right field, keyboard path, listener clean-up.

### Done when
- [ ] A campaign can be created, edited and deleted (when allowed) entirely from the app.
- [ ] Existing duplicate-send keys and history are untouched by saving a campaign (tested).
- [ ] The CSV decision is recorded, and the milestone matches it.
- [ ] The existing tests still pass, plus the new ones.

### Not included
Follow-up sequences, importing the old `tab_mapping.json` (legacy migration), write-back with extra permissions, a
spreadsheet picker that browses Drive, scheduling.

## M5. Plan and send: the safe send

**Goal.** From a saved campaign, run a dry run, review exactly what would be sent, confirm the number, send with
progress, and stop safely if asked. **This is the milestone where the safety rules matter most.** Reviewers check
each rule below against the code before anything merges.

**Builds on** campaign-engine tasks 8 and 9, `backend/application/runner.py` (`plan_campaign`, `send_campaign`) and
`backend/jobs/`.

### Screens
1. **Campaign detail** with a *Run a dry run* button and the history of runs for that campaign.
2. **Plan result.** The number of unique recipients that would be emailed, the number of duplicate rows, the number
   that need attention, counts by status, a paged table of rows with the reason for each skip, and previews of the
   first few messages as plain text. It shows the expiry time as text (no live countdown). Problems are blocking
   banners: the worksheet was not found, columns are missing, or the template still has sample text.
3. **Sending is off.** When the plan says `sending_allowed` is false, the Send button is disabled and the screen says
   that sending is switched off, and that the settings file is the only place to change it. There is no toggle.
4. **Confirm.** The user types the number of emails that the plan reports. The Send button stays disabled until the
   number matches.
5. **Progress.** The current stage and `attempted / total`, updated by events, and a *Stop* button.
6. **Result.** Sent, failed, uncertain and cancelled counts, with a plain explanation of each. An **uncertain** send
   is explained as "may or may not have been delivered; Polyspan will never retry it automatically; check your Sent
   folder", and appears under "needs attention" in M6.

### Operations
| Method | Kind | Note |
|---|---|---|
| `campaigns.plan` | job | A dry run. Returns the plan, the token and the expiry (10 minutes). Sends nothing and writes nothing to the sheet. |
| `campaigns.send` | job | Needs the plan's job id and the confirmed count. Refused as `SENDING_LOCKED` when the locks are closed. |
| `jobs.cancel` | query-with-effect | Cooperative: the worker stops at the next recipient, never between reservation and the Gmail call. |
| `jobs.get`, `jobs.list` | query | Let a reopened window catch up. |

### Rules that must hold (each needs a test)
1. The safety locks (`DRY_RUN`, `ENABLE_EMAIL_SENDING`) are read fresh from the settings file, never from the
   renderer, and are not changeable over IPC.
2. The renderer never sends a recipient list. It names a campaign and confirms a plan that Python computed.
3. A send is refused if the plan expired, belongs to another campaign, did not finish, or the campaign or template
   was edited after it.
4. The confirmed number must equal the plan's number of unique recipients, and the send never exceeds it.
5. Before sending, the check for replies and bounces must complete; if it fails, nothing is sent (fail closed).
6. Just before sending, the plan is recomputed; if the sheet or the history changed, nothing is sent.
7. Duplicate prevention and the reservation of each send are done by the existing engine, unchanged.
8. An uncertain send is never retried automatically, and cancelling cannot cause a double send.
9. Only one job at a time (the existing `RunLock`, shared with the scheduled refresh).

### Performance
- Progress and completion are events, not polling. The plan returns a bounded number of rows and says when it
  truncated them.
- A running send is not stopped by closing the window; the sidecar stays up while a job runs.

### Tests
Fakes only: no real email or Google, ever. Python: every rule above, including a locked send, an expired plan, an
edited campaign, a wrong confirmed count, a stale plan, a failed refresh, a lock held by another job, a cancel in the
middle and an uncertain result. Renderer: the confirm step, the disabled Send button, the progress and result states.

### Done when
- [ ] A dry run and a (fake) send work end to end in the app with fakes, and a reviewer has checked each of the nine
      rules against the code.
- [ ] The maintainer has done one real send of one email to their own address with the locks opened by hand.
- [ ] The existing tests still pass, plus the new ones.

### Not included
Scheduling, pause and resume, follow-up sequences, retrying an uncertain send, opening the safety locks from the app.

## M6. History and tracking: see what happened

**Goal.** Show what was sent, what needs a human decision, and what happened afterwards (opened, replied, bounced),
with a safe export and a log viewer. Everything here is read-only.

**Builds on** `backend/application/history.py` (`send_log`, `summary`, `runs`, `tail_log`) and the report code in
`services/reports.py` that `python run.py track report` uses.

### Screens
1. **Runs.** Paged list of dry runs and sends: kind, state, campaign, times and a short summary; a detail view.
2. **Send log.** Paged, filterable by campaign and status.
3. **Needs attention.** The sends that are `uncertain` or stuck in `sending`, with the explanation from M5.
4. **Tracking summary.** Sent, opened, replied and bounced counts. These come from the existing report code, not from
   new counting logic in the renderer.
5. **Logs.** A read-only viewer for the application, refresh, desktop and worker logs, the last lines only, with email
   addresses and long tokens masked by Python.

### Operations
| Method | Kind | Note |
|---|---|---|
| `history.runs` | query | Paged. The draft has `limit` only: add a cursor. |
| `history.send_log` | query | Paged and filterable. Same. |
| `history.summary` | query | Includes the "needs attention" list. |
| `tracking.report` | query | Wraps the existing report code. |
| `logs.tail` | query | Bounded lines; masking done in Python. |
| `history.export_csv` | job | Written by Python to a path chosen in a dialog opened by the main process. |

### Data and safety
- Read-only: there is no delete, resend or status edit anywhere in M6.
- Email addresses are personal data. They are shown to the user in their own history, but never written to logs, and
  the export dialog says that the file contains addresses.
- **CSV injection:** every exported cell that starts with `=`, `+`, `-` or `@` is prefixed so a spreadsheet cannot run
  it as a formula.
- Tokens and secrets never appear in any message or log line shown.

### Performance
- Every list is paged and counts come from `COUNT(*)` queries. The log viewer reads only the tail of a file.
- The export streams rows; it does not build the whole file in memory.

### Tests
Python: paging with cursors, filters, the needs-attention list, masking of emails and tokens in log lines, the export
(including formula-prefix cases and an empty history). Renderer: each screen and state, keyboard path, listener
clean-up.

### Done when
- [ ] All five screens work against a demo home with history.
- [ ] The export is safe against formula injection (tested).
- [ ] Log text shows no unmasked email address or token (tested).
- [ ] The existing tests still pass, plus the new ones.

### Not included
Deleting history, resending, editing a message's status, charts, live tracking dashboards.

## M7. Packaging: an installable Windows app

**Goal.** A per-user Windows installer that contains the app and the Python it needs, and that can be built by a
documented command. Builds are unsigned and for local testing until decision D-4 is made.

**Builds on** section 7 of the design document. No draft code exists. **Decisions needed first:** D-4 (signing) and
D-6 (the data folder `%APPDATA%\Polyspan`, with an explicit import that never deletes the originals).

### Deliverables
1. **Python:** the sidecar and the worker frozen with PyInstaller in one-folder mode, shipped as an extra resource.
2. **Installer:** electron-builder with NSIS, per user, no administrator rights, no Windows service.
3. **Hardening:** Electron fuses (no `RunAsNode`, no `NODE_OPTIONS`, ASAR integrity on), navigation and new windows
   blocked, `shell.openExternal` only for `https:` links the app created.
4. **Scheduled tasks:** the PowerShell scripts get a parameter for the packaged executable and keep their
   "plan only unless `-Install`" behaviour.
5. **Uninstall:** removes the program and the start-with-Windows entry. It does not delete the user's data folder
   unless the user chooses to.
6. **Documentation:** the exact build steps and a first-run checklist for a clean Windows machine.
7. **Brand:** the application icon comes from the approved Polyspan logo, with no new logo variants.

### Data and safety
- The installer contains no secrets, no `.env`, no credentials and no database.
- The packaged app never runs with elevated rights and never writes outside its own folder and the data folder.
- A build is not published anywhere by the project's CI unless the maintainer decides to.

### Performance
Installed size, cold start, and idle memory are measured with the harness from D5b and recorded.

### Tests
A smoke test on a clean Windows account or virtual machine: install, start hidden, open, run the Status screen, run a
dry run with a demo home, quit, uninstall. Automated checks for the fuses and for the absence of secrets in the
installer.

### Done when
- [ ] An unsigned installer is built by one documented command.
- [ ] The smoke test passes on a clean machine, without administrator rights.
- [ ] Installed size and start-up numbers are recorded.
- [ ] The existing tests still pass, plus the new ones.

### Not included
Code signing, auto-update, macOS and Linux, store distribution.

## M8. Performance sign-off

**Goal.** Measure the application against the targets in section 11 of the design document, record the results, and
fix or explicitly accept every miss. The numbers are targets to validate, not claims.

**Builds on** the benchmark harness (D5b) and the soak test (D9).

### Deliverables
1. The full set of measurements from section 11.7, for the Python side and the Electron side, on a real Windows
   machine, stored in `docs/design/benchmarks.md` with machine, versions and date.
2. The 8 to 12 hour soak result.
3. A short report: each target, the measured value, and pass, fail or accepted by the maintainer.
4. A follow-up issue for every miss.

### Data and safety
Dry runs and fakes only. No real email is sent during any measurement.

### Done when
- [ ] Every target has a recorded measurement.
- [ ] No claim about speed or memory appears in the README, the website or the release notes before this report
      exists, and every claim made afterwards cites it.
- [ ] Every miss has a follow-up issue or a recorded decision by the maintainer.

### Not included
Optimisations that are not tied to a missed target.

## Open decisions that affect these milestones

| # | Decision | Affects |
|---|---|---|
| 1 | Are CSV contacts part of the MVP, or Sheets only? | M4 |
| 2 | May short local writes (saving a template) be direct calls, or are all writes jobs? | M3, M4 (decided with D5) |
| 3 | Follow-up steps and legacy migration: roadmap, not MVP (recommended). | after M5 |
| 4 | D-4 signing and D-6 data folder. | M7 |
| 5 | D-7 Quit while a job runs; D-8 start with Windows. | M1 (D6b, D7b) |
