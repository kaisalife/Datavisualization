"""清洗规则模型与校验（结构化，不使用 eval 表达式）。

规则以 JSON 描述，随会话落盘 ``clean_rules.json``，可复现（FR-09）。
非法规则在提交阶段就被拒绝（含步骤序号的原因），不会进入执行。
"""
from __future__ import annotations

from pydantic import BaseModel, field_validator

_ALLOWED_OPS = {
    "drop_empty", "dedup", "fill", "convert", "filter",
    "rename", "drop_cols", "derive", "strip", "sort", "limit",
}
_FILTER_CMPS = {"eq", "ne", "gt", "gte", "lt", "lte", "in", "notin", "contains"}
_FILL_STRATEGIES = {"zero", "mean", "median", "mode", "ffill", "value"}
_CONVERT_TO = {"float", "int", "str", "datetime", "bool"}
_DERIVE_OPS = {"+", "-", "*", "/"}


class CleaningRules(BaseModel):
    """清洗规则集：``steps`` 为有序步骤列表，每步一个算子。"""

    version: int = 1
    steps: list[dict]

    @field_validator("steps")
    @classmethod
    def _validate_steps(cls, steps: list[dict]) -> list[dict]:
        if not isinstance(steps, list):
            raise ValueError("steps 必须是列表")
        if len(steps) > 50:
            raise ValueError("清洗步骤过多（上限 50）")
        for i, step in enumerate(steps):
            cls._validate_step(i, step)
        return steps

    @staticmethod
    def _validate_step(i: int, step: dict) -> None:
        def need(*keys: str) -> None:
            missing = [k for k in keys if step.get(k) in (None, "")]
            if missing:
                raise ValueError(f"第 {i + 1} 步（{op}）缺少参数：{', '.join(missing)}")

        if not isinstance(step, dict):
            raise ValueError(f"第 {i + 1} 步必须是对象")
        op = str(step.get("op") or "")
        if op not in _ALLOWED_OPS:
            raise ValueError(f"第 {i + 1} 步使用了不支持的算子：{op or '(空)'}")
        if op == "drop_empty":
            axis = step.get("axis", "both")
            if axis not in ("rows", "cols", "both"):
                raise ValueError(f"第 {i + 1} 步 axis 只支持 rows/cols/both")
        elif op == "dedup":
            subset = step.get("subset")
            if subset is not None and not isinstance(subset, list):
                raise ValueError(f"第 {i + 1} 步 subset 必须是列名列表")
        elif op == "fill":
            need("col", "strategy")
            if step["strategy"] not in _FILL_STRATEGIES:
                raise ValueError(f"第 {i + 1} 步 strategy 不支持：{step['strategy']}")
            if step["strategy"] == "value" and "value" not in step:
                raise ValueError(f"第 {i + 1} 步 strategy=value 需要提供 value")
        elif op == "convert":
            need("col", "to")
            if step["to"] not in _CONVERT_TO:
                raise ValueError(f"第 {i + 1} 步 to 只支持：{', '.join(sorted(_CONVERT_TO))}")
        elif op == "filter":
            where = step.get("where")
            if not isinstance(where, list) or not where:
                raise ValueError(f"第 {i + 1} 步 filter 需要 where 条件列表")
            for cond in where:
                if not isinstance(cond, dict) or not cond.get("col"):
                    raise ValueError(f"第 {i + 1} 步 where 条件需要 col")
                cmp_ = str(cond.get("cmp") or "")
                if cmp_ not in _FILTER_CMPS:
                    raise ValueError(f"第 {i + 1} 步 where cmp 不支持：{cmp_ or '(空)'}")
        elif op == "rename":
            mapping = step.get("mapping")
            if not isinstance(mapping, dict) or not mapping:
                raise ValueError(f"第 {i + 1} 步 rename 需要 mapping")
        elif op == "drop_cols":
            need("columns")
            if not isinstance(step["columns"], list):
                raise ValueError(f"第 {i + 1} 步 columns 必须是列表")
        elif op == "derive":
            need("name", "expr")
            expr = step.get("expr")
            if not isinstance(expr, dict) or str(expr.get("op") or "") not in _DERIVE_OPS:
                raise ValueError(f"第 {i + 1} 步 derive.expr.op 只支持 {''.join(sorted(_DERIVE_OPS))}")
        elif op == "sort":
            need("by")
            if "ascending" in step and not isinstance(step["ascending"], bool):
                raise ValueError(f"第 {i + 1} 步 ascending 必须是布尔值")
        elif op == "limit":
            need("n")
            try:
                if int(step["n"]) < 1:
                    raise ValueError
            except (TypeError, ValueError):
                raise ValueError(f"第 {i + 1} 步 n 必须是正整数") from None
