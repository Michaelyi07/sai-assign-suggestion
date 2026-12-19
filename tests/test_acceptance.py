# -*- coding: utf-8 -*-
"""四条验收标准 + 边界用例。真实运行于 PostgreSQL 16（SAI_DATABASE_URL）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from conftest import FACTOR_VALUES, REPS, SUPERVISOR, TOP3, staff_id  # noqa: E402

from app.main import app  # noqa: E402
from app.privacy import STAFF_REF_PATTERN  # noqa: E402
from app.postval import validate_schema  # noqa: E402
from app.service import crm_stub, gateway_stub, message_stub, review_queue_stub  # noqa: E402

SUG_PATH = "/api/sai/leads/{lead_id}/assign-suggestion"
APPROVAL_PATH = SUG_PATH + "/approval"
SUP = {"X-Staff-No": str(SUPERVISOR["staff_no"])}
REP = {"X-Staff-No": str(REPS[0]["staff_no"])}


# ---------- AC1 ----------
def test_ac1_swapped_order_fails_and_retries(seeded, client, db):
    gateway_stub.scenario = "swapped"
    gateway_stub.fail_times = 1  # 第 1 次调换顺序（判失败），重试后合法
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id),
                    headers=SUP, params={})
    assert r.status_code == 200, r.text
    body = r.json()
    # 后置校验判失败并触发重试：违规记录在案、尝试次数=2、最终通过进入待复核
    assert body["attempts"] == 2
    assert body["violations"][0]["attempt"] == 1
    assert "swapped" in body["violations"][0]["errors"][0]
    assert body["status"] == "pending_review"
    # 重试后的输出顺序与程序排名一致
    assert [c["staff_ref"] for c in body["candidates"]] == \
        [f"[STAFF_{n}]" for n in TOP3]


def test_ac1_set_mismatch_rejected(seeded, client):
    gateway_stub.scenario = "added"
    gateway_stub.fail_times = 3  # 三次都增删候选 → 重试耗尽 → 任务失败
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "failed"
    assert body["attempts"] == 3
    # 增删候选被拦：或由 Schema 候选数量检查拦截，或由集合一致性检查拦截
    all_errs = [e for v in body["violations"] for e in v["errors"]]
    assert any("set mismatch" in e or "candidates length" in e for e in all_errs)


# ---------- AC2 ----------
def test_ac2_crm_writeback_only_after_approval(seeded, client, db):
    # 审批前：触发任务成功，但 CRM 桩未收到任何分配请求
    gateway_stub.scenario = "valid"
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "pending_review"
    assert crm_stub.calls == []
    assert message_stub.notifications == []
    # 主管审批：选择第 2 名候选
    chosen = staff_id(seeded, 302)
    r2 = client.post(APPROVAL_PATH.format(lead_id=seeded["lead_free"].id),
                     headers=SUP,
                     json={"action": "approve", "selected_staff_id": str(chosen)})
    assert r2.status_code == 200, r2.text
    # 审批后：恰好一条 CRM 分配请求，负责人=主管选中的人；消息中心通知一次
    assert len(crm_stub.calls) == 1
    assert crm_stub.calls[0]["lead_id"] == str(seeded["lead_free"].id)
    assert crm_stub.calls[0]["owner_staff_id"] == str(chosen)
    assert len(message_stub.notifications) == 1
    assert message_stub.notifications[0]["staff_id"] == str(chosen)
    # 线索负责人写回（刷新测试会话缓存后读取服务端已提交数据）
    from app.models import Lead
    db.expire_all()
    lead = db.query(Lead).filter(Lead.id == seeded["lead_free"].id).first()
    assert str(lead.owner_staff_id) == str(chosen)
    assert r2.json()["status"] == "approved"


def test_ac2_reject_makes_no_crm_call(seeded, client):
    client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    r = client.post(APPROVAL_PATH.format(lead_id=seeded["lead_free"].id),
                    headers=SUP, json={"action": "reject", "manual_reason": "候选负荷均偏高，重新排期"})
    assert r.status_code == 200
    assert r.json()["status"] == "rejected"
    assert crm_stub.calls == []


# ---------- AC3 ----------
def test_ac3_already_assigned_409(seeded, client):
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_owned"].id), headers=SUP)
    assert r.status_code == 409
    assert r.json()["detail"] == "ALREADY_ASSIGNED"


def test_ac3_reassign_permission_matrix(seeded, client):
    # 订单原文：已有负责人时，只有 reassign=true 且调用者为主管才放行；
    # 带 reassign 但调用者非主管 → 同样返回 409 ALREADY_ASSIGNED（返工轮修订）
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_owned"].id),
                    headers=REP, params={"reassign": "true"})
    assert r.status_code == 409
    assert r.json()["detail"] == "ALREADY_ASSIGNED"
    # reassign=true 且调用者是主管 → 放行触发任务
    r2 = client.post(SUG_PATH.format(lead_id=seeded["lead_owned"].id),
                     headers=SUP, params={"reassign": "true"})
    assert r2.status_code == 200
    assert r2.json()["status"] == "pending_review"


# ---------- L2 复核队列登记（返工轮新增） ----------
def test_l2_review_queue_enqueued_on_pass(seeded, client):
    """建议通过后置校验 → 恰好一条登记：复核级别 L2、指向招商主管、候选占位符一致。"""
    gateway_stub.scenario = "valid"
    gateway_stub.fail_times = 0
    before = len(review_queue_stub.entries)
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "pending_review"
    new_entries = review_queue_stub.entries[before:]
    assert len(new_entries) == 1
    entry = new_entries[0]
    assert entry["review_level"] == "L2"
    assert entry["reviewer_role"] == "supervisor"
    assert entry["lead_id"] == str(seeded["lead_free"].id)
    assert entry["suggestion_id"] == body["suggestion_id"]
    assert entry["candidates"] == [c["staff_ref"] for c in body["candidates"]]


def test_l2_review_queue_not_enqueued_on_exhaustion(seeded, client):
    """校验失败/重试耗尽（status=failed）→ 复核队列为空。"""
    gateway_stub.scenario = "added"
    gateway_stub.fail_times = 3  # 三次全部违规 → 重试耗尽
    before = len(review_queue_stub.entries)
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    assert r.status_code == 200
    assert r.json()["status"] == "failed"
    assert len(review_queue_stub.entries) == before


def test_l2_review_queue_not_enqueued_on_retry_then_fail_path(seeded, client):
    """第 1 次违规、重试通过 → 只登记最终通过的那一次建议（违规尝试本身不入队）。"""
    gateway_stub.scenario = "swapped"
    gateway_stub.fail_times = 1
    before = len(review_queue_stub.entries)
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    assert r.status_code == 200
    body = r.json()
    assert body["attempts"] == 2
    assert body["status"] == "pending_review"
    assert len(review_queue_stub.entries) == before + 1
    assert review_queue_stub.entries[-1]["candidates"] == \
        [c["staff_ref"] for c in body["candidates"]]


# ---------- AC4 ----------
def test_ac4_request_body_privacy(seeded, client):
    gateway_stub.scenario = "swapped"  # 触发多次调用，多份快照一并断言
    gateway_stub.fail_times = 1
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    assert r.status_code == 200
    real_names = [SUPERVISOR["name"]] + [x["name"] for x in REPS]
    assert gateway_stub.calls, "gateway was not called"
    for body in gateway_stub.calls:
        text = repr(body)
        for name in real_names:
            assert name not in text, f"real name leaked into model request: {name}"
        # 结构化输入部分：员工 token 必须全部匹配 [STAFF_<数字>] 形式
        for token in _staff_tokens(repr(body["input"])):
            assert STAFF_REF_PATTERN.match(token), f"malformed staff token: {token}"
        blob = str(body)
        assert "name" not in blob.lower()  # 出站体不含 name 类字段
        assert "{{" not in body["prompt"]  # 提示词模板占位符已全部渲染
        # 结构化输入的候选占位与程序排名一一对应
        assert [c["staff_ref"] for c in body["input"]["candidates"]] == \
            [f"[STAFF_{n}]" for n in TOP3]


def test_prompt_renders_input_fields(seeded, client):
    """渲染路径：提示词包含线索行业/需求摘要/初判分档与每位候选因子原始值。"""
    client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    body = gateway_stub.calls[-1]
    prompt = body["prompt"]
    assert "智能制造" in prompt            # 线索行业
    assert "自动化设备供应链资源" in prompt  # 需求摘要
    assert "A档" in prompt                 # 初判分档
    for no in TOP3:
        assert f"[STAFF_{no}]" in prompt   # 候选占位
        for v in FACTOR_VALUES[no].values():
            assert str(v) in prompt        # 因子原始值（脱敏后随占位出现）


def test_free_text_scrubbed_and_retry_context_in_input(seeded, client, db):
    """防御性脱敏：需求摘要中出现员工姓名时，出站体一律替换为 [STAFF_n]；
    重试的违规上下文同时进渲染提示词与结构化输入。"""
    from app.models import Lead
    lead = Lead(org_id=seeded["lead_free"].org_id, site_id=seeded["lead_free"].site_id,
                industry="智能制造", initial_tier="A档", owner_staff_id=None,
                requirement_summary="需求紧急，林晓峰此前跟进过该客户的同类产线，请优先评估")
    db.add(lead)
    db.commit()
    db.refresh(lead)
    gateway_stub.scenario = "swapped"
    gateway_stub.fail_times = 1
    r = client.post(SUG_PATH.format(lead_id=lead.id), headers=SUP)
    assert r.status_code == 200
    first, second = gateway_stub.calls[0], gateway_stub.calls[1]
    # 自由文本中的员工姓名已被替换为占位符
    assert "林晓峰" not in repr(first)
    assert "[STAFF_301]" in first["input"]["lead"]["requirement_summary"]
    assert "林晓峰" not in first["prompt"]
    # 重试的违规上下文：渲染提示词与结构化输入都携带
    assert "candidate order swapped" in second["prompt"]
    assert "candidate order swapped" in second["input"]["violation_context"]


def _staff_tokens(text: str) -> list[str]:
    import re
    return re.findall(r"\[STAFF_[^\]]*\]", text)


# ---------- 边界：Schema 长度/结构 ----------
def test_boundary_reason_41_chars_fails(seeded, client):
    gateway_stub.scenario = "long_reason"
    gateway_stub.fail_times = 3
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    body = r.json()
    assert body["status"] == "failed"
    assert any("reason" in e for v in body["violations"] for e in v["errors"])


def test_boundary_caution_31_chars_fails(seeded, client):
    gateway_stub.scenario = "long_caution"
    gateway_stub.fail_times = 1  # 首次越界判失败，重试后合法（caution 可选则省略）
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    body = r.json()
    assert body["status"] == "pending_review"
    assert any("caution" in e for v in body["violations"] for e in v["errors"])


def test_boundary_extra_key_rejected(seeded, client):
    gateway_stub.scenario = "extra_key"
    gateway_stub.fail_times = 1
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    body = r.json()
    assert body["status"] == "pending_review"
    assert any("additionalProperties" in e for v in body["violations"] for e in v["errors"])


def test_boundary_schema_file_reason_41_direct(seeded):
    """Schema 层直接断言：41 字 reason、31 字 caution 都是违规。"""
    out = {"candidates": [{"staff_ref": "[STAFF_301]", "reason": "这" * 41}]}
    errs = validate_schema(out)
    assert any("reason" in e for e in errs)
    out2 = {"candidates": [{"staff_ref": "[STAFF_301]", "reason": "ok",
                            "caution": "负" * 31}]}
    errs2 = validate_schema(out2)
    assert any("caution" in e for e in errs2)


def test_scrub_names_longest_first():
    """长名优先：短名是长名的子串时不会被误替换。"""
    from app.privacy import scrub_names
    out = scrub_names("林晓峰明和林晓", {"林晓": "[STAFF_9]", "林晓峰明": "[STAFF_8]"})
    assert out == "[STAFF_8]和[STAFF_9]"


# ---------- 其他守卫 ----------
def test_get_returns_candidates_factors_reasons(seeded, client):
    client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    r = client.get(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    assert r.status_code == 200
    cands = r.json()["candidates"]
    assert len(cands) == 3
    for c, no in zip(cands, TOP3):
        assert c["staff_ref"] == f"[STAFF_{no}]"
        assert c["factor_values"] == FACTOR_VALUES[no]  # 因子原始值来自排序桩，逐名不同
        assert 1 <= len(c["reason"]) <= 40


def test_approval_selected_must_be_in_candidates(seeded, client):
    client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    outsider = staff_id(seeded, 201)  # 主管本人不在候选中
    r = client.post(APPROVAL_PATH.format(lead_id=seeded["lead_free"].id),
                    headers=SUP,
                    json={"action": "approve", "selected_staff_id": str(outsider)})
    assert r.status_code == 400
    assert "NOT_IN_CANDIDATES" in r.json()["detail"]
    assert crm_stub.calls == []  # 非法选择不触发 CRM 写回


def test_ai_output_name_leak_rejected_and_retried(seeded, client):
    """AI 输出的理由含员工真名 → 判违规触发重试；重试后合法。"""
    gateway_stub.scenario = "name_leak"
    gateway_stub.fail_times = 1
    r = client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    assert r.status_code == 200
    body = r.json()
    assert body["attempts"] == 2
    assert any("staff names leaked in AI output" in e
               for v in body["violations"] for e in v["errors"])
    assert body["status"] == "pending_review"
    assert all("林晓峰" not in c["reason"] and "林晓峰" not in (c["caution"] or "")
               for c in body["candidates"])


def test_approval_by_rep_forbidden(seeded, client):
    client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    r = client.post(APPROVAL_PATH.format(lead_id=seeded["lead_free"].id),
                    headers=REP,
                    json={"action": "approve", "selected_staff_id": str(staff_id(seeded, 302))})
    assert r.status_code == 403


def test_manual_designation_requires_reason(seeded, client):
    client.post(SUG_PATH.format(lead_id=seeded["lead_free"].id), headers=SUP)
    r = client.post(APPROVAL_PATH.format(lead_id=seeded["lead_free"].id),
                    headers=SUP,
                    json={"action": "approve", "manual_staff_id": str(staff_id(seeded, 303))})
    assert r.status_code == 400
    assert "MANUAL_REASON_REQUIRED" in r.json()["detail"]
    r2 = client.post(APPROVAL_PATH.format(lead_id=seeded["lead_free"].id),
                     headers=SUP,
                     json={"action": "approve", "manual_staff_id": str(staff_id(seeded, 303)),
                           "manual_reason": "主管指定：行业资源更匹配"})
    assert r2.status_code == 200
    assert r2.json()["selected_staff_id"] == str(staff_id(seeded, 303))
    assert len(crm_stub.calls) == 1
