"""REST API used by the Next.js front end."""
import difflib
from collections import Counter
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, selectinload

from app import jobs
from app.agents.compliance import generate_review
from app.agents.graph import load_taxonomy, run_triage
from app.agents.verify import check as verify_draft
from app.llm import model_name
from app.audit import log_event
from app.config import get_settings
from app.db import get_db
from app.models import AuditEvent, Complaint, PolicyChunk, Triage, User
from app.security import current_user, require_roles
from app.serializers import audit_dict, complaint_detail, complaint_row
from app.similar import similar_cases

router = APIRouter(dependencies=[Depends(current_user)])  # every endpoint needs a login
settings = get_settings()


class CorrectIn(BaseModel):
    product: str
    issue: str


class VerifyIn(BaseModel):
    reply: str


class ReviewIn(BaseModel):
    # The reviewer is always the logged-in user; any "reviewer" sent by the client is ignored.
    final_reply: str | None = None
    reason: str | None = None


def _get(db: Session, complaint_id: int) -> Complaint:
    c = db.get(Complaint, complaint_id, options=[selectinload(Complaint.triage)])
    if not c:
        raise HTTPException(404, "Complaint not found")
    return c


@router.get("/health")
def health(db: Session = Depends(get_db)):
    return {
        "status": "ok",
        "mock_llm": settings.mock_llm,
        "provider": settings.provider,
        "models": {"fast": model_name(), "strong": model_name(True)},
        "complaints": db.scalar(select(func.count()).select_from(Complaint)),
        "policy_chunks": db.scalar(select(func.count()).select_from(PolicyChunk)),
    }


DONE_STATUSES = ("approved", "closed")


@router.get("/complaints")
def list_complaints(
    status: str | None = None,
    risk: str | None = None,
    product: str | None = None,
    view: str | None = Query(None, pattern="^(open|closed)$"),
    limit: int = Query(50, le=500),
    offset: int = 0,
    db: Session = Depends(get_db),
):
    """view=open: still needs work (new, awaiting review, escalated), most urgent first.
    view=closed: approved or closed, most recently finished first. No view: everything."""
    q = select(Complaint).options(selectinload(Complaint.triage)).outerjoin(Triage)
    if view == "open":
        q = q.where(Complaint.status.not_in(DONE_STATUSES))
    elif view == "closed":
        q = q.where(Complaint.status.in_(DONE_STATUSES))
    if status:
        q = q.where(Complaint.status == status)
    if risk:
        q = q.where(Triage.risk_level == risk)
    if product:
        q = q.where(Triage.pred_product == product)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    if view == "closed":
        q = q.order_by(Triage.reviewed_at.desc().nulls_last(), Complaint.id.desc())
    else:
        # Most urgent first: open work before finished cases, then high risk, then earliest deadline.
        done_last = case((Complaint.status.in_(DONE_STATUSES), 1), else_=0)
        risk_order = case({"high": 0, "medium": 1, "low": 2}, value=Triage.risk_level, else_=3)
        q = q.order_by(done_last, risk_order, Triage.deadline.asc().nulls_last(), Complaint.id)
    q = q.limit(limit).offset(offset)
    return {"total": total, "items": [complaint_row(c) for c in db.scalars(q).all()]}


@router.get("/complaints/{complaint_id}")
def get_complaint(complaint_id: int, db: Session = Depends(get_db)):
    c = _get(db, complaint_id)
    events = db.scalars(
        select(AuditEvent).where(AuditEvent.complaint_id == complaint_id).order_by(AuditEvent.id)
    ).all()
    return {**complaint_detail(c), "audit": [audit_dict(e) for e in events]}


@router.post("/triage/{complaint_id}")
def triage_one(complaint_id: int, db: Session = Depends(get_db), _: User = Depends(require_roles("analyst", "compliance"))):
    c = _get(db, complaint_id)
    run_triage(db, c)
    return get_complaint(complaint_id, db)


@router.post("/triage-batch")
def triage_batch(limit: int = Query(10, le=200), db: Session = Depends(get_db),
                 _: User = Depends(require_roles("analyst", "compliance"))):
    """Triage the next N untriaged complaints from the test split (the 'incoming' queue) and wait
    for the result. Used by scripts and tests; the web app uses /triage-batch/start instead."""
    done, errors, stop = jobs.run_parallel(jobs.incoming_ids(db, limit))
    return {"triaged": done, "errors": errors, "stopped_reason": stop.get("reason"), "skipped": stop.get("skipped", 0)}


