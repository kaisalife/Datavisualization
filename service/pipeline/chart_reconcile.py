"""数值口径核对（Reconcile）。

在沙箱渲染钩子里，把 ``chart.options`` 中的每个数据系列与注入的 ``df``
（plan 引用的 series，含 ``run_view`` 派生系列）逐点比对，并反推口径契约。
输出并入 ``__CHART_DATA_STATS__`` 的 ``"reconcile"`` 键；父进程
（``chart_data_check.reconcile_issues``）默认按警告处理，
``RECONCILE_STRICT=1`` 时升级为可修复错误。

核对只针对图上出现的点：Top-N、筛选子集、单指标挑选都不会误报；
无法定位维度/度量时输出 ``skipped``（不能核对 ≠ 核对不通过）。

本模块在父进程仅使用 ``contract_text`` 等纯函数；pandas 惰性导入。
"""
from __future__ import annotations

import os
import time
from typing import Any

try:
    import pandas as pd
except ImportError:  # pragma: no cover - 父进程无 pandas 时只用纯函数
    pd = None

_MAX_RECONCILE_ROWS = 100_000      # 超过则整体 skipped，避免拖慢沙箱
_MAX_DIM_CANDIDATES = 4
_MAX_MEASURE_CANDIDATES = 8
_MAX_UNIQUE_FOR_COVERAGE = 5000
_MATCHED_RATE = 0.99
_PARTIAL_RATE = 0.60
_UNMATCHED_RATE = 0.60             # 低于此且已定位口径 → unmatched

_AGG_TEXT = {
    "sum": "求和", "mean": "平均", "min": "最小",
    "max": "最大", "count": "计数", "nunique": "去重计数",
}
_TRANSFORM_TEXT = {"cumsum": "累计", "pct_change": "环比", "share": "占比"}


def _budget_seconds() -> float:
    try:
        return max(0.05, float(os.environ.get("RECONCILE_BUDGET_MS", "300")) / 1000.0)
    except (TypeError, ValueError):
        return 0.3


def _norm_label(v: Any) -> str:
    """把 df 值/轴标签归一成可比较的字符串（1200.0 与 1200 与 "1200" 视为同值）。"""
    if v is None:
        return ""
    if isinstance(v, float):
        if v != v:  # NaN
            return ""
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    if isinstance(v, int):
        return str(v)
    s = str(v).strip()
    if not s:
        return ""
    try:
        f = float(s.replace(",", ""))
    except (TypeError, ValueError):
        return s
    if f.is_integer() and abs(f) < 1e15:
        return str(int(f))
    return s


def _num(v: Any) -> float | None:
    """安全转数值；NaN / 布尔 / 不可解析返回 None。"""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        f = float(v)
    else:
        try:
            f = float(str(v).replace(",", ""))
        except (TypeError, ValueError):
            return None
    if f != f:  # NaN
        return None
    return f


def _decimals(y: float) -> int:
    if float(y).is_integer():
        return 0
    s = repr(float(y))
    if "e" in s or "E" in s:
        return 6
    frac = s.split(".")[1] if "." in s else ""
    return min(len(frac.rstrip("0")), 12) or 0


def _close(y: float, e: float) -> bool:
    """渲染值与期望值是否一致：精确 / 相对误差 / 显示舍入三档。"""
    if y == e:
        return True
    if e == 0 or y == 0:
        return False
    diff = abs(y - e)
    if diff <= 1e-6 * abs(e):
        return True
    dec = _decimals(y)
    if dec < 6:
        try:
            if round(e, dec) == y:
                return True
        except (OverflowError, ValueError):
            pass
        # 显示舍入且相对误差极小（浮点求和顺序差异）
        if diff <= 0.51 * (10 ** -dec) and diff <= 1e-4 * abs(e):
            return True
    return False


def contract_text(contract: dict | None) -> str:
    """把口径契约转成一句可读中文，如“按 月份 对 销售额 求和”。"""
    if not isinstance(contract, dict):
        return ""
    parts = []
    dim = str(contract.get("dim") or "")
    measure = str(contract.get("measure") or "")
    agg = _AGG_TEXT.get(str(contract.get("agg") or ""))
    transform = _TRANSFORM_TEXT.get(str(contract.get("transform") or ""))
    scale = contract.get("scale")
    if dim:
        parts.append(f"按{dim}")
    if measure:
        parts.append(f"对{measure}")
    if agg:
        parts.append(agg)
    if transform:
        parts.append(f"({transform})")
    text = " ".join(parts) if parts else ""
    if text and isinstance(scale, (int, float)) and scale not in (1, 1.0):
        text += f"·×{scale:g}"
    return text


