"""Celery tasks: sourcing an ICP, researching a lead, and draining the approved-send queue with rate limits."""
from __future__ import annotations

import logging
import os
from pathlib import Path

from celery import Celery
from celery.signals import worker_ready

from .config import Settings
from .db import DB
from .mailer import make_mailer
from .pipeline import process_lead, recover_stuck, source_leads
from .privacy import purge_old_leads
from .runtime import runtime
from .sending import drain

log = logging.getLogger(__name__)
HEARTBEAT = Path("/tmp/scoutline-worker-heartbeat")  # the container health check looks at its age
settings = Settings()
celery_app = Celery("scoutline", broker=settings.redis_url, backend=None)
_beat = {"drain-send-queue": {"task": "scoutline.drain_sends", "schedule": 60.0},
         "recover-stuck": {"task": "scoutline.recover_stuck", "schedule": 300.0},
         "heartbeat": {"task": "scoutline.heartbeat", "schedule": 60.0}}
if settings.demo_mode and not settings.keep_data:  # the public sandbox is wiped on a schedule, like the other demos
    _beat["reset-demo"] = {"task": "scoutline.reset_demo", "schedule": 6 * 3600.0}
if settings.retention_days > 0:  # hourly, because a restart starts the interval again
    _beat["purge-old-leads"] = {"task": "scoutline.purge_old_leads", "schedule": 3600.0}
celery_app.conf.update(
    task_always_eager=os.environ.get("SCOUTLINE_EAGER", "0") == "1",
    task_acks_late=True, worker_prefetch_multiplier=1, task_time_limit=240, broker_connection_retry_on_startup=True,
    beat_schedule=_beat, timezone="UTC",
)

_initialised = False


def _db() -> DB:
    global _initialised
    d = DB(Settings().database_url)
    if not _initialised:
        d.init()
        _initialised = True
    return d


@celery_app.task(name="scoutline.run_icp")
def run_icp(icp_id: int) -> int:
    s = Settings()
    _llm, _web, source = runtime(s)
    ids = source_leads(_db(), s, icp_id, source)
    for lead_id in ids:
        process_lead_task.delay(lead_id)
    return len(ids)


@celery_app.task(name="scoutline.process_lead", autoretry_for=(), max_retries=0)
def process_lead_task(lead_id: int) -> str:
    s = Settings()
    llm, web, _source = runtime(s)
    return process_lead(_db(), s, lead_id, llm, web)


@celery_app.task(name="scoutline.drain_sends")
def drain_sends() -> dict:
    s = Settings()
    return drain(_db(), s, make_mailer(s))


@celery_app.task(name="scoutline.send_now")
def send_now(draft_id: int) -> str:
    from .sending import send_draft
    s = Settings()
    return send_draft(_db(), s, draft_id, make_mailer(s))[0]


@celery_app.task(name="scoutline.recover_stuck")
def recover_stuck_task() -> dict:
    out = recover_stuck(_db())
    for lead_id in out["leads"]:
        process_lead_task.delay(lead_id)
    for icp_id in out["icps"]:
        run_icp.delay(icp_id)
    if any(out.values()):
        log.warning("recovered stuck work: %s", out)
    return out


@celery_app.task(name="scoutline.heartbeat")
def heartbeat() -> None:
    """Runs through the broker and a worker process, so a fresh file proves that beat, Redis and the worker all work."""
    HEARTBEAT.touch()


@worker_ready.connect
def _first_heartbeat(**_kw) -> None:
    HEARTBEAT.touch()


@celery_app.task(name="scoutline.purge_old_leads")
def purge_old_leads_task() -> int:
    return purge_old_leads(_db(), Settings())


@celery_app.task(name="scoutline.reset_demo")
def reset_demo() -> str:
    s = Settings()
    if not s.demo_mode:
        return "skipped: not demo mode"
    if s.keep_data:
        return "skipped: SCOUTLINE_KEEP_DATA is set"
    _db().run("TRUNCATE events, drafts, briefs, leads, icps, suppressions RESTART IDENTITY CASCADE")
    return "reset"
