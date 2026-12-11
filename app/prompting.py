# -*- coding: utf-8 -*-
"""提示词渲染：把脱敏 payload 渲染进 prompt_v1.md 模板（{{placeholders}}）。"""
from pathlib import Path

PROMPT_PATH = Path(__file__).resolve().parent.parent / "prompt" / "prompt_v1.md"


def render_prompt(payload: dict, violation_context: str = "") -> str:
    text = PROMPT_PATH.read_text(encoding="utf-8")
    lead = payload["lead"]
    lines = []
    for i, c in enumerate(payload["candidates"], start=1):
        fv = "、".join(f"{k} {v}" for k, v in c["factor_values"].items())
        lines.append(f"{i}. {c['staff_ref']}：{fv}")
    return (text
            .replace("{{lead_industry}}", str(lead["industry"]))
            .replace("{{requirement_summary}}", str(lead["requirement_summary"]))
            .replace("{{initial_tier}}", str(lead["initial_tier"]))
            .replace("{{candidates_block}}", "\n".join(lines))
            .replace("{{violation_context}}", violation_context or ""))