# ---------------------------------------------------------------------------
# 渲染数据点提取
# ---------------------------------------------------------------------------

_TREE_LIKE = {
    "sankey", "graph", "tree", "treemap", "sunburst", "wordCloud",
    "themeRiver", "boxplot", "candlestick", "parallel",
}


def extract_render_series(options: dict | None) -> list[dict]:
    """从 pyecharts options 提取每个系列的渲染点。

    Returns:
        [{"name", "type", "points": [(x, y)], "supported": bool, "reason": str}]
        x 为原始轴值（热力图为 "x\\x1fy" 复合键），y 为原始值（可能非数值）。
    """
    options = options if isinstance(options, dict) else {}
    series = options.get("series")
    if isinstance(series, dict):
        series = [series]
    if not isinstance(series, list):
        series = []

    def _axis_labels(axis: Any) -> list[str]:
        if isinstance(axis, dict):
            axis = [axis]
        if isinstance(axis, list) and axis and isinstance(axis[0], dict):
            data = axis[0].get("data")
            if isinstance(data, list):
                return [_norm_label(x) for x in data]
        return []

    x_labels = _axis_labels(options.get("xAxis"))
    y_labels = _axis_labels(options.get("yAxis"))

    out: list[dict] = []
    for node in series:
        if not isinstance(node, dict):
            continue
        stype = str(node.get("type") or "")
        name = str(node.get("name") or "")
        data = node.get("data")
        points: list[tuple[Any, Any]] = []
        supported, reason = True, ""
        if stype in _TREE_LIKE:
            supported, reason = False, f"{stype} 结构暂不支持数值核对"
        elif isinstance(data, list):
            for p in data:
                if isinstance(p, dict):
                    v = p.get("value", p.get("y"))
                    lbl = p.get("name")
                    if lbl is None and isinstance(v, list) and len(v) >= 2:
                        lbl, v = v[0], v[1]
                    points.append((lbl, v))
                elif isinstance(p, (list, tuple)):
                    if len(p) == 2:
                        points.append((p[0], p[1]))
                    elif len(p) == 3 and stype == "heatmap" and x_labels and y_labels:
                        try:
                            xi, yi = int(p[0]), int(p[1])
                        except (TypeError, ValueError):
                            continue
                        if 0 <= xi < len(x_labels) and 0 <= yi < len(y_labels):
                            points.append((f"{x_labels[xi]}\x1f{y_labels[yi]}", p[2]))
                    else:
                        supported, reason = False, "数据点形态暂不支持核对"
                        break
                else:
                    # 裸数值：x 来自类目轴
                    if x_labels and len(points) < len(x_labels):
                        points.append((x_labels[len(points)], p))
                    else:
                        points.append((None, p))
        else:
            supported, reason = False, "无数据点"
        out.append({
            "name": name, "type": stype, "points": points,
            "supported": supported, "reason": reason,
        })
    return out


# ---------------------------------------------------------------------------
# 核对主体
# ---------------------------------------------------------------------------

def _label_coverage(labels: list[str], col: Any, df: Any) -> float:
    """x 标签在候选维度列中的覆盖率（只在唯一值上归一化，行级零成本）。"""
    try:
        uniq = pd.unique(df[col])
    except Exception:
        return 0.0
    if len(uniq) > _MAX_UNIQUE_FOR_COVERAGE:
        return 0.0
    values = {_norm_label(v) for v in uniq}
    lab = {x for x in labels if x}
    if not lab:
        return 0.0
    return len(lab & values) / len(lab)


