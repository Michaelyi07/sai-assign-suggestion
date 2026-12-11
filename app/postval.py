# -*- coding: utf-8 -*-
"""后置校验：①输出 Schema（含长度边界、additionalProperties=false）②顺序与集合必须与程序排名完全一致。

不一致 → 判失败并触发重试（违规说明追加进下次提示上下文）；重试耗尽 → 任务失败。
"""
import json
from pathlib import Path

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "prompt" / "output_schema.json"
REASON_MAX = 40
CAUTION_MAX = 30


def _load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def validate_schema(output: dict) -> list[str]:
    """按 prompt/output_schema.json 校验；返回违规说明列表（空=通过）。"""
    schema = _load_schema()
    errs: list[str] = []
    if not isinstance(output, dict):
        return ["output is not a JSON object"]
    extra_top = set(output) - set(schema["properties"])
    if extra_top:
        errs.append(f"top-level additionalProperties not allowed: {sorted(extra_top)}")
    for k in schema.get("required", []):
        if k not in output:
            errs.append(f"missing required key: {k}")
    cands = output.get("candidates")
    if not isinstance(cands, list):
        errs.append("candidates must be an array")
        return errs
    if not (schema["properties"]["candidates"]["minItems"] <= len(cands)
            <= schema["properties"]["candidates"]["maxItems"]):
        errs.append(f"candidates length must be 3, got {len(cands)}")
    item_schema = schema["properties"]["candidates"]["items"]
    for i, c in enumerate(cands):
        if not isinstance(c, dict):
            errs.append(f"candidates[{i}] is not an object")
            continue
        extra = set(c) - set(item_schema["properties"])
        if extra:
            errs.append(f"candidates[{i}] additionalProperties not allowed: {sorted(extra)}")
        for k in item_schema.get("required", []):
            if k not in c:
                errs.append(f"candidates[{i}] missing required key: {k}")
        ref = c.get("staff_ref")
        if ref is not None and not isinstance(ref, str):
            errs.append(f"candidates[{i}].staff_ref must be a string")
        reason = c.get("reason")
        if reason is not None:
            if not isinstance(reason, str) or not (1 <= len(reason) <= REASON_MAX):
                errs.append(f"candidates[{i}].reason must be a string of 1-{REASON_MAX} chars")
        caution = c.get("caution")
        if caution is not None:
            if not isinstance(caution, str) or not (1 <= len(caution) <= CAUTION_MAX):
                errs.append(f"candidates[{i}].caution must be a string of 1-{CAUTION_MAX} chars")
    return errs


def validate_consistency(output: dict, top3_refs: list[str]) -> list[str]:
    """输出 staff_ref 的顺序与集合必须与程序 top3 完全一致；调换顺序/增删候选均判失败。"""
    errs: list[str] = []
    cands = output.get("candidates") or []
    out_refs = [c.get("staff_ref") for c in cands if isinstance(c, dict)]
    if out_refs != top3_refs:
        if sorted(out_refs) == sorted(top3_refs):
            errs.append(
                f"candidate order swapped: expected {top3_refs}, got {out_refs}")
        else:
            missing = sorted(set(top3_refs) - set(out_refs))
            added = sorted(set(out_refs) - set(top3_refs))
            errs.append(
                f"candidate set mismatch: missing={missing} added={added}")
    return errs


def post_validate(output: dict, top3_refs: list[str]) -> list[str]:
    """两类校验都执行：即使 Schema 有违规也同时报告顺序/集合问题，让一次重试修完所有违规。"""
    return validate_schema(output) + validate_consistency(output, top3_refs)