@router.post("/triage-batch/start")
def triage_batch_start(limit: int = Query(10, ge=1, le=200),
                       user: User = Depends(require_roles("analyst", "compliance"))):
    """Start triaging the next N incoming complaints in the background and return at once.
    If a batch is already running, that batch is returned instead of starting a second one."""
    job, started = jobs.start(limit, user.username)
    return {**job, "started_now": started}


@router.get("/triage-batch/current")
def triage_batch_current():
    """The running batch with its progress, or the most recent finished one (null if none yet)."""
    return jobs.current()


@router.post("/cases/{complaint_id}/approve")
def approve(complaint_id: int, body: ReviewIn, db: Session = Depends(get_db),
            user: User = Depends(require_roles("analyst", "compliance"))):
    c = _get(db, complaint_id)
    if not c.triage:
        raise HTTPException(400, "Complaint has not been triaged")
    final = body.final_reply or c.triage.draft_reply or ""
    draft = c.triage.draft_reply or ""
    edited = bool(draft) and final != draft
    c.triage.final_reply = final
    c.triage.reviewer = user.username
    c.triage.reviewed_at = datetime.now()
    # 0 = sent as drafted, 1 = completely rewritten (automation-bias and quality signal)
    c.triage.edit_ratio = round(1 - difflib.SequenceMatcher(None, draft, final).ratio(), 3) if draft else None
    c.status = "approved"
    log_event(db, f"user:{user.username}", "approve", complaint_id, edited=edited, edit_ratio=c.triage.edit_ratio)
    db.commit()
    return get_complaint(complaint_id, db)


@router.post("/cases/{complaint_id}/escalate")
def escalate(complaint_id: int, body: ReviewIn, db: Session = Depends(get_db),
             user: User = Depends(require_roles("analyst", "compliance"))):
    c = _get(db, complaint_id)
    c.status = "escalated"
    if c.triage:
        c.triage.route = "compliance"
    log_event(db, f"user:{user.username}", "escalate", complaint_id, reason=body.reason)
    db.commit()
    return get_complaint(complaint_id, db)


@router.post("/cases/{complaint_id}/compliance-review")
def compliance_review(complaint_id: int, db: Session = Depends(get_db),
                      user: User = Depends(require_roles("compliance"))):
    """Compliance Review Agent for one case: review notes plus a careful draft reply.
    Replaces the case's draft (the officer still edits it and decides); nothing is sent."""
    c = _get(db, complaint_id)
    if not c.triage:
        raise HTTPException(400, "Complaint has not been triaged")
    if c.status in ("approved", "closed"):
        raise HTTPException(400, "This case is already closed")
    generate_review(db, c, user.username)
    return get_complaint(complaint_id, db)


@router.post("/cases/{complaint_id}/close")
def close(complaint_id: int, body: ReviewIn, db: Session = Depends(get_db),
          user: User = Depends(require_roles("compliance"))):
    """Compliance closes an escalated case after handling it, optionally with the reply sent."""
    c = _get(db, complaint_id)
    c.status = "closed"
    edit_ratio = None
    if c.triage:
        c.triage.reviewed_at = datetime.now()
        c.triage.reviewer = user.username
        if body.final_reply:
            c.triage.final_reply = body.final_reply
            draft = c.triage.draft_reply or ""
            if draft:  # how much the officer changed the AI draft (same signal as approve)
                edit_ratio = round(1 - difflib.SequenceMatcher(None, draft, body.final_reply).ratio(), 3)
                c.triage.edit_ratio = edit_ratio
    log_event(db, f"user:{user.username}", "close", complaint_id, reason=body.reason,
              replied=bool(body.final_reply), edit_ratio=edit_ratio)
    db.commit()
    return get_complaint(complaint_id, db)


