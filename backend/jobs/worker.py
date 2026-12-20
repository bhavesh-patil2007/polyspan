"""Run one job: `python -m backend.jobs.worker <job id>`.

Started by the desktop backend; reads its settings fresh (env file of the Polyspan home), so a safety lock closed
while the app is open is respected. Writes nothing to stdout: legacy code that prints is redirected to stderr.
"""

from __future__ import annotations

import json
import os
import sys
import traceback


def _quiet_stdout() -> None:
    try:
        sys.stdout.flush()
        os.dup2(sys.stderr.fileno(), 1)
    except (OSError, ValueError, AttributeError):
        pass
    sys.stdout = sys.stderr


def run(job_id: int) -> int:
    from backend.application import runner, setup
    from backend.application.context import AppContext
    from backend.application.db import open_db
    from backend.application.errors import AppError, Busy
    from backend.jobs import store
    from services.run_lock import RunLock

    ctx = AppContext.load()
    lock = RunLock(store.job_lock_path(ctx.home, job_id))
    if not lock.acquire(0):
        return 3   # another worker already owns this job
    run_lock = RunLock(ctx.lock_path, timeout=5)
    conn = None
    try:
        conn = open_db(ctx.db_path, write=True)
        job = store.get(conn, job_id)
        if not store.set_running(conn, job_id, os.getpid()):
            return 4   # not queued (cancelled before it started, or already handled)
        params = json.loads(job['params'] or '{}')

        def progress(data: dict) -> None:
            store.set_progress(conn, job_id, data)

        def cancelled() -> bool:
            return bool(store.get(conn, job_id)['cancel_requested'])

        try:
            if not run_lock.acquire():
                raise Busy('Another Polyspan operation holds the run lock. Try again when it finishes.')
            ctx = AppContext.load()  # settings may have changed while waiting for the run lock
            if cancelled():
                store.finish(conn, job_id, 'cancelled')
                return 0
            kind = job['kind']
            if kind == 'setup.prepare_database':
                result = setup.prepare_database(ctx, lock_held=True, progress=progress)
            elif kind == 'setup.import_installation':
                preserved_jobs = [dict(row) for row in conn.execute('SELECT * FROM jobs ORDER BY id').fetchall()]
                result = setup.import_installation(
                    ctx, params['source'], progress=progress, lock_held=True, preserved_jobs=preserved_jobs
                )
                if 'data/tracking.db' in result['copied']:
                    # The import replaced the database file. Reopen the worker connection so the
                    # terminal result is written to the newly imported database, not the old file.
                    conn.close()
                    conn = open_db(ctx.db_path, write=True)
                    progress({'stage': 'database imported'})
            elif kind == 'setup.import_client':
                result = setup.import_client(ctx, params['source'], lock_held=True)
            elif kind == 'auth.sign_in':
                result = setup.sign_in(ctx)
            elif kind == 'sheets.inspect':
                result = setup.inspect_sheet(ctx, conn, params['url'], params.get('worksheet'),
                                             params.get('template_id'))
            elif kind == 'campaign.plan':
                result = runner.plan_campaign(ctx, conn, job['campaign_id'], progress)
            elif kind == 'campaign.refresh':
                result = runner.refresh_campaign(ctx, conn, job['campaign_id'], progress)
            elif kind == 'campaign.send':
                result = runner.send_campaign(ctx, conn, job['campaign_id'], params['plan_job_id'],
                                              params['confirm_count'], job_id, progress, cancelled,
                                              confirmed_plan_token=params.get('plan_token'))
            else:
                raise AppError(f'unknown job kind {kind!r}')
        except AppError as exc:
            store.finish(conn, job_id, 'failed', code=exc.code, message=exc.message, result=exc.data or None)
            return 1
        except BaseException:   # noqa: BLE001 - a job must always end with a recorded state
            traceback.print_exc()
            store.finish(conn, job_id, 'failed', code='INTERNAL',
                         message='The job could not be completed.')
            return 1
        store.finish(conn, job_id, 'cancelled' if isinstance(result, dict) and result.get('cancelled') else 'succeeded',
                     result=result)
        return 0
    finally:
        if conn is not None:
            conn.close()
        run_lock.release()
        lock.release()


def main(argv: list[str]) -> int:
    _quiet_stdout()
    if len(argv) != 2 or not argv[1].isdigit():
        print('usage: python -m backend.jobs.worker <job id>', file=sys.stderr)
        return 2
    return run(int(argv[1]))


if __name__ == '__main__':
    sys.exit(main(sys.argv))
