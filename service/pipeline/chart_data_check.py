"""图表数据检查（纯函数，无 IO）。

在 pyecharts 真正落盘前读取 ``chart.options``，统计每个 series 的数据点数量、
空值数量和数值型数量。沙箱把摘要通过 stdout 标记回传给父进程，生成阶段据此
把"图表能渲染但数据为空/全为 0"的情况当作可修复失败或警告，而不是静默成功。

这里不做业务正确性判断（例如数值是否等于原始表），只做确定性的空数据守卫；
数值口径核对结果（reconcile）在本模块合并成警告/错误项。
"""
from __future__ import annotations

import math
import os
from typing import Any, Iterator

STATS_PREFIX = "__CHART_DATA_STATS__"

# plan.chart_type -> 允许实际出现的 ECharts series 类型（大小写/分隔符已归一）
_EXPECTED_SERIES_TYPES = {
    "line": {"line"},
    "area": {"line"},
    "bar": {"bar", "pictorialbar"},
    "histogram": {"bar"},
    "pie": {"pie"},
    "scatter": {"scatter", "effectscatter"},
    "boxplot": {"boxplot"},
    "heatmap": {"heatmap"},
    "treemap": {"treemap"},
    "radar": {"radar"},
    "funnel": {"funnel"},
    "gauge": {"gauge"},
    "candlestick": {"candlestick", "kline"},
    "wordcloud": {"wordcloud"},
    "graph": {"graph"},
    "parallel": {"parallel"},
    "sankey": {"sankey"},
    "themeriver": {"themeriver"},
    "sunburst": {"sunburst"},
    "map": {"map"},
}


def _is_missing(value: Any) -> bool:
    """None / NaN / 空字符串视为空值；0 是有效数值。"""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, float):
        return math.isnan(value)
    return False


def _iter_values(value: Any) -> Iterator[Any]:
    """展开 series data 中的嵌套结构，取出真正的取值。"""
    if isinstance(value, dict):
        if "value" in value:
            yield from _iter_values(value["value"])
        else:
            for key, item in value.items():
                # children/links 等也是图表内容的一部分
                if key in {"children", "links"}:
                    yield from _iter_values(item)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_values(item)
        return
    yield value


def _point_is_empty(point: Any) -> bool:
    """一个数据点是否为空（标量 / 字典 / 数组都按叶子值判断）。"""
    leaves = list(_iter_values(point))
    return bool(leaves) and all(_is_missing(leaf) for leaf in leaves)


def summarize_chart_options(options: dict[str, Any] | None) -> dict[str, Any]:
    """把 pyecharts options 压成可 JSON 序列化的数据摘要。"""
    options = options if isinstance(options, dict) else {}
    series = options.get("series")
    if isinstance(series, dict):
        series = [series]
    if not isinstance(series, list):
        series = []

    summary = {
        "series_count": 0,
        "types": [],
        "total_points": 0,
        "empty_points": 0,
        "numeric_values": 0,
        "zero_values": 0,
        "has_dataset": bool(options.get("dataset")),
        "series": [],
    }
    for node in series:
        if not isinstance(node, dict):
            continue
        chart_type = str(node.get("type") or "")
        data = node.get("data")
        points = data if isinstance(data, list) else ([] if data is None else [data])
        empty_points = sum(1 for point in points if _point_is_empty(point))
        leaves = []
        for point in points:
            leaves.extend(_iter_values(point))
        numeric_values = [
            value for value in leaves
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            and not _is_missing(value)
        ]
        zero_values = [value for value in numeric_values if value == 0]
        summary["series_count"] += 1
        summary["types"].append(chart_type)
        summary["total_points"] += len(points)
        summary["empty_points"] += empty_points
        summary["numeric_values"] += len(numeric_values)
        summary["zero_values"] += len(zero_values)
        summary["series"].append({
            "type": chart_type,
            "name": str(node.get("name") or ""),
            "points": len(points),
            "empty_points": empty_points,
            "numeric_values": len(numeric_values),
            "zero_values": len(zero_values),
        })
    return summary


