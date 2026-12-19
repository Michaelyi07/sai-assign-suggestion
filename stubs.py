# -*- coding: utf-8 -*-
"""接口桩（本单交付口径，全部可被真实服务替换，对接点见 README）。

- 排序桩（他单：五因子排序算法，此处固定返回配置顺序）
- 模型网关桩（S5-GW）：按场景返回受控输出，供重试/边界测试
- CRM 分配接口桩：记录调用日志（断言审批前为空、审批后恰好一条）
- 消息中心桩：记录通知日志
- IAM 桩（S2-IAM）：按 staff_no 解析身份与角色
- 复核队列桩（S5-GW）：建议通过后置校验时登记进招商主管复核队列（复核级别 L2）
"""
from dataclasses import dataclass, field


# ---------- 排序桩（S2 侧：五因子排序，其他工单交付） ----------
@dataclass
class RankingStub:
    """返回注入的 top3：[{"staff_no": int, "factor_values": dict}]，顺序即排名。"""
    top3: list[dict] = field(default_factory=list)

    def top3_candidates(self, lead_id) -> list[dict]:
        return [dict(c) for c in self.top3]


# ---------- 模型网关桩（S5-GW） ----------
@dataclass
class ModelGatewayStub:
    """scenario 决定每次调用返回什么；calls 记录全部出站请求体（AC4 快照）。

    scenario:
      valid          按排名顺序、长度合规的理由
      swapped        调换前两名顺序（AC1）
      added          多加一名候选
      removed        少一名候选
      long_reason    reason 41 字（越界）
      long_caution   caution 31 字（越界）
      extra_key      输出带 Schema 外字段
      name_leak      输出/请求中混入真实姓名（隐私红线自检）
    """
    scenario: str = "valid"
    calls: list[dict] = field(default_factory=list)
    fail_times: int = 0  # 前 N 次按 scenario 返回，之后返回 valid（重试恢复路径）

    def _valid_output(self, refs: list[str]) -> dict:
        return {"candidates": [
            {"staff_ref": r, "reason": f"行业匹配且当前负荷适中，建议优先对接（{i + 1}）"}
            for i, r in enumerate(refs)
        ]}

    def call_model(self, payload: dict) -> dict:
        self.calls.append(payload)  # 出站快照（员工仅 [STAFF_n]）
        refs = [c["staff_ref"] for c in payload["input"]["candidates"]]
        s = self.scenario if self.fail_times <= 0 or len(self.calls) <= self.fail_times else "valid"
        if s == "swapped":
            swapped = list(refs)
            swapped[0], swapped[1] = swapped[1], swapped[0]
            return self._valid_output(swapped)
        if s == "added":
            out = self._valid_output(refs)
            out["candidates"].append({"staff_ref": refs[-1], "reason": "重复候选，测试增删拦截"})
            return out
        if s == "removed":
            out = self._valid_output(refs)
            out["candidates"] = out["candidates"][:2]
            return out
        if s == "long_reason":
            out = self._valid_output(refs)
            out["candidates"][0]["reason"] = "这" * 41
            return out
        if s == "long_caution":
            out = self._valid_output(refs)
            out["candidates"][0]["caution"] = "负" * 31
            return out
        if s == "extra_key":
            out = self._valid_output(refs)
            out["candidates"][0]["rank_score"] = 99
            return out
        if s == "name_leak":
            out = self._valid_output(refs)
            out["candidates"][0]["reason"] = "林晓峰 行业匹配，建议对接"
            return out
        return self._valid_output(refs)


# ---------- CRM 分配接口桩（S2-CRM） ----------
@dataclass
class CrmAssignmentStub:
    calls: list[dict] = field(default_factory=list)

    def assign_owner(self, lead_id: str, owner_staff_id: str, operator_staff_id: str) -> None:
        self.calls.append({"lead_id": str(lead_id), "owner_staff_id": str(owner_staff_id),
                           "operator_staff_id": str(operator_staff_id)})


# ---------- 消息中心桩（平台消息中心） ----------
@dataclass
class MessageCenterStub:
    notifications: list[dict] = field(default_factory=list)

    def notify_assignee(self, staff_id: str, lead_id: str) -> None:
        self.notifications.append({"staff_id": str(staff_id), "lead_id": str(lead_id)})


# ---------- 复核队列桩（S5-GW：AI 复核队列） ----------
@dataclass
class ReviewQueueStub:
    """L2 复核队列登记（复核级别 L2，指向招商主管）。

    任务编排（service.run_assign_task）只在建议通过后置校验（status=pending_review）
    时调用 enqueue；后置校验失败或重试耗尽（status=failed）不登记。
    生产替换为 S5-GW 真实复核队列（见 README 对接点）。
    """
    entries: list[dict] = field(default_factory=list)

    def enqueue(self, suggestion_id: str, lead_id: str,
                candidates: list[dict] | None = None) -> dict:
        entry = {
            "suggestion_id": str(suggestion_id),
            "lead_id": str(lead_id),
            "review_level": "L2",
            "reviewer_role": "supervisor",  # 指向招商主管
            "candidates": list(candidates or []),
        }
        self.entries.append(entry)
        return entry


# ---------- IAM 桩（S2-IAM） ----------
@dataclass
class IamStub:
    """staff_no -> {id, role, name}；生产替换为 S2-IAM 身份/角色/数据范围服务。"""
    staff_by_no: dict[int, dict]

    def resolve(self, staff_no: int) -> dict | None:
        return self.staff_by_no.get(staff_no)

    def is_supervisor(self, staff_no: int) -> bool:
        s = self.resolve(staff_no)
        return bool(s and s["role"] == "supervisor")
