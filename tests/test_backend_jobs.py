"""Detached worker lifecycle tests, with fake Google operations only."""

import json
import os
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from backend.application.context import AppContext
from backend.application.db import open_db
from backend.infrastructure.database import migrate
from backend.jobs import store
from backend.jobs.manager import JobManager
from services.run_lock import RunLock
from services.tracking_store import TrackingStore

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def job_home(tmp_path, monkeypatch):
    monkeypatch.setenv('POLYSPAN_HOME', str(tmp_path))
    monkeypatch.setenv('POLYSPAN_ENV_FILE', str(tmp_path / '.env'))
    monkeypatch.setenv('TRACKING_DB_PATH', 'data/tracking.db')
    ctx = AppContext.load()
    migrate(ctx.db_path)
    return ctx


def eventually(read, condition):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        value = read()
        if condition(value):
            return value
        time.sleep(0.025)
    pytest.fail(f'Timed out waiting for worker state: {value!r}')


def assert_locks_released(ctx, job_id):
    for name in (ctx.lock_path, store.job_lock_path(ctx.home, job_id)):
        lock = RunLock(name, timeout=5)
        with lock:
            pass


def test_real_worker_and_restart(job_home):
    # The demo integration is entirely local and cannot send anything.
    Path(job_home.home, '.polyspan-demo').touch()
    manager = JobManager()
    result = manager.request('jobs.start', {'kind': 'auth.sign_in'})
    job_id = result['job_id']
    child = manager._children[(job_home.db_path, job_id)]
    try:
        assert child.wait(timeout=10) == 0
        history = JobManager().request('jobs.list', {})['jobs']
        assert history[0]['id'] == job_id
        assert history[0]['status'] == 'succeeded'
        assert manager.events()[0]['event'] == 'job.finished'
        assert not manager._children
        assert_locks_released(job_home, job_id)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


def test_worker_failure_releases_locks(job_home):
    manager = JobManager()
    job_id = manager.request('jobs.start', {'kind': 'auth.sign_in'})['job_id']
    child = manager._children[(job_home.db_path, job_id)]
    assert child.wait(timeout=10) == 1
    job = manager.request('jobs.get', {'job_id': job_id})
    assert job['status'] == 'failed'
    assert job['error']['code'] == 'AUTH_REQUIRED'
    assert not manager._children
    assert_locks_released(job_home, job_id)


def test_queued_cancel_does_not_start_operation(job_home):
    with closing(open_db(job_home.db_path, write=True)) as conn:
        job_id = store.create(conn, 'auth.sign_in', {}, None)
    manager = JobManager()
    result = manager.request('jobs.cancel', {'job_id': job_id})
    assert result['status'] == 'cancelled'
    assert result['started_at'] is None
    completed = subprocess.run([sys.executable, '-m', 'backend.jobs.worker', str(job_id)],
                               cwd=ROOT, timeout=10, check=False)
    assert completed.returncode == 4
    assert_locks_released(job_home, job_id)


def test_crash_recovers_only_its_reservation_and_never_retries(job_home):
    with closing(open_db(job_home.db_path, write=True)) as conn:
        job_id = store.create(conn, 'campaign.send', {'plan_job_id': 1, 'confirm_count': 1}, None)
    script = """
import os
import sys
from backend.application import runner
from backend.jobs import store, worker
from services.tracking_store import TrackingStore

def interrupted(ctx, conn, campaign, plan, count, job_id, progress, cancelled, *, confirmed_plan_token):
    TrackingStore(ctx.db_path).reserve_send(
        'Demo|first@example.test', 'Demo', 2, 'first@example.test', 'test', 'test', False,
        on_reserve=lambda tx, message_id: store.track_reservation(tx, job_id, message_id),
    )
    os._exit(9)

runner.send_campaign = interrupted
sys.exit(worker.run(int(sys.argv[1])))
"""
    tracking = TrackingStore(job_home.db_path)
    tracking.reserve_send('Demo|other@example.test', 'Demo', 3, 'other@example.test', 'test', 'test', False)
    completed = subprocess.run([sys.executable, '-c', script, str(job_id)], cwd=ROOT, timeout=10, check=False)
    assert completed.returncode == 9
    assert_locks_released(job_home, job_id)
    recovered = JobManager().request('jobs.get', {'job_id': job_id})
    assert recovered['status'] == 'interrupted'
    state, _ = tracking.reserve_send('Demo|first@example.test', 'Demo', 2, 'first@example.test', 'test', 'test', False)
    assert state == 'uncertain'
    assert {row['send_key']: row['state'] for row in tracking.uncertain_messages()} == {
        'Demo|first@example.test': 'uncertain',
        'Demo|other@example.test': 'sending',
    }


