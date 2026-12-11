# -*- coding: utf-8 -*-
"""隐私映射：模型请求体中员工只以 [STAFF_n] 形式出现（AC4）。

staff_ref = [STAFF_<staff_no>]，staff_no 为员工表中的匿名编号。
出站 payload 不含 name；privacy_snapshot 供测试断言。
"""
import re

STAFF_REF_PATTERN = re.compile(r"^\[STAFF_[0-9]+\]$")


def staff_ref(staff_no: int) -> str:
    return f"[STAFF_{staff_no}]"


def scrub_names(text: str, name_to_ref: dict[str, str]) -> str:
    """防御性脱敏：自由文本字段中若出现员工姓名，一律替换为 [STAFF_n] 占位。

    长名优先替换，防止短名作为子串先被替换（如「林晓」先于「林晓峰明」命中）。
    """
    for name in sorted(name_to_ref, key=len, reverse=True):
        if name:
            text = text.replace(name, name_to_ref[name])
    return text


def build_prompt_payload(lead, candidates: list[dict], name_to_ref: dict[str, str] | None = None) -> dict:
    """candidates: [{"staff_id", "staff_no", "factor_values", ...}]（按程序排名顺序）。

    输出脱敏 payload：员工只出现 staff_ref 与因子原始值，无姓名；
    自由文本字段（requirement_summary）经 scrub_names 防御性清洗。
    """
    summary = lead.requirement_summary
    if name_to_ref:
        summary = scrub_names(summary, name_to_ref)
    return {
        "lead": {
            "industry": lead.industry,
            "requirement_summary": summary,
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
