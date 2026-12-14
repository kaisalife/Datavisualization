"""图表洞察（Insight）。

与数值核对同在沙箱渲染钩子中运行：基于渲染数据点与口径契约生成
**事实性**要点（不调用 LLM、不做因果判断），并入 ``__CHART_DATA_STATS__``
的 ``"insight"`` 键。父进程据此构建"数据解读"上下文卡片，导出报告一并携带。

要点只输出可由数据直接计算的数字；图表需要经过数值核对（A）后才算可信。
"""
from __future__ import annotations

import math
import re
from typing import Any

from service.pipeline.chart_reconcile import extract_render_series

_TIME_PATTERNS = [
    re.compile(r"^\d{4}$"),
    re.compile(r"^\d{4}[-/年]\d{1,2}([月/-]\d{1,2}日?)?$"),
    re.compile(r"^\d{1,2}月$"),
    re.compile(r"^\d{1,2}日$"),
    re.compile(r"^第?[一二三四1-4]季度$"),
    re.compile(r"^第?\d+季度$"),
    re.compile(r"^周[一二三四五六日天]$"),
    re.compile(r"^星期[一二三四五六日天]$"),
    re.compile(r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)", re.IGNORECASE),
]
_INTERVAL_LIKE = re.compile(r"^[\[(（].+[\])）]$")


def _fmt(v: Any) -> str:
    """数值格式化：整数千分位，小数最多 2 位。"""
    if v is None:
        return "-"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if f != f:  # NaN
        return "-"
    if abs(f - round(f)) < 1e-9 and abs(f) < 1e15:
        return f"{int(round(f)):,}"
    s = f"{f:,.2f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def _pct(v: float) -> str:
    return f"{v:.1f}%"


def _is_time_like(labels: list[str]) -> bool:
    if len(labels) < 3:
        return False
    hit = sum(1 for x in labels if any(p.match(x or "") for p in _TIME_PATTERNS))
    return hit / len(labels) >= 0.8


def _is_interval_like(labels: list[str]) -> bool:
    hit = sum(1 for x in labels if _INTERVAL_LIKE.match(x or ""))
    return len(labels) >= 3 and hit / len(labels) >= 0.6


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3 or n != len(ys):
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / math.sqrt(sxx * syy)


def _iqr_outliers(ys: list[float]) -> int:
    if len(ys) < 8:
        return 0
    s = sorted(ys)
    n = len(s)

    def _q(p: float) -> float:
        idx = p * (n - 1)
        lo = int(idx)
        hi = min(lo + 1, n - 1)
        frac = idx - lo
        return s[lo] * (1 - frac) + s[hi] * frac

    q1, q3 = _q(0.25), _q(0.75)
    iqr = q3 - q1
    if iqr <= 0:
        return 0
    lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    return sum(1 for v in s if v < lo or v > hi)


def _trend_facts(points: list[tuple[str, float]], unit: str) -> list[str]:
    facts: list[str] = []
    first_x, first_y = points[0]
    last_x, last_y = points[-1]
    if first_y and abs(first_y) > 1e-12:
        change = (last_y - first_y) / abs(first_y) * 100
        arrow = "升至" if last_y >= first_y else "降至"
        facts.append(f"整体从 {_fmt(first_y)} {arrow} {_fmt(last_y)}（{change:+.1f}%）")
    if len(points) >= 3:
        pmax = max(points, key=lambda t: t[1])
        pmin = min(points, key=lambda t: t[1])
        if pmax[0]:
            facts.append(f"峰值出现在 {pmax[0]}（{_fmt(pmax[1])}{unit}）")
        if pmin[0] and pmin[0] != pmax[0]:
            facts.append(f"最低点在 {pmin[0]}（{_fmt(pmin[1])}{unit}）")
    return facts


def _comparison_facts(points: list[tuple[str, float]], unit: str) -> list[str]:
    facts: list[str] = []
    values = [y for _x, y in points if y is not None]
    if not values:
        return facts
    if len(points) >= 2:
        top = max(points, key=lambda t: t[1])
        bot = min(points, key=lambda t: t[1])
        if top[0]:
            facts.append(f"「{top[0]}」最高（{_fmt(top[1])}{unit}）")
        if bot[0] and bot[0] != top[0] and bot[1]:
            facts.append(f"「{bot[0]}」最低（{_fmt(bot[1])}{unit}），约为最高值的 "
                         f"{abs(bot[1]) / abs(top[1]) * 100:.0f}%")
    non_neg = [y for y in values if y >= 0]
    if len(points) >= 4 and non_neg and sum(non_neg) > 0:
        top3 = sorted(points, key=lambda t: -t[1])[:3]
        share = sum(y for _x, y in top3 if y > 0) / sum(non_neg) * 100
        if share >= 50:
            names = "、".join(x for x, _ in top3 if x)
            facts.append(f"前 3 名（{names}）合计占 {share:.0f}%")
    return facts