@router.post("/cases/{complaint_id}/correct")
def correct_labels(complaint_id: int, body: CorrectIn, db: Session = Depends(get_db),
                   user: User = Depends(require_roles("analyst", "compliance"))):
    """Analyst fixes the AI's product/issue. Recorded for monitoring and few-shot learning."""
    c = _get(db, complaint_id)
    if not c.triage:
        raise HTTPException(400, "Complaint has not been triaged")
    taxonomy = load_taxonomy(db)
    if body.product not in taxonomy or body.issue not in taxonomy[body.product]:
        raise HTTPException(400, "Product and issue must come from the CFPB taxonomy")
    t = c.triage
    same = (body.product, body.issue) == (t.pred_product, t.pred_issue)
    t.corrected_product = None if same else body.product
    t.corrected_issue = None if same else body.issue
    t.corrected_by = None if same else user.username
    log_event(db, f"user:{user.username}", "correct_labels", complaint_id,
              ai={"product": t.pred_product, "issue": t.pred_issue},
              analyst={"product": body.product, "issue": body.issue}, cleared=same)
    db.commit()
    return get_complaint(complaint_id, db)


@router.post("/cases/{complaint_id}/verify")
def verify_reply(complaint_id: int, body: VerifyIn, db: Session = Depends(get_db),
                 user: User = Depends(require_roles("analyst", "compliance"))):
    """Re-run the hallucination check on an edited reply before approving it."""
    c = _get(db, complaint_id)
    if not c.triage:
        raise HTTPException(400, "Complaint has not been triaged")
    result = verify_draft(body.reply, c.triage.citations or [], c.triage.translation or c.narrative)
    log_event(db, f"user:{user.username}", "verify_reply", complaint_id, score=result["score"],
              unsupported=len(result["unsupported"]))
    db.commit()
    return result


@router.get("/cases/{complaint_id}/similar")
def similar(complaint_id: int, k: int = Query(3, ge=1, le=10), db: Session = Depends(get_db)):
    _get(db, complaint_id)
    return similar_cases(db, complaint_id, k)


@router.get("/meta/taxonomy")
def taxonomy(db: Session = Depends(get_db)):
    return load_taxonomy(db)


@router.get("/insights")
def insights(db: Session = Depends(get_db)):
    rows = db.execute(select(Triage.pred_product, Triage.pred_issue, Triage.risk_level, Triage.risk_flags)).all()
    by_status = dict(db.execute(select(Complaint.status, func.count()).group_by(Complaint.status)).all())
    flags = Counter(f for r in rows for f in (r.risk_flags or []))
    return {
        "triaged": len(rows),
        "by_status": by_status,
        "by_product": Counter(r.pred_product for r in rows).most_common(),
        "by_risk": Counter(r.risk_level for r in rows),
        "top_issues": Counter(f"{r.pred_product} | {r.pred_issue}" for r in rows).most_common(10),
        "flags": flags.most_common(),
    }


@router.get("/evaluation")
def evaluation(db: Session = Depends(get_db)):
    """Compare predicted product/issue with the CFPB's own labels on triaged complaints."""
    rows = db.execute(
        select(Complaint.product, Complaint.issue, Triage.pred_product, Triage.pred_issue).join(Triage)
    ).all()
    n = len(rows)
    if not n:
        return {"n": 0}
    prod_ok = sum(r[0] == r[2] for r in rows)
    issue_ok = sum(r[1] == r[3] for r in rows)
    confusion = Counter((r[0], r[2]) for r in rows)
    per_product: dict[str, dict] = {}
    for actual, _, pred, _ in rows:
        d = per_product.setdefault(actual or "Unknown", {"n": 0, "correct": 0})
        d["n"] += 1
        d["correct"] += int(actual == pred)
    return {
        "n": n,
        "model": model_name(),
        "product_accuracy": round(prod_ok / n, 3),
        "issue_accuracy": round(issue_ok / n, 3),
        "per_product": per_product,
        "confusion": [{"actual": a, "predicted": p, "count": k} for (a, p), k in confusion.most_common(30)],
    }


@router.get("/audit")
def audit(limit: int = Query(100, le=1000), db: Session = Depends(get_db)):
    # Read-only for every signed-in role (transparency); nothing here can be changed.
    events = db.scalars(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)).all()
    return [audit_dict(e) for e in events]


@router.get("/meta/products")
def products(db: Session = Depends(get_db)):
    return db.scalars(select(Triage.pred_product).distinct()).all()
