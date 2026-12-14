"""数据体检（Quality Profile）。

只读统计，不修改数据；用于预览页「数据体检」区与清洗建议的输入。
大帧护栏：混合类型/文本型数字等需要逐值判断的指标按列采样（≤200 值），
缺失率/重复行等向量化指标全量计算。
"""
from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

_MAX_DETAIL_COLUMNS = 40
_SAMPLE_VALUES = 200


def _mixed_type_ratio(series: pd.Series) -> float:
    """非空采样值里“多数派类型以外”的占比（混合类型列的信号）。"""
    values = [v for v in series.head(_SAMPLE_VALUES) if not _is_nan(v) and v is not None]
    if len(values) < 5:
        return 0.0
    kinds: dict[str, int] = {}
    for v in values:
        if isinstance(v, bool):
            k = "bool"
        elif isinstance(v, (int, float, np.integer, np.floating)):
            k = "number"
        elif isinstance(v, str):
            k = "str"
        else:
            k = type(v).__name__
        kinds[k] = kinds.get(k, 0) + 1
    majority = max(kinds.values())
    return 1.0 - majority / len(values)


def _is_nan(v: Any) -> bool:
    return isinstance(v, float) and v != v


def _numeric_like_ratio(series: pd.Series) -> float:
    """文本列里可转数值的比例（"1,200" / "12.5%" / "¥3" 这类）。"""
    from service.data_ingestion.normalize import _FAIL, _parse_number

    values = [v for v in series.head(_SAMPLE_VALUES) if isinstance(v, str) and v.strip()]
    if not values:
        return 0.0
    hit = 0
    for v in values:
        try:
            parsed = _parse_number(v)
        except Exception:
            continue
        if parsed is not _FAIL and not (isinstance(parsed, float) and parsed != parsed):
            # 数值文本才算“可转数值”；纯数字单元格不算
            hit += 1
    return hit / len(values)


def _date_like_ratio(series: pd.Series) -> float:
    values = [v for v in series.head(_SAMPLE_VALUES) if isinstance(v, str) and v.strip()]
    if not values:
        return 0.0
    try:
        parsed = pd.to_datetime(pd.Series(values), errors="coerce")
    except Exception:
        return 0.0
    return float(parsed.notna().mean())


def _outlier_count(s: pd.Series) -> int:
    v = s.dropna()
    if len(v) < 8:
        return 0
    q1, q3 = v.quantile(0.25), v.quantile(0.75)
    iqr = q3 - q1
    if iqr <= 0:
        return 0
    return int(((v < q1 - 1.5 * iqr) | (v > q3 + 1.5 * iqr)).sum())


def profile_quality(df: pd.DataFrame) -> dict[str, Any]:
    """体检一张 DataFrame，输出列级指标、表级问题与质量分。

    Returns:
        {"rows", "cols", "duplicate_rows", "empty_rows", "empty_cols",
         "score", "columns": [...], "issues": [...]}
    """
    rows, ncols = len(df), len(df.columns)
    dup_rows = int(df.duplicated().sum()) if rows else 0
    na_matrix = df.isna()
    empty_rows = int(na_matrix.all(axis=1).sum()) if rows else 0
    if rows:
        empty_cols = int(na_matrix.all(axis=0).sum())
    else:
        empty_cols = ncols

    columns: list[dict[str, Any]] = []
    issues: list[str] = []
    penalty = 0.0
    penalty += min(15.0, empty_cols * 5.0)
    if dup_rows > 0:
        penalty += 5.0
    penalty += min(10.0, empty_rows * 2.0)

    missing = (na_matrix.mean() if rows else pd.Series(dtype=float))
    detail_cols = list(df.columns)[:_MAX_DETAIL_COLUMNS]
    mixed_names: list[str] = []
    numeric_text_names: list[str] = []
    date_names: list[str] = []
    constant_names: list[str] = []
    high_missing: list[str] = []
    for col in detail_cols:
        s = df[col]
        m_ratio = float(missing.get(col, 0.0))
        try:
            nun = int(s.nunique(dropna=True))
        except Exception:
            nun = -1
        entry: dict[str, Any] = {
            "name": str(col),
            "dtype": str(s.dtype),
            "missing_ratio": round(m_ratio, 3),
            "nunique": nun,
        }
        if m_ratio >= 0.3:
            high_missing.append(str(col))
            penalty += 8.0
        if rows and nun <= 1:
            entry["constant"] = True
            constant_names.append(str(col))
            penalty += 2.0
        if s.dtype == object:
            mixed = _mixed_type_ratio(s)
            if mixed >= 0.3:
                entry["mixed_type_ratio"] = round(mixed, 3)
                mixed_names.append(str(col))
                penalty += 6.0
            num_like = _numeric_like_ratio(s)
            if num_like >= 0.3:
                entry["numeric_like_ratio"] = round(num_like, 3)
                numeric_text_names.append(str(col))
                penalty += 4.0
            date_like = _date_like_ratio(s)
            if date_like >= 0.5:
                entry["date_like_ratio"] = round(date_like, 3)
                date_names.append(str(col))
        elif pd.api.types.is_numeric_dtype(s):
            outliers = _outlier_count(s)
            if outliers:
                entry["outlier_count"] = outliers
        columns.append(entry)

    def _names(names: list[str], cap: int = 3) -> str:
        shown = "、".join(names[:cap])
        more = f" 等 {len(names)} 列" if len(names) > cap else ""
        return f"{shown}{more}"

    if high_missing:
        issues.append(f"{len(high_missing)} 列缺失率超 30%（{_names(high_missing)}）")
    if dup_rows:
        issues.append(f"存在 {dup_rows} 行完全重复")
    if empty_cols:
        issues.append(f"{empty_cols} 列全为空")
    if empty_rows:
        issues.append(f"{empty_rows} 行全为空")
    if constant_names:
        issues.append(f"常量列（只有一种取值）：{_names(constant_names)}")
    if mixed_names:
        issues.append(f"混合类型列：{_names(mixed_names)}")
    if numeric_text_names:
        issues.append(f"文本型数字列（可转数值）：{_names(numeric_text_names)}")
    if date_names:
        issues.append(f"疑似日期文本列（可转日期）：{_names(date_names)}")

    score = int(max(5, round(100 - penalty)))
    return {
        "rows": rows,
        "cols": ncols,
        "duplicate_rows": dup_rows,
        "empty_rows": empty_rows,
        "empty_cols": empty_cols,
        "score": score,
        "columns": columns,
        "issues": issues,
    }