def test_worker_survives_sidecar_exit(job_home):
    # Hold the shared lock until the sidecar exits. The fake integration can only
    # finish after the test releases it, which rules out a pre-exit success.
    Path(job_home.home, '.polyspan-demo').touch()
    with RunLock(job_home.lock_path):
        payload = '\n'.join([
            json.dumps({'protocol_version': 1, 'request_id': 'hello', 'method': 'hello', 'params': {}}),
            json.dumps({'protocol_version': 1, 'request_id': 'start', 'method': 'jobs.start',
                        'params': {'kind': 'auth.sign_in'}}),
            '',
        ])
        sidecar = subprocess.run([sys.executable, '-m', 'backend.ipc'], cwd=ROOT, input=payload,
                                 text=True, capture_output=True, timeout=5, check=True)
        job_id = json.loads(sidecar.stdout.splitlines()[1])['result']['job_id']
        job = JobManager().request('jobs.get', {'job_id': job_id})
        assert job['status'] in ('queued', 'running')
    manager = JobManager()
    result = eventually(lambda: manager.request('jobs.get', {'job_id': job_id}),
                        lambda job: job['status'] == 'succeeded')
    assert result['result']['demo']
    assert_locks_released(job_home, job_id)


def test_heartbeat_does_not_write_to_job(job_home, monkeypatch):
    with closing(open_db(job_home.db_path, write=True)) as conn:
        job_id = store.create(conn, 'auth.sign_in', {}, None)
        lock = RunLock(store.job_lock_path(job_home.home, job_id))
        with lock:
            assert store.set_running(conn, job_id, os.getpid())
            manager = JobManager()
            first = manager.events()[0]
            assert first['event'] == 'job.progress'
            assert manager.events() == []
            before = dict(store.get(conn, job_id))
            monkeypatch.setattr('backend.jobs.manager.HEARTBEAT_SECONDS', 0)
            event = manager.events()[0]
            assert event['heartbeat'] is True
            assert event['seq'] > first['seq']
            assert dict(store.get(conn, job_id)) == before


def test_upgrade_from_before_jobs_keeps_existing_tracking(tmp_path):
    from backend.infrastructure.database import load_migrations

    db = str(tmp_path / 'legacy.db')
    migrate(db, load_migrations()[:2])
    tracking = TrackingStore(db)
    _, reservation = tracking.reserve_send('Demo|old@example.test', 'Demo', 2, 'old@example.test', '', '', False)
    tracking.finalize_sent(reservation['id'], 'fake-id')

    report = migrate(db)
    assert report.applied == ('0003_jobs',)
    with closing(open_db(db, write=True)) as conn:
        assert store.create(conn, 'auth.sign_in', {}, None) == 1
        assert conn.execute('SELECT state FROM messages WHERE id=?', (reservation['id'],)).fetchone()[0] == 'sent'


def test_running_worker_honors_cancel_before_operation(job_home):
    Path(job_home.home, '.polyspan-demo').touch()
    manager = JobManager()
    with RunLock(job_home.lock_path):
        job_id = manager.request('jobs.start', {'kind': 'auth.sign_in'})['job_id']
        child = manager._children[(job_home.db_path, job_id)]
        try:
            eventually(lambda: manager.request('jobs.get', {'job_id': job_id}),
                       lambda job: job['status'] == 'running')
            result = manager.request('jobs.cancel', {'job_id': job_id})
            assert result['cancel_requested']
        except BaseException:
            child.kill()
            child.wait(timeout=5)
            raise
    assert child.wait(timeout=10) == 0
    job = manager.request('jobs.get', {'job_id': job_id})
    assert job['status'] == 'cancelled'
    assert job['result'] is None
    assert not manager._children
    assert_locks_released(job_home, job_id)


