"""清洗规则执行器：确定性应用 + 逐步日志。

失败即停：任一步抛错立即返回失败，日志带规则序号与原因，绝不静默跳过。
日志记录每步的行数前后与改动单元格数，供预览页展示"清洗做了什么"。
"""
from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd


def _cell_changes(before: pd.DataFrame, after: pd.DataFrame) -> int:
    """保守估计被改动的单元格数（形状一致时逐元素比较，否则记行差）。"""
    try:
        if before.shape == after.shape:
            common = [c for c in before.columns if c in after.columns]
            diff = 0
            for c in common:
                a = before[c].reset_index(drop=True)
                b = after[c].reset_index(drop=True)
                neq = (a.astype(str) != b.astype(str)) & ~(a.isna() & b.isna())
                diff += int(neq.sum())
            return diff
    except Exception:
        pass
    return -1


def _apply_convert(df: pd.DataFrame, step: dict) -> pd.DataFrame:
    col, to = step["col"], step["to"]
    s = df[col]
    if to in ("float", "int"):
        # 复用接入层的文本数值解析（千分位/百分号/会计负数/货币符号）
        from service.data_ingestion.normalize import _FAIL, _parse_number

        def _num_val(v: Any):
            p = _parse_number(v)
            if p is _FAIL:
                return pd.NA
            if isinstance(p, float) and p != p:
                return pd.NA
            try:
                return float(p)
            except (TypeError, ValueError):
                return pd.NA

        converted = s.map(_num_val)
        # pd.NA 会卡在 astype，统一经 to_numeric 收敛为 NaN
        if to == "int":
            df[col] = pd.to_numeric(converted, errors="coerce").round().astype("Int64")
        else:
            df[col] = pd.to_numeric(converted, errors="coerce")
    elif to == "str":
        df[col] = s.astype(object).map(
            lambda v: "" if v is None or (isinstance(v, float) and v != v) else str(v)
        )
    elif to == "datetime":
        try:
            df[col] = pd.to_datetime(s, errors="coerce", format="mixed")
        except (TypeError, ValueError):
            df[col] = pd.to_datetime(s, errors="coerce")
    elif to == "bool":
        mapping = {"true": True, "1": True, "是": True, "y": True, "yes": True,
                   "false": False, "0": False, "否": False, "n": False, "no": False}
        df[col] = s.map(
            lambda v: mapping.get(str(v).strip().lower(), v) if isinstance(v, str) else v
        )
    return df


def _apply_derive(result: pd.DataFrame, step: dict) -> pd.DataFrame:
    """添加计算列：expr = {"a": 列名或常数, "b": 列名或常数, "op": "+-*/"}。"""
    name, expr = step["name"], step["expr"]

    def _operand(key: Any) -> pd.Series:
        if isinstance(key, (int, float)) and not isinstance(key, bool):
            return pd.Series(float(key), index=result.index)
        if key not in result.columns:
            raise ValueError(f"列不存在：{key}")
        return pd.to_numeric(result[key], errors="coerce")

    a, b = _operand(expr.get("a")), _operand(expr.get("b"))
    op = str(expr["op"])
    if op == "+":
        series = a + b
    elif op == "-":
        series = a - b
    elif op == "*":
        series = a * b
    else:
        with np.errstate(all="ignore"):
            series = a / b
    result[name] = series.replace([np.inf, -np.inf], pd.NA)
    return result


def _cmp_mask(s: pd.Series, cmp_: str, value: Any) -> pd.Series:
    if cmp_ == "eq":
        return s.astype(str) == str(value)
    if cmp_ == "ne":
        return s.astype(str) != str(value)
    num = pd.to_numeric(s, errors="coerce")
    val = float(value)
    if cmp_ == "gt":
        return num > val
    if cmp_ == "gte":
        return num >= val
    if cmp_ == "lt":
        return num < val
    if cmp_ == "lte":
        return num <= val
    if cmp_ == "in":
        vals = value if isinstance(value, (list, tuple, set)) else [value]
        return s.astype(str).isin([str(v) for v in vals])
    if cmp_ == "notin":
        vals = value if isinstance(value, (list, tuple, set)) else [value]
        return ~s.astype(str).isin([str(v) for v in vals])
    if cmp_ == "contains":
        return s.astype(str).str.contains(re.escape(str(value)), regex=False, na=False)
    raise ValueError(f"不支持的比较符：{cmp_}")