def reconcile_issues(summary: dict[str, Any] | None) -> list[dict[str, Any]]:
    """数值口径核对结果的严重级判定。

    默认 matched/partial/skipped 不产生 error；unmatched 仅在
    ``RECONCILE_STRICT=1`` 时升级为可修复 error（进 debug 回路），
    否则保持 warning。
    """
    if not isinstance(summary, dict):
        return []
    rec = summary.get("reconcile")
    if not isinstance(rec, dict):
        return []
    status = str(rec.get("status") or "")
    if status in ("matched", "skipped", ""):
        return []
    from service.pipeline.chart_reconcile import contract_text

    contract = rec.get("contract") if isinstance(rec.get("contract"), dict) else None
    ctext = contract_text(contract)
    prefix = f"数值核对（{ctext}）" if ctext else "数值核对"
    points = int(rec.get("points") or 0)
    matched = int(rec.get("matched") or 0)
    if status == "partial":
        return [{
            "code": "DATA_RECONCILE_PARTIAL",
            "severity": "warning",
            "message": f"{prefix}：{matched}/{points} 点一致，含筛选或换算时属正常",
        }]
    strict = str(os.environ.get("RECONCILE_STRICT", "0")).strip() == "1"
    mismatch = ""
    for s in rec.get("series") or []:
        for m in (s.get("mismatch") or [])[:2]:
            mismatch = str(m)
            break
        if mismatch:
            break
    suffix = f"，首个差异：{mismatch}" if mismatch else ""
    severity = "error" if strict else "warning"
    return [{
        "code": "DATA_RECONCILE_MISMATCH",
        "severity": severity,
        "message": f"{prefix}：仅 {matched}/{points} 点一致，请检查取数与聚合口径{suffix}",
        "repairable": True,
    }]


def chart_data_issues(summary: dict[str, Any] | None) -> list[dict[str, Any]]:
    """根据数据摘要给出问题列表（severity=error/warning）。

    使用 ``dataset`` 的图表不在本函数判断范围内，避免把合法的 dataset 图表误判为空。
    数值口径核对（reconcile）与数据形态问题合并返回。
    """
    if not isinstance(summary, dict):
        return []
    issues: list[dict[str, Any]] = []
    rec_issues = reconcile_issues(summary)
    if summary.get("has_dataset"):
        return rec_issues
    if int(summary.get("series_count") or 0) == 0:
        issues.append({
            "code": "CHART_DATA_EMPTY",
            "severity": "error",
            "message": "图表没有 series，无法确认数据已写入",
        })
        return issues + [i for i in rec_issues if i["severity"] == "error"]

    total = int(summary.get("total_points") or 0)
    empty = int(summary.get("empty_points") or 0)
    numeric = int(summary.get("numeric_values") or 0)
    zero = int(summary.get("zero_values") or 0)

    if total <= 0:
        issues.append({
            "code": "CHART_DATA_EMPTY",
            "severity": "error",
            "message": "图表 series 没有数据点",
        })
        return issues + [i for i in rec_issues if i["severity"] == "error"]
    if empty >= total:
        issues.append({
            "code": "CHART_DATA_ALL_NULL",
            "severity": "error",
            "message": f"图表 {total} 个数据点全部为空值",
        })
        return issues + [i for i in rec_issues if i["severity"] == "error"]
    if empty / total >= 0.5:
        issues.append({
            "code": "CHART_DATA_MOSTLY_EMPTY",
            "severity": "warning",
            "message": f"图表有 {empty}/{total} 个数据点为空，图形可能不完整",
        })
    if numeric > 0 and zero >= numeric:
        issues.append({
            "code": "CHART_DATA_ALL_ZERO",
            "severity": "warning",
            "message": "图表所有数值都是 0，请确认数据筛选或聚合是否正确",
        })
    issues.extend(rec_issues)
    return issues


def normalize_series_type(value: Any) -> str:
    """把 Line / themeRiver / theme_river 归一成小写无分隔形式。"""
    return str(value or "").strip().lower().replace("_", "").replace("-", "").replace(" ", "")


def chart_type_mismatch(
    summary: dict[str, Any] | None,
    chart_type: str,
) -> dict[str, Any] | None:
    """计划类型与 HTML 中实际 series 类型不一致时给出警告。"""
    if not isinstance(summary, dict):
        return None
    expected = _EXPECTED_SERIES_TYPES.get(normalize_series_type(chart_type))
    actual = {
        normalize_series_type(item) for item in (summary.get("types") or [])
        if normalize_series_type(item)
    }
    if not expected or not actual:
        return None
    # 计划类型只要出现在实际 series 中就不算偏离；允许叠加辅助层
    # （如箱线图 + 散点展示原始观测值、柱状图 + 折线做双轴）。
    if actual & expected:
        return None
    return {
        "code": "CHART_TYPE_MISMATCH",
        "severity": "warning",
        "message": (
            f"计划类型为 {chart_type}，实际图表 series 为 "
            f"{', '.join(sorted(actual))}；请确认是否偏离计划"
        ),
    }
