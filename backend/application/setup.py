"""Start-up and configuration: status checks, database preparation, Google client import, sign-in, sheet inspection
and the explicit import of an existing installation.

Nothing here changes the safety locks (`DRY_RUN`, `ENABLE_EMAIL_SENDING`): they are only reported. An existing
installation's `.env` is never copied by the import, so the user stays the only one who can open the locks.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import datetime
from typing import Any, Callable, Optional

from backend.application.context import AppContext
from backend.application.errors import AppError, Busy, NotFound, ValidationFailed
from backend.infrastructure.database import MigrationError, migrate, status as schema_status

LOCK_WAIT_SECONDS = 5


def _stamp() -> str:
    return datetime.now().strftime('%Y%m%d-%H%M%S')


def database_state(ctx: AppContext) -> dict[str, Any]:
    try:
        info = schema_status(ctx.db_path)
    except MigrationError as exc:
        return {'path': ctx.db_path, 'exists': True, 'ready': False, 'current': None, 'latest': None,
                'pending': [], 'error': str(exc)}
    return {'path': ctx.db_path, 'exists': info['exists'], 'ready': info['exists'] and not info['pending'],
            'current': info['current'], 'latest': info['latest'], 'pending': info['pending'], 'error': None}


def template_files(folder: str) -> int:
    if not os.path.isdir(folder):
        return 0
    return sum(1 for f in os.listdir(folder)
               if f.endswith('.txt') and not f.endswith('_subject.txt')
               and os.path.isfile(os.path.join(folder, f[:-4] + '_subject.txt')))


def app_status(ctx: AppContext) -> dict[str, Any]:
    """Everything the start screen needs. Reads only; never returns a secret or a setting's value."""
    from backend.integrations.google import client_configured, sign_in_state

    db = database_state(ctx)
    client = {'ok': True, 'reason': None} if ctx.demo else client_configured(ctx)
    auth = sign_in_state(ctx)
    try:
        tracking = {'enabled': ctx.tracking().enabled, 'error': None}
    except ValueError as exc:
        tracking = {'enabled': None, 'error': str(exc)}
    checks = [
        {'id': 'database', 'ok': db['ready'],
         'message': 'Database ready' if db['ready'] else (
             db['error'] or ('No database yet' if not db['exists'] else 'The database needs an upgrade'))},
        {'id': 'google_client', 'ok': client['ok'],
         'message': ('Google OAuth client found' if client['ok']
                     else 'Import your Google OAuth client (credentials.json)')},
        {'id': 'google_sign_in', 'ok': auth['signed_in'] and auth['scopes_ok'],
         'message': 'Signed in to Google' if auth['signed_in'] and auth['scopes_ok'] else (
             'Sign in again: a permission is missing' if auth['signed_in'] else 'Not signed in to Google')},
        {'id': 'tracking', 'ok': tracking['error'] is None,
         'message': tracking['error'] or ('Open/click tracking is ON' if tracking['enabled'] else 'Tracking is off')},
    ]
    return {
        'home': ctx.home, 'env_file': ctx.env_file, 'env_file_exists': os.path.isfile(ctx.env_file),
        'demo': ctx.demo,
        'safety': {'dry_run': ctx.dry_run, 'sending_enabled': ctx.sending_enabled, 'locks_open': ctx.locks_open},
        'tracking': tracking, 'database': db,
        'google': {'client_ok': client['ok'], 'client_problem': client['reason'], **auth},
        'templates_dir': {'path': ctx.templates_dir, 'importable': template_files(ctx.templates_dir)},
        'checks': checks,
        'ready': all(c['ok'] for c in checks[:3]),
    }


def _run_lock(ctx: AppContext):
    from services.run_lock import RunLock

    lock = RunLock(ctx.lock_path)
    if not lock.acquire(LOCK_WAIT_SECONDS):
        raise Busy('Another Polyspan job is running (perhaps the scheduled refresh). Try again in a minute.')
    return lock


def prepare_database(ctx: AppContext, *, lock_held: bool = False,
                     progress: Callable[[dict], None] = lambda _: None) -> dict[str, Any]:
    """Create or upgrade the database, backing up an existing database before applying migrations.

    Job workers already hold the shared RunLock; direct callers acquire it here.
    """
    lock = None if lock_held else _run_lock(ctx)
    try:
        progress({'stage': 'preparing database'})
        report = migrate(ctx.db_path)
        progress({'stage': 'database ready'})
    except MigrationError as exc:
        raise AppError(f'The database was not changed: {exc}') from exc
    finally:
        if lock is not None:
            lock.release()
    return {'from_version': report.from_version, 'to_version': report.to_version, 'applied': list(report.applied),
            'backup_path': report.backup_path}


