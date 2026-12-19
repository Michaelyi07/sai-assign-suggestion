# -*- coding: utf-8 -*-
"""lead_assign 任务编排：排序桩 → 脱敏 → 模型网关（带重试）→ 后置校验 → 落库待 L2 复核。"""
import uuid

from sqlalchemy.orm import Session

from .models import Lead, LeadAssignSuggestion, Staff
from .postval import post_validate
from .privacy import build_prompt_payload, scrub_names, staff_ref
from .prompting import render_prompt
from .settings import MAX_ATTEMPTS
from stubs import (CrmAssignmentStub, IamStub, MessageCenterStub, ModelGatewayStub,
                   RankingStub, ReviewQueueStub)

# 进程级桩实例（生产替换点，见 README 对接点）
ranking_stub = RankingStub(top3=[])
gateway_stub = ModelGatewayStub(scenario="valid")
crm_stub = CrmAssignmentStub()
message_stub = MessageCenterStub()
iam_stub = IamStub(staff_by_no={})
review_queue_stub = ReviewQueueStub()


class AssignTaskError(Exception):
    def __init__(self, code: str, detail: str):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


def run_assign_task(db: Session, lead: Lead, caller_staff_id: uuid.UUID) -> LeadAssignSuggestion:
    org = {"org_id": lead.org_id, "site_id": lead.site_id}
    top3 = ranking_stub.top3_candidates(lead.id)
    top3_nos = [c["staff_no"] for c in top3]
    # 按排序桩给出的 staff_no 找员工（顺序即排名）
    by_no = {s.staff_no: s for s in db.query(Staff).filter(
        Staff.deleted_at.is_(None), Staff.staff_no.in_(top3_nos)).all()}
    missing = [n for n in top3_nos if n not in by_no]
    if missing:
        raise AssignTaskError("STAFF_NOT_FOUND", f"ranking returned unknown staff_no: {missing}")
    ordered = [by_no[n] for n in top3_nos]

    # 全站员工姓名 → 占位符映射（防御性脱敏：自由文本中的员工姓名一律替换为 [STAFF_n]）
    all_staff = db.query(Staff).filter(Staff.deleted_at.is_(None)).all()
    name_to_ref = {s.name: staff_ref(s.staff_no) for s in all_staff}

    # 脱敏出站 payload（员工只以 [STAFF_n]，因子原始值来自排序桩）
    candidate_meta = [{"staff_id": s.id, "staff_no": s.staff_no,
                       "factor_values": top3[i]["factor_values"]}
                      for i, s in enumerate(ordered)]
    payload = build_prompt_payload(lead, candidate_meta, name_to_ref)
    top3_refs = [staff_ref(s.staff_no) for s in ordered]

    sug = LeadAssignSuggestion(
        **org, lead_id=lead.id,
        ranking_snapshot={"top3_staff_no": top3_nos, "top3_refs": top3_refs},
        model_request_snapshot={},
        candidates=[], violations=[], attempts=0,
        created_by=caller_staff_id,
    )
    db.add(sug)
    db.flush()

    violations: list[str] = []
    violation_text = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        # 出站模型请求体：渲染后的提示词 + 结构化输入（两者都携带违规上下文；员工全程仅 [STAFF_n] 占位）
        retry_input = payload if not violation_text else {**payload, "violation_context": violation_text}
        request_body = {"prompt": render_prompt(payload, violation_text), "input": retry_input}
        # fail-closed 出站守卫：请求体内若仍含任何员工真名，拒绝发送（不允许带姓名出站）
        leaked = [n for n in name_to_ref if n and n in repr(request_body)]
        if leaked:
            raise AssignTaskError("PII_LEAK_DETECTED",
                                  f"staff names leaked into model request: {leaked}")
        output = gateway_stub.call_model(request_body)
        sug.model_request_snapshot = {"attempt": attempt, "request_body": request_body}
        errs = post_validate(output, top3_refs)
        # AI 输出的理由/提醒也不得包含员工真名（违规 → 记录并重试）
        if not errs:
            joined = " ".join((c.get("reason") or "") + (c.get("caution") or "")
                              for c in output.get("candidates", []))
            leaked_out = [n for n in name_to_ref if n and n in joined]
            if leaked_out:
                errs = [f"staff names leaked in AI output: {leaked_out}"]
        sug.attempts = attempt
        if not errs:
            sug.candidates = [
                {"staff_id": str(ordered[i].id), "staff_ref": top3_refs[i],
                 "factor_values": candidate_meta[i]["factor_values"],
                 "reason": c.get("reason", ""),
                 "caution": c.get("caution")}
                for i, c in enumerate(output["candidates"])
            ]
            sug.status = "pending_review"
            sug.violations = violations
            # 通过后置校验 → 登记进招商主管复核队列（L2）；失败/重试耗尽路径不登记
            review_queue_stub.enqueue(
                suggestion_id=sug.id, lead_id=sug.lead_id,
                candidates=[c["staff_ref"] for c in sug.candidates])
            break
        violations.append({"attempt": attempt, "errors": errs})
        sug.violations = violations
        # 违规上下文追加进提示（模型调用约定：重试带违规说明）；
        # 上下文本身也过姓名清洗，避免把泄漏的真名回显进下一次请求
        violation_text = scrub_names(
            "上次输出未通过后置校验，必须修正：" + "；".join(errs)
            + "。不得改变候选顺序，不得增删候选。", name_to_ref)
        if attempt == MAX_ATTEMPTS:  # 重试耗尽 → 任务失败
            sug.status = "failed"
    db.commit()
    db.refresh(sug)
    return sug


