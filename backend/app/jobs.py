"""Background batch triage.

"Triage next 10 incoming" starts a job here and returns at once. The job keeps running on the
server even if the analyst leaves the page; the queue page asks GET /triage-batch/current for
progress whenever it opens, so it can show "4 of 10 done" until the batch finishes.

Complaints are triaged a few at a time (WORKERS threads, each with its own database session)
instead of one by one. Gemini calls are I/O-bound, so this cuts a 10-complaint batch from
roughly 2-3 minutes to under one while staying inside the free-tier rate limits.

Job state lives in this process's memory: it assumes one API process (the Docker image runs a
single uvicorn worker). A restart ends a running batch; the page then simply shows the button
again, and the complaints it had not reached are still untriaged.
"""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import select

from app.agents.graph import run_triage
from app.db import SessionLocal
from app.llm import is_rate_limit
from app.models import Complaint, Triage

WORKERS = 3
_KEEP = 20  # finished jobs remembered (most recent first)

_lock = threading.Lock()
_jobs: dict[str, dict] = {}
_order: list[str] = []


def incoming_ids(db, limit: int) -> list[int]:
    """The next N untriaged complaints from the test split, newest first (the 'incoming' queue)."""
    return list(db.scalars(
        select(Complaint.id).outerjoin(Triage).where(Triage.id.is_(None), Complaint.split == "test")
        .order_by(Complaint.date_received.desc()).limit(limit)
    ).all())


def _triage_one(cid: int) -> None:
    with SessionLocal() as db:
        complaint = db.get(Complaint, cid)
        if complaint is None:
            raise ValueError(f"Complaint {cid} not found")
        if complaint.triage is not None:  # triaged meanwhile (e.g. a re-run from the case page)
            return
        run_triage(db, complaint)


def run_parallel(ids: list[int], on_start: Callable[[int], None] | None = None,
                 on_progress: Callable[[int, str | None], None] | None = None,
                 workers: int = WORKERS) -> tuple[list[int], list[dict], dict]:
    """Triage `ids` with a small thread pool. Returns (done ids, errors, stop).

    One ordinary failure never stops the rest. A quota failure does: once Gemini refuses a call
    even after waiting and retrying (see app.llm.with_rate_limit_retry), every later complaint
    would fail the same way, so the batch stops and leaves them untriaged in the queue.
    `stop` is {} or {"reason": ..., "daily": bool, "skipped": n}."""
    done, errors = [], []
    halt = threading.Event()
    stop: dict = {}

    def work(cid: int):
        if halt.is_set():
            with _lock:
                stop["skipped"] = stop.get("skipped", 0) + 1
            return
        if on_start:
            on_start(cid)
        try:
            _triage_one(cid)
            err = None
        except Exception as exc:  # keep going; record the failure
            err = str(exc)[:300]
            if is_rate_limit(exc):
                halt.set()
                with _lock:
                    if "reason" not in stop:
                        stop["reason"] = str(exc)[:300]
                        stop["daily"] = bool(getattr(exc, "daily", False))
        with _lock:
            (errors.append({"id": cid, "error": err}) if err else done.append(cid))
        if on_progress:
            on_progress(cid, err)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        list(pool.map(work, ids))
    order = {cid: i for i, cid in enumerate(ids)}
    done.sort(key=order.get)
    if stop:
        stop.setdefault("skipped", 0)
    return done, errors, stop


def _public(job: dict) -> dict:
    return {k: (list(v) if isinstance(v, list) else v) for k, v in job.items()}


def current() -> dict | None:
    """The running job if there is one, otherwise the most recent finished one (or None)."""
    with _lock:
        for jid in _order:
            if _jobs[jid]["status"] == "running":
                return _public(_jobs[jid])
        return _public(_jobs[_order[0]]) if _order else None


def get(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
        return _public(job) if job else None


def start(limit: int, started_by: str) -> tuple[dict, bool]:
    """Start a batch, or return the one already running. Returns (job, started_now)."""
    with _lock:
        for jid in _order:
            if _jobs[jid]["status"] == "running":
                return _public(_jobs[jid]), False
        with SessionLocal() as db:
            ids = incoming_ids(db, limit)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        job = {"id": uuid.uuid4().hex[:12], "status": "running" if ids else "done", "total": len(ids),
               "done": 0, "failed": 0, "ids": ids, "triaged": [], "errors": [], "in_progress": [],
               "started_by": started_by, "started_at": now, "finished_at": None if ids else now,
               "stopped_reason": None, "stopped_daily": False, "skipped": 0}
        _jobs[job["id"]] = job
        _order.insert(0, job["id"])
        for old in _order[_KEEP:]:
            _jobs.pop(old, None)
        del _order[_KEEP:]
        snapshot = _public(job)
    if ids:
        threading.Thread(target=_run, args=(job["id"],), name=f"triage-batch-{job['id']}", daemon=True).start()
    return snapshot, True


def _run(job_id: str) -> None:
    job = _jobs[job_id]

    def progress(cid: int, err: str | None):
        with _lock:
            if err:
                job["failed"] += 1
                job["errors"].append({"id": cid, "error": err})
            else:
                job["done"] += 1
                job["triaged"].append(cid)
            if cid in job["in_progress"]:
                job["in_progress"].remove(cid)

    def started(cid: int):
        with _lock:
            job["in_progress"].append(cid)

    try:
        _, _, stop = run_parallel(job["ids"], on_start=started, on_progress=progress, workers=WORKERS)
        status = "stopped" if stop else "done"
        if stop:
            with _lock:
                job["stopped_reason"] = stop["reason"]
                job["stopped_daily"] = stop["daily"]
                job["skipped"] = stop["skipped"]
    except Exception as exc:  # pragma: no cover - unexpected crash of the runner itself
        with _lock:
            job["errors"].append({"id": None, "error": str(exc)[:300]})
        status = "failed"
    with _lock:
        job["status"] = status
        job["in_progress"] = []
        job["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