def _agg_table(df: Any, dim_col: Any, measures: list[Any]) -> dict:
    """按维度列一次 groupby，产出 {(measure, agg): {norm_key: value}}。"""
    tables: dict = {}
    try:
        grouped = df.groupby(dim_col, sort=False, observed=True)
    except Exception:
        return tables
    for m in measures:
        try:
            tab = grouped[m].agg(["sum", "mean", "min", "max", "count"])
        except Exception:
            continue
        for agg_name in ("sum", "mean", "min", "max", "count"):
            tables[(m, agg_name)] = {
                _norm_label(k): v for k, v in tab[agg_name].items()
            }
        try:
            nun = grouped[m].nunique()
            tables[(m, "nunique")] = {_norm_label(k): v for k, v in nun.items()}
        except Exception:
            pass
    return tables


def _match_against(points: list[tuple[Any, float]], expected: dict) -> tuple[int, list[str]]:
    """渲染点与期望映射比对（键做归一化），返回 (matched, 差异样例)。"""
    matched = 0
    bad: list[str] = []
    for x, y in points:
        e = expected.get(_norm_label(x))
        if e is None:
            if len(bad) < 3:
                bad.append(f"{x}: 数据中无该类目")
            continue
        try:
            ev = float(e)
        except (TypeError, ValueError):
            if len(bad) < 3:
                bad.append(f"{x}: 期望值不可比")
            continue
        if _close(y, ev):
            matched += 1
        elif len(bad) < 3:
            bad.append(f"{x}: 图={y:g} 数据={ev:g}")
    return matched, bad


def _base_series(points, expected: dict):
    """按图上标签顺序取期望值，供派生变换使用；有缺失类目则放弃。"""
    ys, es = [], []
    for x, y in points:
        e = expected.get(_norm_label(x))
        if e is None:
            return None
        try:
            es.append(float(e))
        except (TypeError, ValueError):
            return None
        ys.append(y)
    return ys, es


def _try_transforms(points, expected: dict) -> tuple[float, dict | None, list[str]]:
    """在最佳基准序列上尝试累计/环比/占比派生，返回 (best_rate, contract, bad)。"""
    base = _base_series(points, expected)
    if base is None:
        return 0.0, None, []
    _ys, es = base
    total = sum(es)
    candidates: list[tuple[str, list[float]]] = []
    cum: list[float] = []
    run = 0.0
    for v in es:
        run += v
        cum.append(run)
    candidates.append(("cumsum", cum))
    pct = [None] + [((es[i] - es[i - 1]) / es[i - 1]) if es[i - 1] else None
                    for i in range(1, len(es))]
    if all(v is not None for v in pct):
        candidates.append(("pct_change", pct))
        candidates.append(("pct_change_x100", [v * 100 for v in pct]))
    if total:
        candidates.append(("share", [v / total for v in es]))
        candidates.append(("share_x100", [v / total * 100 for v in es]))
    best_rate, best_name, bad = 0.0, None, []
    for name, seq in candidates:
        exp_map = {_norm_label(x): seq[i] for i, (x, _y) in enumerate(points)}
        matched_n, bad_i = _match_against(points, exp_map)
        rate = matched_n / len(points) if points else 0.0
        if rate > best_rate:
            best_rate, best_name, bad = rate, name, bad_i
        if rate >= _MATCHED_RATE:
            break
    if best_name:
        transform = "pct_change" if best_name == "pct_change_x100" else (
            "share" if best_name == "share_x100" else best_name
        )
        return best_rate, {"transform": transform}, bad
    return 0.0, None, bad


def _scale_check(points, expected: dict) -> tuple[float, float | None]:
    """y/期望 为常数时判为单位换算，返回 (rate, scale)。"""
    ratios = []
    for x, y in points:
        e = expected.get(_norm_label(x))
        try:
            ev = float(e)
        except (TypeError, ValueError):
            return 0.0, None
        if not ev:
            return 0.0, None
        ratios.append(y / ev)
    if len(ratios) < 2:
        return 0.0, None
    r0 = ratios[0]
    if not r0:
        return 0.0, None
    hit = sum(1 for r in ratios if abs(r - r0) <= 1e-6 * max(1.0, abs(r0)))
    rate = hit / len(ratios)
    if rate >= 0.8 and abs(r0 - 1.0) > 1e-9:
        return rate, r0
    return 0.0, None


class _Budget:
    """核对时间预算（默认 300ms，RECONCILE_BUDGET_MS 可调）。"""

    def __init__(self) -> None:
        self.deadline = time.monotonic() + _budget_seconds()

    def left(self) -> bool:
        return time.monotonic() < self.deadline


