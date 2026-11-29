import logging
import signal
import threading
import time

from psycopg.types.json import Jsonb

from core.db import transaction
from core.errors import DomainError
from core.readiness import heartbeat
from domain import surveys, tasks

log = logging.getLogger(__name__)
stop = threading.Event()
RECLAIM_EVERY = 5.0
STALE_SECONDS = 20
MAX_ATTEMPTS = 3


def publish_heartbeat():
    while not stop.is_set():
        try:
            heartbeat()
        except Exception:
            log.exception("Cannot update heartbeat")
        stop.wait(3)


def reclaim_stale():
    """心跳过期的 running 任务放回队列：合并进度已在树里，重跑即从断点续算。"""
    with transaction() as conn:
        rows = conn.execute(
            f"""UPDATE jobs SET status='queued', started_at=NULL, heartbeat_at=NULL
                WHERE status='running'
                AND coalesce(heartbeat_at, started_at, now()) < now() - interval '{STALE_SECONDS} seconds'
                RETURNING id""",
        ).fetchall()
    if rows:
        log.warning("Requeued %d interrupted job(s)", len(rows))
    return len(rows)


def claim():
    with transaction() as conn:
        return conn.execute(
            """UPDATE jobs SET status='running', attempts=attempts+1,
                   started_at=now(), heartbeat_at=now()
               WHERE id IN (
                   SELECT id FROM jobs WHERE status='queued' ORDER BY id
                   FOR UPDATE SKIP LOCKED LIMIT 1)
               RETURNING id, kind, payload, attempts""",
        ).fetchone()


def succeed(job_id, result):
    with transaction() as conn:
        conn.execute(
            """UPDATE jobs SET status='succeeded', result=%s, error=NULL,
                   completed_at=now(), heartbeat_at=now() WHERE id=%s""",
            (Jsonb(result), job_id),
        )


def fail(job_id, detail):
    with transaction() as conn:
        conn.execute(
            """UPDATE jobs SET status='failed', error=%s, completed_at=now(), heartbeat_at=now()
               WHERE id=%s""",
            (detail, job_id),
        )


def retry(job_id):
    with transaction() as conn:
        conn.execute(
            """UPDATE jobs SET status='queued', started_at=NULL, heartbeat_at=NULL
               WHERE id=%s""",
            (job_id,),
        )


def perform_one() -> bool:
    job = claim()
    if job is None:
        return False
    survey_id = int(job["payload"].get("survey_id", 0))
    try:
        succeed(job["id"], tasks.run(job["kind"], job["payload"], job_id=job["id"]))
    except DomainError as exc:
        if survey_id:
            surveys.mark_failed(survey_id)
        fail(job["id"], exc.detail)
    except Exception:
        log.exception("Job %s failed", job["id"])
        if int(job["attempts"]) < MAX_ATTEMPTS:
            retry(job["id"])
        else:
            if survey_id:
                surveys.mark_failed(survey_id)
            fail(job["id"], "Internal calculation error")
    return True


def main():
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    logging.basicConfig(level=logging.INFO)
    with transaction() as conn:
        conn.execute("SELECT 1 FROM jobs LIMIT 1")
    threading.Thread(target=publish_heartbeat, daemon=True).start()
    next_reclaim = 0.0
    while not stop.is_set():
        try:
            if time.monotonic() >= next_reclaim:
                try:
                    reclaim_stale()
                except Exception:
                    log.exception("Could not reclaim stale jobs")
                next_reclaim = time.monotonic() + RECLAIM_EVERY
            if not perform_one():
                stop.wait(0.25)
        except Exception:
            log.exception("Worker could not transact")
            time.sleep(1)


if __name__ == "__main__":
    main()