def test_wire_job_errors_do_not_expose_stored_provider_text(job_home):
    with closing(open_db(job_home.db_path, write=True)) as conn:
        job_id = store.create(conn, 'auth.sign_in', {}, None)
        store.finish(conn, job_id, 'failed', code='NOT_READY',
                     message='Provider details should remain private.',
                     result={'provider_error': 'Provider details should remain private.'})
    job = JobManager().request('jobs.get', {'job_id': job_id})
    assert job['error'] == {'code': 'CONFLICT', 'message': 'The request conflicts with the current state.'}
    assert job['result'] is None


def test_first_setup_job_bootstraps_a_database_before_the_jobs_table_exists(tmp_path, monkeypatch):
    from backend.infrastructure.database import load_migrations

    home = tmp_path / 'first-run'
    home.mkdir()
    monkeypatch.setenv('POLYSPAN_HOME', str(home))
    monkeypatch.setenv('POLYSPAN_ENV_FILE', str(home / '.env'))
    monkeypatch.delenv('TRACKING_DB_PATH', raising=False)
    ctx = AppContext.load()
    assert not os.path.exists(ctx.db_path)

    manager = JobManager()
    job_id = manager.request('jobs.start', {'kind': 'setup.prepare_database'})['job_id']
    job = manager.request('jobs.get', {'job_id': job_id})

    assert job['status'] == 'succeeded'
    assert job['result']['from_version'] == 0
    assert job['result']['to_version'] == len(load_migrations())
    assert job['result']['applied']
    assert manager.events()[0]['event'] == 'job.finished'
    assert_locks_released(ctx, job_id)


def test_setup_client_import_runs_in_a_worker_and_releases_the_run_lock(job_home, tmp_path):
    source = tmp_path / 'credentials.json'
    source.write_text(json.dumps({
        'installed': {
            'client_id': 'desktop-client.apps.googleusercontent.com',
            'auth_uri': 'https://accounts.google.com/o/oauth2/auth',
            'token_uri': 'https://oauth2.googleapis.com/token',
        }
    }), encoding='utf-8')

    manager = JobManager()
    job_id = manager.request('jobs.start', {
        'kind': 'setup.import_client',
        'params': {'source': str(source)},
    })['job_id']
    child = manager._children[(job_home.db_path, job_id)]
    assert child.wait(timeout=10) == 0

    job = manager.request('jobs.get', {'job_id': job_id})
    assert job['status'] == 'succeeded'
    assert job['result'] == {'imported': True, 'unchanged': False, 'backup_path': None}
    assert 'client_id' not in json.dumps(job)
    assert os.path.isfile(job_home.credentials_file)
    assert_locks_released(job_home, job_id)


def test_import_installation_worker_survives_database_replacement(job_home, tmp_path):
    from backend.infrastructure.database import load_migrations, status, migrate

    source = tmp_path / 'old-installation'
    (source / 'data').mkdir(parents=True)
    source_db = str(source / 'data' / 'tracking.db')
    migrate(source_db, load_migrations()[:-1])

    manager = JobManager()
    job_id = manager.request('jobs.start', {
        'kind': 'setup.import_installation',
        'params': {'source': str(source)},
    })['job_id']
    child = manager._children[(job_home.db_path, job_id)]
    assert child.wait(timeout=10) == 0

    # The destination database was replaced by the imported one, but this job's
    # history and terminal result must be present in the new database.
    completed = JobManager().request('jobs.get', {'job_id': job_id})
    assert completed['status'] == 'succeeded'
    assert 'data/tracking.db' in completed['result']['copied']
    assert status(job_home.db_path)['current'] == len(load_migrations())
    assert_locks_released(job_home, job_id)
