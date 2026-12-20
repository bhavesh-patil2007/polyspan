"""Background jobs for the desktop app.

A job is a row in the `jobs` table plus one worker process (`python -m backend.jobs.worker <id>`). The worker holds an
OS file lock for its job while it runs (released by the OS if it crashes), so any process can tell a live job from a
dead one. Every worker takes the shared Polyspan run lock before executing its operation.
"""

JOB_KINDS = ('auth.sign_in', 'sheets.inspect', 'campaign.plan', 'campaign.send', 'campaign.refresh',
              'setup.prepare_database', 'setup.import_installation', 'setup.import_client')
ACTIVE = ('queued', 'running')
TERMINAL = ('succeeded', 'failed', 'cancelled', 'interrupted')
