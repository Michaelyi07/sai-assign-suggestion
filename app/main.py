# -*- coding: utf-8 -*-
"""FastAPI 接口（本单 2 个接口 + 复核回调）：POST/GET /api/sai/leads/{lead_id}/assign-suggestion。"""
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException
from sqlalchemy.orm import Session

from .db import get_db
from .models import Lead, LeadAssignSuggestion, Staff
from .service import AssignTaskError, approve_suggestion, iam_stub, run_assign_task

app = FastAPI(title="SAI assign-suggestion", version="1.0.0")


def _caller(db: Session, x_staff_no: int | None) -> Staff:
    if x_staff_no is None:
        raise HTTPException(status_code=401, detail="missing X-Staff-No header")
    info = iam_stub.resolve(x_staff_no)
    if info is None:
        raise HTTPException(status_code=401, detail="unknown caller")
    staff = db.query(Staff).filter(Staff.deleted_at.is_(None),
                                   Staff.staff_no == x_staff_no).first()
    if staff is None:
        raise HTTPException(status_code=401, detail="caller not in staff table")
    return staff


def _get_lead(db: Session, lead_id: uuid.UUID) -> Lead:
    lead = db.query(Lead).filter(Lead.deleted_at.is_(None), Lead.id == lead_id).first()
    if lead is None:
        raise HTTPException(status_code=404, detail="lead not found")
    return lead


@app.post("/api/sai/leads/{lead_id}/assign-suggestion")
def trigger_assign_suggestion(
        lead_id: uuid.UUID,
        reassign: bool = False,
        x_staff_no: int | None = Header(default=None),
        db: Session = Depends(get_db)):
    caller = _caller(db, x_staff_no)
    lead = _get_lead(db, lead_id)
    if lead.owner_staff_id is not None:
        # 线索已有负责人：不带 reassign → 409；带 reassign 但调用者非主管 → 403
        if not reassign:
            raise HTTPException(status_code=409, detail="ALREADY_ASSIGNED")
        if caller.role != "supervisor":
            raise HTTPException(status_code=403, detail="reassign requires supervisor")
    try:
        sug = run_assign_task(db, lead, caller.id)
    except AssignTaskError as e:
        raise HTTPException(status_code=502, detail=f"{e.code}: {e.detail}")
    return _suggestion_payload(db, sug)


@app.get("/api/sai/leads/{lead_id}/assign-suggestion")
def get_assign_suggestion(
        lead_id: uuid.UUID,
        x_staff_no: int | None = Header(default=None),
        db: Session = Depends(get_db)):
    _caller(db, x_staff_no)
    _get_lead(db, lead_id)
    sug = (db.query(LeadAssignSuggestion)
           .filter(LeadAssignSuggestion.deleted_at.is_(None),
                   LeadAssignSuggestion.lead_id == lead_id)
           .order_by(LeadAssignSuggestion.created_at.desc()).first())
    if sug is None:
        raise HTTPException(status_code=404, detail="no suggestion for this lead")
    return _suggestion_payload(db, sug)


@app.post("/api/sai/leads/{lead_id}/assign-suggestion/approval")
def approval_callback(
        lead_id: uuid.UUID,
        body: dict,
        x_staff_no: int | None = Header(default=None),
        db: Session = Depends(get_db)):
    """L2 复核回调（S5-GW 复核队列对接点）：主管选人/手动指定/驳回。"""
    caller = _caller(db, x_staff_no)
    if caller.role != "supervisor":
        raise HTTPException(status_code=403, detail="approval requires supervisor")
    lead = _get_lead(db, lead_id)
    if lead.owner_staff_id is not None and not body.get("reassign"):
        raise HTTPException(status_code=409, detail="ALREADY_ASSIGNED")
    sug = (db.query(LeadAssignSuggestion)
           .filter(LeadAssignSuggestion.deleted_at.is_(None),
                   LeadAssignSuggestion.lead_id == lead_id,
                   LeadAssignSuggestion.status == "pending_review")
           .order_by(LeadAssignSuggestion.created_at.desc()).first())
    if sug is None:
        raise HTTPException(status_code=404, detail="no pending suggestion for this lead")
    action = body.get("action", "approve")
    try:
        sel = uuid.UUID(body["selected_staff_id"]) if body.get("selected_staff_id") else None
        man = uuid.UUID(body["manual_staff_id"]) if body.get("manual_staff_id") else None
        sug = approve_suggestion(
            db, sug, action=action, selected_staff_id=sel,
            manual_staff_id=man, manual_reason=body.get("manual_reason"),
            operator_staff_id=caller.id)
    except (AssignTaskError, ValueError) as e:
        code = getattr(e, "code", "BAD_REQUEST")
        raise HTTPException(status_code=400, detail=f"{code}: {e}")
    return _suggestion_payload(db, sug)


def _suggestion_payload(db: Session, sug: LeadAssignSuggestion) -> dict:
    staff = {s.id: s for s in db.query(Staff).filter(Staff.deleted_at.is_(None)).all()}
    cands = []
    for c in sug.candidates or []:
        s = staff.get(uuid.UUID(c["staff_id"])) if c.get("staff_id") else None
        cands.append({
            "staff_ref": c["staff_ref"],
            "staff_no": s.staff_no if s else None,
            "staff_name": s.name if s else None,  # 内部工作台可见；模型请求体不携带（privacy.py）
            "factor_values": c["factor_values"],
            "reason": c["reason"],
            "caution": c.get("caution"),
        })
    return {
        "suggestion_id": str(sug.id),
        "lead_id": str(sug.lead_id),
        "status": sug.status,
        "attempts": sug.attempts,
        "violations": sug.violations,
        "candidates": cands,
        "selected_staff_id": str(sug.selected_staff_id) if sug.selected_staff_id else None,
        "decision_reason": sug.decision_reason,
    }