def apply_rules(df: pd.DataFrame, rules: dict) -> tuple[pd.DataFrame, dict]:
    """按序执行清洗规则。

    Args:
        df: 输入帧（不会被原地修改）
        rules: {"version": 1, "steps": [...]}（校验由 rules.CleaningRules 负责）

    Returns:
        (df_clean, log)；失败时返回 (原帧, {"ok": False, "steps": [...], "error": ...})。

    Raises:
        ValueError: 步骤引用了不存在的列等执行期错误（含步骤序号）。
    """
    steps = rules.get("steps") if isinstance(rules, dict) else None
    steps = steps if isinstance(steps, list) else []
    log_steps: list[dict] = []
    result = df.copy()
    rows_before = len(result)

    for i, step in enumerate(steps):
        op = str(step.get("op") or "")
        entry: dict[str, Any] = {"index": i, "op": op, "rows_before": len(result)}
        before = result.copy()
        try:
            if op == "drop_empty":
                axis = step.get("axis", "both")
                blank = result.replace(r"^\s*$", pd.NA, regex=True)
                if axis in ("rows", "both"):
                    result = result[~blank.isna().all(axis=1)]
                if axis in ("cols", "both"):
                    keep = [c for c in result.columns if not blank[c].isna().all()]
                    result = result[keep]
                entry["detail"] = f"axis={axis}"
            elif op == "dedup":
                subset = step.get("subset")
                if subset:
                    missing = [c for c in subset if c not in result.columns]
                    if missing:
                        raise ValueError(f"列不存在：{', '.join(missing)}")
                n0 = len(result)
                result = result.drop_duplicates(subset=subset or None, keep="first")
                entry["detail"] = f"移除 {n0 - len(result)} 行重复"
            elif op == "fill":
                col = step["col"]
                if col not in result.columns:
                    raise ValueError(f"列不存在：{col}")
                strategy = step["strategy"]
                s = result[col]
                if strategy == "zero":
                    result[col] = s.fillna(0)
                elif strategy in ("mean", "median"):
                    if not pd.api.types.is_numeric_dtype(s):
                        raise ValueError(f"列 {col} 不是数值列，不能按 {strategy} 填充")
                    result[col] = s.fillna(s.mean() if strategy == "mean" else s.median())
                elif strategy == "mode":
                    modes = s.dropna().mode()
                    if len(modes):
                        result[col] = s.fillna(modes.iloc[0])
                elif strategy == "ffill":
                    result[col] = s.ffill()
                else:
                    result[col] = s.fillna(step.get("value"))
                entry["detail"] = f"{col} ← {strategy}"
            elif op == "convert":
                col = step["col"]
                if col not in result.columns:
                    raise ValueError(f"列不存在：{col}")
                result = _apply_convert(result, step)
                entry["detail"] = f"{col} → {step['to']}"
            elif op == "filter":
                mask = pd.Series(True, index=result.index)
                for cond in step["where"]:
                    col = cond["col"]
                    if col not in result.columns:
                        raise ValueError(f"列不存在：{col}")
                    mask &= _cmp_mask(result[col], str(cond.get("cmp") or ""), cond.get("value"))
                result = result[mask]
                entry["detail"] = f"保留 {len(result)}/{len(before)} 行"
            elif op == "rename":
                mapping = {k: v for k, v in step["mapping"].items() if k in result.columns}
                result = result.rename(columns=mapping)
                entry["detail"] = f"重命名 {len(mapping)} 列"
            elif op == "drop_cols":
                missing = [c for c in step["columns"] if c not in result.columns]
                keep = [c for c in result.columns if c not in set(step["columns"])]
                result = result[keep]
                entry["detail"] = f"删除 {len(step['columns']) - len(missing)} 列"
            elif op == "derive":
                result = _apply_derive(result, step)
                entry["detail"] = f"新增列 {step['name']}"
            elif op == "strip":
                changed = 0
                for c in result.columns:
                    if result[c].dtype == object:
                        stripped = result[c].map(
                            lambda v: v.strip() if isinstance(v, str) else v
                        )
                        changed += int((stripped.astype(str) != result[c].astype(str)).sum())
                        result[c] = stripped
                entry["detail"] = f"去除首尾空白，改动 {changed} 格"
            elif op == "sort":
                by = step["by"]
                if by not in result.columns:
                    raise ValueError(f"列不存在：{by}")
                result = result.sort_values(
                    by=by, ascending=bool(step.get("ascending", True)), kind="stable"
                ).reset_index(drop=True)
                entry["detail"] = f"按 {by} 排序"
            elif op == "limit":
                result = result.head(int(step["n"]))
                entry["detail"] = f"保留前 {len(result)} 行"
            else:  # pragma: no cover - rules 校验已拦截
                raise ValueError(f"不支持的算子：{op}")
            entry["ok"] = True
        except Exception as exc:
            entry["ok"] = False
            entry["error"] = str(exc)
            log_steps.append(entry)
            log = {
                "ok": False,
                "steps": log_steps,
                "rows_before": rows_before,
                "rows_after": len(result),
                "error": f"第 {i + 1} 步（{op}）失败：{exc}",
            }
            return df.copy(), log

        entry["rows_after"] = len(result)
        entry["cells_changed"] = _cell_changes(before, result)
        log_steps.append(entry)

    log = {
        "ok": True,
        "steps": log_steps,
        "rows_before": rows_before,
        "rows_after": len(result),
        "cells_changed": sum(int(s.get("cells_changed") or 0) for s in log_steps if s.get("cells_changed", -1) >= 0),
    }
    return result, log
