"""确定性清洗建议（proposer）。

零风险项（auto）：去全空行列、字符串去首尾空白——只删"无信息"内容，
不会改变任何有效数值的口径。
需确认项（confirm）：去重、填缺失、转日期、文本转数值、删常量列——
会改变数据形态，由用户逐项勾选后生效。

LLM 建议入口后续可在此基础上叠加（输出与本模块相同的规则 JSON）。
"""
from __future__ import annotations

from typing import Any

import pandas as pd

from service.data_cleaning.quality import profile_quality


def _has_untrimmed(df: pd.DataFrame) -> bool:
    for c in list(df.columns)[:20]:
        if df[c].dtype == object:
            try:
                sample = [v for v in df[c].head(200) if isinstance(v, str)]
                if any(v != v.strip() for v in sample):
                    return True
            except Exception:
                continue
    return False


def suggest_rules(df: pd.DataFrame, quality: dict | None = None) -> dict:
    """基于体检结果给出两档清洗建议。

    Returns:
        {"quality": {...}, "auto": [{"rule", "reason"}], "confirm": [...]}
    """
    q = quality or profile_quality(df)
    auto: list[dict[str, str]] = []
    confirm: list[dict[str, str]] = []

    if q.get("empty_cols") or q.get("empty_rows"):
        auto.append({
            "rule": {"op": "drop_empty", "axis": "both"},
            "reason": f"移除全空列 {q.get('empty_cols', 0)} 个 / 全空行 {q.get('empty_rows', 0)} 行（无信息内容）",
        })
    if _has_untrimmed(df):
        auto.append({
            "rule": {"op": "strip"},
            "reason": "部分文本值带首尾空白，去除后可避免分组与匹配出错",
        })

    if q.get("duplicate_rows"):
        confirm.append({
            "rule": {"op": "dedup"},
            "reason": f"存在 {q['duplicate_rows']} 行完全重复，去重避免重复计量",
        })

    columns = q.get("columns") or []
    fill_targets = [c["name"] for c in columns
                    if 0 < c.get("missing_ratio", 0) <= 0.5
                    and c.get("dtype", "").startswith(("float", "int"))]
    if fill_targets:
        names = "、".join(fill_targets[:3]) + (" 等" if len(fill_targets) > 3 else "")
        confirm.append({
            "rule": {"op": "fill", "col": fill_targets[0], "strategy": "median"},
            "reason": f"数值列 {names} 存在缺失；示例规则按中位数填充「{fill_targets[0]}」，可调整列名",
        })

    date_cols = [c["name"] for c in columns if c.get("date_like_ratio", 0) >= 0.5]
    if date_cols:
        confirm.append({
            "rule": {"op": "convert", "col": date_cols[0], "to": "datetime"},
            "reason": f"「{date_cols[0]}」多为日期文本，转为日期后可按时间排序与筛选"
                      + (f"（共 {len(date_cols)} 列疑似）" if len(date_cols) > 1 else ""),
        })

    text_cols = [c["name"] for c in columns if c.get("numeric_like_ratio", 0) >= 0.3]
    if text_cols:
        confirm.append({
            "rule": {"op": "convert", "col": text_cols[0], "to": "float"},
            "reason": f"「{text_cols[0]}」多为文本型数字（千分位/百分号），转数值后才能正确聚合"
                      + (f"（共 {len(text_cols)} 列）" if len(text_cols) > 1 else ""),
        })

    constant_cols = [c["name"] for c in columns if c.get("constant")]
    if constant_cols:
        confirm.append({
            "rule": {"op": "drop_cols", "columns": constant_cols},
            "reason": f"常量列不携带区分信息：{'、'.join(constant_cols[:3])}",
        })

    return {"quality": q, "auto": auto, "confirm": confirm}
