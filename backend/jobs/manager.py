"""Start detached workers and reconcile jobs when a desktop client reconnects."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from threading import Lock

from backend.application.context import AppContext
from backend.application.db import open_db
from backend.application.errors import AppError, NotFound, NotReady, ValidationFailed
from backend.jobs import JOB_KINDS, TERMINAL, store
from services.run_lock import RunLock

START_GRACE_SECONDS = 30
HEARTBEAT_SECONDS = 25


def _positive(value, field):
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise ValidationFailed(f'{field} must be a positive integer.')
    return value


def _start_params(params):
    kind = params.get('kind')
    if kind not in JOB_KINDS:
        raise ValidationFailed('Choose a supported job kind.')
    args = params.get('params', {})
    if not isinstance(args, dict):
        raise ValidationFailed('Job parameters must be an object.')
    campaign_id = None
    fields = {}
    if kind in ('campaign.plan', 'campaign.send', 'campaign.refresh'):
        campaign_id = _positive(args.get('campaign_id'), 'campaign_id')
    if kind == 'campaign.send':
        fields = {key: _positive(args.get(key), key) for key in ('plan_job_id', 'confirm_count')}
        fields['plan_token'] = args.get('plan_token')
    elif kind == 'setup.import_installation':
        source = args.get('source')
        if not isinstance(source, str) or not source.strip():
            raise ValidationFailed('source must be a non-empty path.')
        fields['source'] = source
    elif kind == 'setup.import_client':
        source = args.get('source')
        if not isinstance(source, str) or not source.strip():
            raise ValidationFailed('source must be a non-empty path.')
        fields['source'] = source
    elif kind == 'sheets.inspect':
        for key in ('url', 'worksheet'):
            value = args.get(key)
            if (key == 'url' or value is not None) and (not isinstance(value, str) or not value.strip()):
                raise ValidationFailed(f'{key} must be non-empty text.')
            fields[key] = value
        if args.get('template_id') is not None:
            fields['template_id'] = _positive(args['template_id'], 'template_id')
    return kind, fields, campaign_id


def spawn_worker(ctx: AppContext, job_id: int) -> subprocess.Popen:
    env = dict(os.environ, POLYSPAN_HOME=ctx.home, POLYSPAN_ENV_FILE=ctx.env_file, TRACKING_DB_PATH=ctx.db_path)
    detach = (
        {'creationflags': subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
         'startupinfo': _hidden_startup()}
        if os.name == 'nt' else {'start_new_session': True}
    )
    return subprocess.Popen(
        [sys.executable, '-m', 'backend.jobs.worker', str(job_id)],
        env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True, **detach,
    )


def _hidden_startup():
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = subprocess.SW_HIDE
    return info


class JobManager:
    def __init__(self):
        self._children = {}
        self._observed = {}
        self._mutex = Lock()
        self._sequence = 0

    def _reconcile(self, ctx, conn):
        exited = set()
        for key, child in list(self._children.items()):
            if child.poll() is not None:
                exited.add(key)
                del self._children[key]
        for row in store.active(conn):
            job_id = row['id']
            child_key = (ctx.db_path, job_id)
            if child_key in self._children:
                continue
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(row['created_at'])).total_seconds()
            if row['status'] == 'queued' and child_key not in exited and age < START_GRACE_SECONDS:
                continue
            # The OS releases this liveness lock on process exit; a recycled PID is irrelevant.
            lock = RunLock(store.job_lock_path(ctx.home, job_id))
            if lock.acquire():
                try:
                    store.interrupt(conn, job_id)
                finally:
                    lock.release()

    def request(self, method, params):
        if not isinstance(params, dict):
            raise ValidationFailed('Job parameters must be an object.')
        ctx = AppContext.load()
        with self._mutex:
            if method == 'jobs.start':
                kind, args, campaign_id = _start_params(params)
                if kind == 'setup.prepare_database':
                    try:
                        initial = open_db(ctx.db_path, write=True)
                    except NotReady:
                        # Before the first migration there is no jobs table to queue against.
                        # Bootstrap the database, then persist the completed setup job in that new table.
                        from backend.application.setup import prepare_database

                        result = prepare_database(ctx)
                        with closing(open_db(ctx.db_path, write=True)) as bootstrapped:
                            job_id = store.create(bootstrapped, kind, args, campaign_id)
                            store.set_running(bootstrapped, job_id, os.getpid())
                            store.finish(bootstrapped, job_id, 'succeeded', result=result)
                        self._observed[(ctx.db_path, job_id)] = (None, 0)
                        return {'job_id': job_id}
                    else:
                        initial.close()
                with closing(open_db(ctx.db_path, write=True)) as conn:
                    self._reconcile(ctx, conn)
                    if campaign_id is not None:
                        from backend.application.campaigns import get_campaign
                        get_campaign(conn, campaign_id)
                    job_id = store.create(conn, kind, args, campaign_id)
                    try:
                        self._children[(ctx.db_path, job_id)] = spawn_worker(ctx, job_id)
                    except OSError as exc:
                        store.finish(conn, job_id, 'failed', code='INTERNAL',
                                     message='Could not start the job worker.')
                        raise AppError('Could not start the job worker.', {'job_id': job_id}) from exc
                    self._observed[(ctx.db_path, job_id)] = (None, 0)
                    return {'job_id': job_id}

            with closing(open_db(ctx.db_path, write=True)) as conn:
                self._reconcile(ctx, conn)
                if method == 'jobs.list':
                    limit = _positive(params.get('limit', 50), 'limit')
                    if limit > 100:
                        raise ValidationFailed('limit cannot exceed 100.')
                    cursor = params.get('cursor')
                    if cursor is not None:
                        _positive(cursor, 'cursor')
                    rows = store.recent(conn, limit + 1, cursor)
                    return {'jobs': [store.public(row, with_result=False) for row in rows[:limit]],
                            'next_cursor': rows[limit - 1]['id'] if len(rows) > limit else None}
                job_id = _positive(params.get('job_id'), 'job_id')
                store.get(conn, job_id)
                if method == 'jobs.cancel':
                    store.request_cancel(conn, job_id)
                    self._observed.setdefault((ctx.db_path, job_id), (None, 0))
                return store.public(store.get(conn, job_id))

    def events(self):
        ctx = AppContext.load()
        try:
            conn = open_db(ctx.db_path, write=True)
        except NotReady:
            return []
        with self._mutex, closing(conn):
            self._reconcile(ctx, conn)
            for row in store.active(conn):
                self._observed.setdefault((ctx.db_path, row['id']), (None, 0))
            events = []
            now = time.monotonic()
            for key, (previous, last_event) in list(self._observed.items()):
                db_path, job_id = key
                if db_path != ctx.db_path:
                    continue
                try:
                    row = store.get(conn, job_id)
                except NotFound:
                    # The setup import may be swapping databases between copying and restoring
                    # the destination home's job history. The next event tick will see it again.
                    continue
                terminal = row['status'] in TERMINAL
                snapshot = store.public(row, with_result=terminal)
                if snapshot == previous and now - last_event < HEARTBEAT_SECONDS:
                    continue
                self._sequence += 1
                events.append({'event': 'job.finished' if terminal else 'job.progress',
                               'job_id': job_id, 'seq': self._sequence, 'data': snapshot,
                               'heartbeat': snapshot == previous})
                if terminal:
                    del self._observed[key]
                else:
                    self._observed[key] = (snapshot, now)
            return events