def approve_suggestion(db: Session, sug: LeadAssignSuggestion, *, action: str,
                       selected_staff_id: uuid.UUID | None,
                       manual_staff_id: uuid.UUID | None,
                       manual_reason: str | None,
                       operator_staff_id: uuid.UUID) -> LeadAssignSuggestion:
    if sug.status != "pending_review":
        raise AssignTaskError("INVALID_STATE", f"suggestion status={sug.status}, not pending_review")
    if action == "reject":
        sug.status = "rejected"
        sug.decided_by = operator_staff_id
        sug.decision_reason = manual_reason
        db.commit()
        db.refresh(sug)
        return sug
    # approve：主管从候选中选一人，或手动指定他人并填写原因
    chosen = selected_staff_id or manual_staff_id
    if chosen is None:
        raise AssignTaskError("NO_SELECTION", "approval requires selected_staff_id or manual_staff_id")
    if manual_staff_id is not None and not manual_reason:
        raise AssignTaskError("MANUAL_REASON_REQUIRED", "manual designation requires a reason")
    if manual_staff_id is not None and selected_staff_id is not None:
        raise AssignTaskError("AMBIGUOUS_SELECTION", "provide either selected_staff_id or manual_staff_id")
    candidate_ids = {c["staff_id"] for c in (sug.candidates or [])}
    if selected_staff_id is not None:
        # 主管只能从候选中选一人（防止冒充候选绕过手动指定须填原因）
        if str(selected_staff_id) not in candidate_ids:
            raise AssignTaskError("NOT_IN_CANDIDATES", "selected_staff_id is not among the candidates")
    if manual_staff_id is not None:
        target = db.query(Staff).filter(Staff.deleted_at.is_(None), Staff.id == manual_staff_id).first()
        if target is None:
            raise AssignTaskError("STAFF_NOT_FOUND", "manual_staff_id does not exist")
    # 写回 CRM（桩）——审批前不发生（AC2）
    crm_stub.assign_owner(lead_id=sug.lead_id, owner_staff_id=chosen, operator_staff_id=operator_staff_id)
    message_stub.notify_assignee(staff_id=chosen, lead_id=sug.lead_id)
    lead = db.query(Lead).filter(Lead.deleted_at.is_(None), Lead.id == sug.lead_id).first()
    if lead is not None:
        lead.owner_staff_id = chosen
    sug.status = "approved"
    sug.selected_staff_id = chosen
    sug.decided_by = operator_staff_id
    sug.decision_reason = manual_reason
    db.commit()
    db.refresh(sug)
    return sug