def reconcile_chart_options(options: dict | None, df: Any) -> dict | None:
    """核对 chart.options 的数值与注入 df 的一致性，并反推口径契约。

    Returns:
        None（无 df 时调用方不写键）或
        {"status", "points", "matched", "contract", "series", "note"}。
    """
    if pd is None or df is None:
        return None
    if not isinstance(df, pd.DataFrame) or df.empty:
        return {"status": "skipped", "points": 0, "matched": 0,
                "contract": None, "series": [], "note": "无数据帧"}
    rows = len(df)
    if rows > _MAX_RECONCILE_ROWS:
        return {"status": "skipped", "points": 0, "matched": 0,
                "contract": None, "series": [],
                "note": f"数据帧过大（{rows} 行），未核对"}

    budget = _Budget()
    rendered = extract_render_series(options)
    cols = list(df.columns)
    numeric_cols: list[Any] = []
    for c in cols:
        try:
            if pd.api.types.is_numeric_dtype(df[c]):
                numeric_cols.append(c)
        except Exception:
            continue
        if len(numeric_cols) >= _MAX_MEASURE_CANDIDATES:
            break

    nun_cache: dict[Any, int] = {}

    def _nunique(c: Any) -> int:
        if c not in nun_cache:
            try:
                nun_cache[c] = int(df[c].nunique(dropna=True))
            except Exception:
                nun_cache[c] = -1
        return nun_cache[c]

    series_results: list[dict] = []
    for s in rendered:
        name = s["name"]
        if not s["supported"]:
            series_results.append({
                "name": name, "status": "skipped", "points": 0, "matched": 0,
                "contract": None, "note": s["reason"],
            })
            continue
        clean_points = []
        for x, y in s["points"]:
            yv = _num(y)
            if yv is not None and _norm_label(x):
                clean_points.append((x, yv))
        if not clean_points:
            series_results.append({
                "name": name, "status": "skipped", "points": 0,
                "matched": 0, "contract": None, "note": "无可核对的数值点",
            })
            continue
        labels = [_norm_label(x) for x, _ in clean_points]
        if any("\x1f" in x for x in labels):
            series_results.append(_reconcile_heatmap(clean_points, df, cols, budget))
            continue
        series_results.append(_reconcile_label_series(
            df, name, clean_points, labels, cols, numeric_cols, _nunique, budget,
        ))

    statuses = [s["status"] for s in series_results]
    if statuses and all(s == "skipped" for s in statuses):
        overall = "skipped"
        note = "；".join(sorted({s.get("note") or "" for s in series_results})[:2])
    elif any(s == "unmatched" for s in statuses):
        overall, note = "unmatched", ""
    elif any(s == "partial" for s in statuses):
        overall, note = "partial", ""
    else:
        overall, note = "matched", ""
    points_total = sum(s["points"] for s in series_results)
    matched_total = sum(s["matched"] for s in series_results)
    primary = max(
        (s for s in series_results if s["status"] in ("matched", "partial")),
        key=lambda s: s["points"], default=None,
    )
    return {
        "status": overall,
        "points": points_total,
        "matched": matched_total,
        "contract": (primary or {}).get("contract"),
        "series": series_results,
        "note": note,
    }