def _composition_facts(points: list[tuple[str, float]]) -> list[str]:
    facts: list[str] = []
    total = sum(y for _x, y in points if y is not None and y > 0)
    if not total or len(points) < 2:
        return facts
    ranked = sorted(points, key=lambda t: -t[1])
    top = ranked[0]
    if top[1] > 0 and top[0]:
        facts.append(f"「{top[0]}」占比最高（{top[1] / total * 100:.1f}%）")
    if len(ranked) >= 3:
        share = sum(y for _x, y in ranked[:3] if y > 0) / total * 100
        facts.append(f"前 3 项合计占 {share:.0f}%")
    return facts


def _distribution_facts(points: list[tuple[str, float]]) -> list[str]:
    ys = [y for _x, y in points if y is not None]
    if not ys:
        return []
    facts: list[str] = []
    ys_sorted = sorted(ys)
    med = ys_sorted[len(ys_sorted) // 2] if len(ys_sorted) % 2 else (
        (ys_sorted[len(ys_sorted) // 2 - 1] + ys_sorted[len(ys_sorted) // 2]) / 2
    )
    mean = sum(ys) / len(ys)
    facts.append(f"中位数 {_fmt(med)}，均值 {_fmt(mean)}")
    outliers = _iqr_outliers(ys)
    if outliers:
        facts.append(f"含 {outliers} 个四分位距外的离群区间")
    facts.append(f"范围 {_fmt(ys_sorted[0])} ~ {_fmt(ys_sorted[-1])}")
    return facts


def _relationship_facts(points: list[tuple[str, float]]) -> list[str]:
    pairs = []
    for x, y in points:
        nx = _to_num(x)
        if nx is not None:
            pairs.append((nx, y))
    r = _pearson([a for a, _ in pairs], [b for _, b in pairs])
    if r is None:
        return []
    strength = ("强" if abs(r) >= 0.8 else "中等" if abs(r) >= 0.5
                else "弱" if abs(r) >= 0.3 else "几乎无")
    direction = "正" if r >= 0 else "负"
    return [f"两指标相关系数 r={r:+.2f}，{strength}{direction}相关"]


def _to_num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def insight_facts(options: dict | None, df: Any = None,
                  reconcile: dict | None = None) -> dict | None:
    """从渲染数据生成事实性要点。

    Args:
        options: pyecharts options
        df: 注入数据帧（当前未直接使用，保留给后续口径级洞察）
        reconcile: 同一次渲染的核对结果（用于确定主系列契约，可省略）

    Returns:
        {"kind": "trend|comparison|composition|distribution|relationship",
         "facts": [...]}，无可用点或无事实时返回 None。
    """
    del df  # 预留：后续按 contract 从 df 取口径级事实
    rendered = [s for s in extract_render_series(options) if s["supported"]]
    if not rendered:
        return None
    series_pts: list[tuple[str, list[tuple[str, float]]]] = []
    for s in rendered:
        pts: list[tuple[str, float]] = []
        for p in s["points"]:
            yv = _to_num(p[1])
            if yv is not None:
                pts.append((str(p[0]) if p[0] is not None else "", yv))
        if len(pts) >= 2:
            series_pts.append((s["name"], pts))
    if not series_pts:
        return None

    types = [s["type"].lower() for s in rendered if s["type"]]
    primary_name, points = max(series_pts, key=lambda t: len(t[1]))
    labels = [x for x, _ in points]

    if any(t in ("pie", "funnel") for t in types):
        kind = "composition"
    elif any(t in ("scatter", "effectScatter") for t in types):
        kind = "relationship"
    elif _is_interval_like(labels) or "histogram" in " ".join(types):
        kind = "distribution"
    elif any(t in ("line", "area") for t in types):
        kind = "trend" if _is_time_like(labels) else "comparison"
    else:
        kind = "comparison"

    unit = ""
    if isinstance(reconcile, dict):
        contract = reconcile.get("contract") or {}
        if isinstance(contract.get("scale"), (int, float)) and contract["scale"]:
            unit = f"，按 ×{contract['scale']:g} 换算"

    if kind == "trend":
        facts = _trend_facts(points, unit)
    elif kind == "composition":
        facts = _composition_facts(points)
    elif kind == "distribution":
        facts = _distribution_facts(points)
    elif kind == "relationship":
        facts = _relationship_facts(points)
    else:
        facts = _comparison_facts(points, unit)

    # 多系列：补充全场最高点
    if len(series_pts) >= 2 and kind in ("trend", "comparison"):
        best = None
        for sname, pts in series_pts:
            for x, y in pts:
                if best is None or y > best[2]:
                    best = (sname, x, y)
        if best and best[0] != primary_name and best[1]:
            facts.append(f"「{best[0]}」在 {best[1]} 达到全场最高（{_fmt(best[2])}）")

    facts = [f for f in facts if f][:4]
    if not facts:
        return None
    return {"kind": kind, "facts": facts}
