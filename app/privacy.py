# -*- coding: utf-8 -*-
"""隐私映射：模型请求体中员工只以 [STAFF_n] 形式出现（AC4）。

staff_ref = [STAFF_<staff_no>]，staff_no 为员工表中的匿名编号。
出站 payload 不含 name；privacy_snapshot 供测试断言。
"""
import re

STAFF_REF_PATTERN = re.compile(r"^\[STAFF_[0-9]+\]$")


def staff_ref(staff_no: int) -> str:
    return f"[STAFF_{staff_no}]"


def build_prompt_payload(lead, candidates: list[dict]) -> dict:
    """candidates: [{"staff_id", "staff_no", "factor_values", ...}]（按程序排名顺序）。

    输出脱敏 payload：员工只出现 staff_ref 与因子原始值，无姓名。
    """
    return {
        "lead": {
            "industry": lead.industry,
            "requirement_summary": lead.requirement_summary,
            "initial_tier": lead.initial_tier,
        },
        "candidates": [
            {
                "staff_ref": staff_ref(c["staff_no"]),
                "factor_values": c["factor_values"],
            }
            for c in candidates
        ],
    }