def import_client(ctx: AppContext, source: str, *, lock_held: bool = False) -> dict[str, Any]:
    """Validate and import a small Google OAuth client file without exposing its contents."""
    from backend.integrations.google import MAX_CLIENT_FILE_BYTES, check_client_json

    if not os.path.isfile(source):
        raise NotFound('That file does not exist.')
    lock = None if lock_held else _run_lock(ctx)
    try:
        # Bound the read as well as checking the size to avoid loading an unexpectedly large file.
        if os.path.getsize(source) > MAX_CLIENT_FILE_BYTES:
            raise ValidationFailed('That file is too large to be a Google OAuth client file.')
        with open(source, encoding='utf-8') as f:
            text = f.read(MAX_CLIENT_FILE_BYTES + 1)
        if len(text.encode('utf-8')) > MAX_CLIENT_FILE_BYTES:
            raise ValidationFailed('That file is too large to be a Google OAuth client file.')
        problems = check_client_json(text)
        if problems:
            raise ValidationFailed('This is not a usable OAuth client file: ' + problems[0])
        dest = ctx.credentials_file
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        backup = None
        if os.path.isfile(dest):
            with open(dest, encoding='utf-8') as f:
                if f.read(MAX_CLIENT_FILE_BYTES + 1) == text:
                    return {'imported': True, 'unchanged': True, 'backup_path': None}
            backup = f'{dest}.bak-{_stamp()}'
            suffix = 1
            while os.path.exists(backup):
                suffix += 1
                backup = f'{dest}.bak-{_stamp()}-{suffix}'
            os.replace(dest, backup)
        tmp = dest + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(text)
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return {'imported': True, 'unchanged': False, 'backup_path': backup}
    finally:
        if lock is not None:
            lock.release()


def sign_in(ctx: AppContext) -> dict[str, Any]:
    """Interactive Google sign-in in the system browser (the existing installed-app flow)."""
    from backend.integrations.google import clients, sign_in_state

    clients(ctx, interactive=True)
    return sign_in_state(ctx)


def inspect_sheet(ctx: AppContext, conn: Optional[sqlite3.Connection], url: str, worksheet: Optional[str],
                  template_id: Optional[int]) -> dict[str, Any]:
    """Worksheets of a spreadsheet; with `worksheet`, its headers and suggested column mapping."""
    from backend.application import campaigns
    from backend.integrations.google import clients

    sheet_id = campaigns.spreadsheet_id(url)
    _gmail, sheets = clients(ctx, interactive=False)
    try:
        tabs = sheets.list_tabs(sheet_id)
    except Exception as exc:   # HttpError 404/403 and friends: say it plainly
        raise ValidationFailed(f'Could not open that spreadsheet ({type(exc).__name__}). Check the address and that '
                               'the signed-in Google account can open it.') from exc
    out: dict[str, Any] = {'spreadsheet_id': sheet_id, 'tabs': tabs, 'worksheet': None}
    if not worksheet:
        return out
    if worksheet not in tabs:
        raise ValidationFailed(f'There is no worksheet named {worksheet!r} in that spreadsheet.')
    values = sheets.get_tab_values(sheet_id, worksheet)
    headers = [str(h) for h in (values[0] if values else [])]
    rows = sum(1 for r in values[1:] if any(str(x).strip() for x in r))
    variables: list[str] = []
    if template_id and conn is not None:
        variables = [r['variable_name'] for r in conn.execute(
            'SELECT variable_name FROM template_variables WHERE template_id=? ORDER BY id', (template_id,))]
    out.update(worksheet=worksheet, headers=headers, rows=rows,
               email_column=campaigns.guess_email_column(headers),
               has_status_column=campaigns.DEFAULT_STATUS_COLUMN.casefold().replace(' ', '') in
               {h.casefold().replace(' ', '').replace('_', '') for h in headers},
               mapping=campaigns.auto_map(variables, headers))
    return out


# -- explicit import of an existing installation -----------------------------------------------------------------------
FILES = ('credentials.json', 'token.json', 'tab_mapping.json', os.path.join('logs', 'tracking.json'))


def _db_is_empty(path: str) -> bool:
    conn = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        for table in ('messages', 'templates', 'campaigns'):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                if conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]:   # noqa: S608 - fixed table names
                    return False
        return True
    finally:
        conn.close()