def _reconcile_label_series(df, name, points, labels, cols, numeric_cols,
                            nunique_fn, budget: _Budget) -> dict:
    """单个系列：维度定位 → 聚合搜索 → 派生 → 单位换算 → 判定。"""
    def _out(contract, matched, status, note, bad):
        return {
            "name": name, "status": status, "points": len(points),
            "matched": matched, "contract": contract, "note": note,
            "mismatch": bad,
        }

    if not budget.left():
        return _out(None, 0, "skipped", "核对预算耗尽", [])

    # 维度候选：标签覆盖率 ≥0.8，基数在合理区间（日期列几百也允许）
    cand_cols = cols[:60] if len(cols) > 60 else cols
    label_cap = max(1000, 4 * len(labels))
    dims: list[tuple[float, Any]] = []
    for c in cand_cols:
        nun = nunique_fn(c)
        if nun < 2 or nun > label_cap:
            continue
        cov = _label_coverage(labels, c, df)
        if cov >= 0.8:
            dims.append((cov, c))
        if not budget.left() or len(dims) >= _MAX_DIM_CANDIDATES:
            break
    dims.sort(key=lambda t: -t[0])
    dim_cols = [c for _cov, c in dims[:_MAX_DIM_CANDIDATES]]
    if not dim_cols:
        return _out(None, 0, "skipped", "未找到与横轴匹配的维度列", [])
    if not numeric_cols:
        return _out(None, 0, "skipped", "数据帧无数值列可核对", [])

    best = (-1.0, None, [])  # (rate, contract, bad)；-1 保证 0% 也记录契约
    for dc in dim_cols:
        if not budget.left():
            break
        tables = _agg_table(df, dc, numeric_cols)
        for (m, agg_name), expected in tables.items():
            matched_n, bad = _match_against(points, expected)
            rate = matched_n / len(points)
            if rate > best[0]:
                best = (rate, {"dim": str(dc), "measure": str(m), "agg": agg_name}, bad)
            if rate >= 1.0:
                break
        if best[0] >= 1.0:
            break

    rate, contract, bad = best
    transform_note = ""
    if contract and rate < _MATCHED_RATE and budget.left():
        tables = _agg_table(df, contract["dim"], [contract["measure"]])
        base_expected = tables.get((contract["measure"], contract["agg"]), {})
        if base_expected:
            t_rate, t_contract, t_bad = _try_transforms(points, base_expected)
            if t_rate > rate:
                rate, contract, bad = t_rate, {**contract, **(t_contract or {})}, t_bad
                transform_note = "（派生指标）"

    if rate < _MATCHED_RATE and contract and budget.left():
        tables = _agg_table(df, contract["dim"], [contract["measure"]])
        base_expected = tables.get((contract["measure"], contract["agg"]), {})
        if base_expected:
            s_rate, scale = _scale_check(points, base_expected)
            if s_rate >= 0.8 and scale:
                rate, contract, bad = s_rate, {**contract, "scale": scale}, []
                transform_note = "（单位换算）"

    matched_n = int(round(rate * len(points)))
    if rate >= _MATCHED_RATE:
        return _out(contract, matched_n, "matched", transform_note, [])
    if rate >= _PARTIAL_RATE:
        return _out(contract, matched_n, "partial", transform_note, bad)
    return _out(contract, matched_n, "unmatched", transform_note, bad)


def _reconcile_heatmap(points, df, cols, budget: _Budget) -> dict:
    """热力图：复合键 "x\\x1fy"，x 找维度列，y 轴类目是宽表列名。"""
    first_part = [x.split("\x1f")[0] for x, _ in points]
    second_part = sorted({x.split("\x1f")[1] for x, _ in points})
    y_cols = [c for c in cols if str(c) in set(second_part)][: _MAX_MEASURE_CANDIDATES]
    if not y_cols:
        return {"name": "", "status": "skipped", "points": len(points),
                "matched": 0, "contract": None, "note": "热力图列未在数据帧中找到"}
    dim = None
    for c in cols:
        if _label_coverage(first_part, c, df) >= 0.8:
            dim = c
            break
        if not budget.left():
            break
    if dim is None:
        return {"name": "", "status": "skipped", "points": len(points),
                "matched": 0, "contract": None, "note": "未找到热力图维度列"}
    # 期望矩阵：{y 列: {norm(x): value}}（透视帧中 (x, y列) 唯一）
    tables = _agg_table(df, dim, y_cols)
    matched = 0
    bad: list[str] = []
    for (x, y) in points:
        xa, ya = x.split("\x1f")
        expected = tables.get((ya, "sum"), {})
        e = expected.get(xa)
        try:
            ev = float(e) if e is not None else None
        except (TypeError, ValueError):
            ev = None
        if ev is not None and _close(y, ev):
            matched += 1
        elif len(bad) < 3:
            bad.append(f"{xa}/{ya}: 图={y:g} 数据={ev if ev is not None else 0:g}")
    rate = matched / len(points) if points else 0.0
    status = ("matched" if rate >= _MATCHED_RATE
              else "partial" if rate >= _PARTIAL_RATE else "unmatched")
    return {
        "name": "", "status": status, "points": len(points), "matched": matched,
        "contract": {"dim": str(dim), "measure": "（多列矩阵）", "agg": "sum"},
        "note": "", "mismatch": bad,
    }