def _restore_jobs(path: str, preserved_jobs: list[dict[str, Any]]) -> None:
    """Keep the destination home's job history when its empty database is replaced by an import."""
    if not preserved_jobs:
        return
    conn = sqlite3.connect(path)
    try:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(jobs)")]
        if not columns:
            return
        names = ', '.join(f'"{name}"' for name in columns)
        placeholders = ', '.join('?' for _ in columns)
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('DELETE FROM jobs')
        for job in preserved_jobs:
            conn.execute(f'INSERT INTO jobs ({names}) VALUES ({placeholders})',
                         [job.get(name) for name in columns])
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def import_installation(ctx: AppContext, source: str, progress: Callable[[dict], None] = lambda _: None,
                        *, lock_held: bool = False,
                        preserved_jobs: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    """Copy an existing Polyspan folder's data into the home. Never deletes or changes anything in `source`, never
    overwrites a file in the home (an EMPTY database made by "Prepare database" is set aside, not deleted), and never
    copies `.env`."""
    source = os.path.abspath(source)
    if not os.path.isdir(source):
        raise NotFound('That folder does not exist.')
    if os.path.normcase(source) == os.path.normcase(os.path.abspath(ctx.home)):
        raise ValidationFailed('That folder is already the Polyspan home.')
    copied: list[str] = []
    skipped: list[dict[str, str]] = []
    notes: list[str] = []
    lock = None if lock_held else _run_lock(ctx)
    try:
        progress({'stage': 'copying configuration files', 'completed': 0, 'total': len(FILES)})
        for index, rel in enumerate(FILES, start=1):
            _copy_file(os.path.join(source, rel), ctx.path(rel), rel, copied, skipped)
            progress({'stage': 'copying configuration files', 'completed': index, 'total': len(FILES)})
        for folder, suffix in (('templates', '.txt'), ('assets', '.pdf')):
            src_dir = os.path.join(source, folder)
            if os.path.isdir(src_dir):
                names = sorted(os.listdir(src_dir))
                candidates = [name for name in names if name.endswith(suffix)
                              and os.path.isfile(os.path.join(src_dir, name))]
                for index, name in enumerate(candidates, start=1):
                    rel = os.path.join(folder, name)
                    _copy_file(os.path.join(src_dir, name), ctx.path(rel), rel, copied, skipped)
                    progress({'stage': f'copying {folder}', 'completed': index, 'total': len(candidates)})
        progress({'stage': 'copying the database'})
        src_db = os.path.join(source, 'data', 'tracking.db')
        if os.path.isfile(src_db):
            dest_db = ctx.db_path
            if os.path.isfile(dest_db) and not _db_is_empty(dest_db):
                skipped.append({'item': 'data/tracking.db', 'reason': 'the home already has a database with data'})
            else:
                if os.path.isfile(dest_db):
                    aside = f'{dest_db}.empty-before-import-{_stamp()}'
                    suffix = 1
                    while os.path.exists(aside):
                        suffix += 1
                        aside = f'{dest_db}.empty-before-import-{_stamp()}-{suffix}'
                    os.replace(dest_db, aside)
                    notes.append(f'The empty database that was there was kept as {os.path.basename(aside)}.')
                os.makedirs(os.path.dirname(dest_db), exist_ok=True)
                src = sqlite3.connect(f'file:{src_db}?mode=ro', uri=True)
                dst = sqlite3.connect(dest_db)
                try:
                    src.backup(dst)   # consistent copy even if the old installation is running
                finally:
                    dst.close()
                    src.close()
                copied.append('data/tracking.db')
        if os.path.isfile(os.path.join(source, '.env')):
            notes.append('Your .env file was NOT copied: the safety switches and other settings are yours to set. '
                         f'Configure them separately in {ctx.env_file} if needed.')
        if 'data/tracking.db' in copied:
            progress({'stage': 'upgrading the copied database'})
            report = prepare_database(ctx, lock_held=True, progress=progress)
            if preserved_jobs is not None:
                _restore_jobs(ctx.db_path, preserved_jobs)
            if report['backup_path']:
                notes.append(f'The copied database was upgraded; its pre-upgrade copy is {report["backup_path"]}.')
    finally:
        if lock is not None:
            lock.release()
    notes.append('Nothing in the original folder was changed or deleted. Use only ONE folder from now on: set '
                 f'POLYSPAN_HOME={ctx.home} for the command line and scheduled tasks too.')
    return {'source': source, 'home': ctx.home, 'copied': copied, 'skipped': skipped, 'notes': notes}


def _copy_file(src: str, dest: str, label: str, copied: list, skipped: list) -> None:
    if not os.path.isfile(src):
        return
    label = label.replace(os.sep, '/')
    if os.path.exists(dest):
        skipped.append({'item': label, 'reason': 'already exists in the home'})
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    shutil.copy2(src, dest)
    copied.append(label)
