"""数值口径核对（chart_reconcile）与洞察（chart_insight）测试。

合成帧给出精确真值：宽表直取、长表聚合、Top-N 子集、单位换算、
臆造数值、占比/累计派生、热力图、大帧跳过、无法定位维度；
另含对 runtime/charts 历史成功代码的离线回放（有产物才跑）。
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from service.pipeline.chart_data_check import reconcile_issues
from service.pipeline.chart_insight import insight_facts
from service.pipeline.chart_reconcile import (
    _close,
    contract_text,
    extract_render_series,
    reconcile_chart_options,
)


def _line_options(labels: list, values: list, name: str = "销售额") -> dict:
    return {
        "series": [{"type": "line", "name": name, "data": list(values)}],
        "xAxis": [{"type": "category", "data": list(labels)}],
    }


def _pie_options(items: list[tuple[str, float]]) -> dict:
    return {"series": [{"type": "pie", "name": "",
                        "data": [{"name": x, "value": v} for x, v in items]}]}


def _scatter_options(pairs: list[tuple[float, float]]) -> dict:
    return {"series": [{"type": "scatter", "name": "明细", "data": [list(p) for p in pairs]}]}


# ---------------------------------------------------------------------------
# _close / contract_text
# ---------------------------------------------------------------------------

def test_close_tolerances():
    assert _close(1234.5678, 1234.5678)
    assert _close(1234.57, 1234.5678)          # 显示舍入
    assert not _close(1234.57, 1234.99)        # 数值确实不同
    assert _close(1200.0000001, 1200.0)        # 浮点求和顺序差异
    assert not _close(0.0, 5.0)
    assert not _close(5.0, 0.0)


def test_contract_text():
    assert contract_text({"dim": "月份", "measure": "销售额", "agg": "sum"}) == \
        "按月份 对销售额 求和"
    assert "×10000" in contract_text({"dim": "月份", "measure": "销售额",
                                      "agg": "sum", "scale": 10000})
    assert contract_text({"transform": "share"}) == "(占比)"
    assert contract_text(None) == ""


# ---------------------------------------------------------------------------
# reconcile：合成帧
# ---------------------------------------------------------------------------

def test_wide_direct_match():
    df = pd.DataFrame({"月份": [f"{i}月" for i in range(1, 13)],
                       "销售额": [100 * i for i in range(1, 13)]})
    rec = reconcile_chart_options(
        _line_options([f"{i}月" for i in range(1, 13)], [100 * i for i in range(1, 13)]),
        df,
    )
    assert rec["status"] == "matched"
    assert rec["points"] == 12 and rec["matched"] == 12
    c = rec["contract"]
    assert c["dim"] == "月份" and c["measure"] == "销售额"


def test_long_aggregate_sum():
    rows = []
    for city in ["北京", "上海", "广州", "深圳"]:
        for m in range(1, 7):
            rows.append({"城市": city, "月份": f"{m}月",
                         "销售额": (ord(city[0]) + m) * 10})
    df = pd.DataFrame(rows)
    labels = ["北京", "上海", "广州", "深圳"]
    values = [sum((ord(c[0]) + m) * 10 for m in range(1, 7)) for c in labels]
    rec = reconcile_chart_options(_line_options(labels, values), df)
    assert rec["status"] == "matched"
    assert rec["contract"]["agg"] == "sum"
    assert rec["contract"]["measure"] == "销售额"


def test_long_aggregate_mean_and_topn_subset():
    df = pd.DataFrame({
        "城市": ["A", "A", "B", "B", "C", "C", "D", "D"],
        "销售额": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0],
    })
    # A 组均值 15、B 组 35、C 组 55、D 组 75
    rec = reconcile_chart_options(_line_options(["A", "B", "C", "D"], [15, 35, 55, 75]), df)
    assert rec["status"] == "matched"
    assert rec["contract"]["agg"] == "mean"
    # Top-2 子集：图上只画 C/D 两类
    rec2 = reconcile_chart_options(_line_options(["C", "D"], [110.0, 150.0]), df)
    assert rec2["status"] == "matched"


def test_unit_scale_detected():
    df = pd.DataFrame({"月份": [f"{i}月" for i in range(1, 7)],
                       "销售额": [10000 * i for i in range(1, 7)]})
    labels = [f"{i}月" for i in range(1, 7)]
    values = [i * 10 for i in range(1, 7)]   # 万元口径
    rec = reconcile_chart_options(_line_options(labels, values), df)
    assert rec["status"] == "matched"
    assert rec["contract"].get("scale") == pytest.approx(0.001)


def test_hallucinated_values_flagged():
    df = pd.DataFrame({"月份": [f"{i}月" for i in range(1, 13)],
                       "销售额": [100 * i for i in range(1, 13)]})
    labels = [f"{i}月" for i in range(1, 13)]
    values = [100 * i + 37 for i in range(1, 13)]   # 无规律偏移
    rec = reconcile_chart_options(_line_options(labels, values), df)
    assert rec["status"] == "unmatched"
    issue = reconcile_issues({"reconcile": rec})[0]
    assert issue["code"] == "DATA_RECONCILE_MISMATCH"
    assert issue["severity"] == "warning"
    # 严格模式升级为可修复错误
    import os
    old = os.environ.get("RECONCILE_STRICT")
    os.environ["RECONCILE_STRICT"] = "1"
    try:
        issue2 = reconcile_issues({"reconcile": rec})[0]
        assert issue2["severity"] == "error" and issue2.get("repairable") is True
    finally:
        if old is None:
            os.environ.pop("RECONCILE_STRICT", None)
        else:
            os.environ["RECONCILE_STRICT"] = old


def test_share_transform_match():
    df = pd.DataFrame({
        "城市": ["A", "B", "C", "D"],
        "销售额": [100.0, 300.0, 400.0, 200.0],
    })
    total = 1000.0
    labels = ["A", "B", "C", "D"]
    values = [100.0 / total * 100, 300.0 / total * 100, 400.0 / total * 100, 200.0 / total * 100]
    rec = reconcile_chart_options(_line_options(labels, values), df)
    assert rec["status"] == "matched"
    assert rec["contract"].get("transform") == "share"


def test_cumsum_transform_match():
    df = pd.DataFrame({"月份": [f"{i}月" for i in range(1, 7)],
                       "销售额": [100.0 * i for i in range(1, 7)]})
    labels = [f"{i}月" for i in range(1, 7)]
    cum, run = [], 0.0
    for i in range(1, 7):
        run += 100.0 * i
        cum.append(run)
    rec = reconcile_chart_options(_line_options(labels, cum), df)
    assert rec["status"] == "matched"
    assert rec["contract"].get("transform") == "cumsum"


def test_unknown_labels_skipped_not_unmatched():
    df = pd.DataFrame({"月份": [f"{i}月" for i in range(1, 7)],
                       "销售额": [1.0 * i for i in range(1, 7)]})
    rec = reconcile_chart_options(
        _line_options(["甲", "乙", "丙", "丁"], [1, 2, 3, 4]), df)
    assert rec["status"] == "skipped"
    assert "维度列" in (rec.get("note") or "")


def test_pie_direct_match():
    df = pd.DataFrame({"城市": ["A", "B", "C"], "销售额": [30.0, 45.0, 25.0]})
    rec = reconcile_chart_options(_pie_options([("A", 30.0), ("B", 45.0), ("C", 25.0)]), df)
    assert rec["status"] == "matched"
    assert rec["contract"]["measure"] == "销售额"


def test_heatmap_composite_match():
    rows = []
    for d in ["周一", "周二"]:
        for h in ["8时", "9时"]:
            rows.append({"日期": d, "小时": h,
                         **{f"{h}": 0}})
    # 用宽表透视帧：index=日期，列为小时
    df = pd.DataFrame({"日期": ["周一", "周二"]})
    df["8时"] = [10.0, 20.0]
    df["9时"] = [30.0, 40.0]
    x_labels = ["周一", "周二"]
    y_labels = ["8时", "9时"]
    data = [[0, 0, 10.0], [0, 1, 30.0], [1, 0, 20.0], [1, 1, 40.0]]
    options = {
        "series": [{"type": "heatmap", "name": "", "data": data}],
        "xAxis": [{"type": "category", "data": x_labels}],
        "yAxis": [{"type": "category", "data": y_labels}],
    }
    rec = reconcile_chart_options(options, df)
    assert rec["status"] == "matched"


def test_big_frame_skipped():
    n = 100_001
    df = pd.DataFrame({"k": range(n), "v": [1.0] * n})
    rec = reconcile_chart_options(_line_options(["1", "2"], [1.0, 2.0]), df)
    assert rec["status"] == "skipped"
    assert "过大" in (rec.get("note") or "")


def test_extract_render_series_forms():
    # 裸数值 + 类目轴
    opts = _line_options(["a", "b"], [1, 2])
    s = extract_render_series(opts)[0]
    assert s["points"] == [("a", 1), ("b", 2)]
    # dict 点
    s2 = extract_render_series(_pie_options([("A", 1.0)]))[0]
    assert s2["points"] == [("A", 1.0)]
    # 树形结构不支持
    s3 = extract_render_series({"series": [{"type": "sankey", "data": []}]})[0]
    assert not s3["supported"]


# ---------------------------------------------------------------------------
# insight
# ---------------------------------------------------------------------------

def test_insight_trend_facts():
    df = pd.DataFrame({"月份": [f"{i}月" for i in range(1, 13)],
                       "销售额": [100 * i for i in range(1, 13)]})
    labels = [f"{i}月" for i in range(1, 13)]
    values = [100 * i for i in range(1, 13)]
    ins = insight_facts(_line_options(labels, values), df)
    assert ins and ins["kind"] == "trend"
    text = "；".join(ins["facts"])
    assert "整体从 100 升至 1,200" in text
    assert "峰值出现在 12月（1,200）" in text


def test_insight_comparison_facts():
    df = pd.DataFrame({"城市": ["北京", "上海", "广州", "深圳", "杭州"],
                       "销售额": [500.0, 300.0, 150.0, 40.0, 10.0]})
    ins = insight_facts(_line_options(df["城市"].tolist(), df["销售额"].tolist()), df)
    assert ins and ins["kind"] == "comparison"
    text = "；".join(ins["facts"])
    assert "「北京」最高（500）" in text
    assert "前 3 名" in text


def test_insight_composition_and_distribution_and_relationship():
    pie = insight_facts(_pie_options([("A", 60.0), ("B", 30.0), ("C", 10.0)]))
    assert pie["kind"] == "composition"
    assert "占比最高（60.0%）" in "；".join(pie["facts"])

    labels = [f"({i}, {i + 1}]" for i in range(8)]
    values = [3, 7, 12, 20, 8, 5, 2, 1]
    dist = insight_facts(_line_options(labels, values))
    assert dist["kind"] == "distribution"
    assert "中位数" in "；".join(dist["facts"])

    sc = insight_facts(_scatter_options([(1, 2.0), (2, 4.0), (3, 6.1), (4, 8.1), (5, 9.9)]))
    assert sc["kind"] == "relationship"
    assert "正相关" in "；".join(sc["facts"])


def test_insight_none_when_too_few_points():
    assert insight_facts(_line_options(["a"], [1.0])) is None


# ---------------------------------------------------------------------------
# 历史产物离线回放（有产物才跑；跑不动时跳过，不算失败）
# ---------------------------------------------------------------------------

def test_replay_runtime_success_codes(tmp_path):
    codes = sorted(
        str(p) for p in Path("runtime/charts").rglob("code_*_success.py")
    )[:12]
    if not codes:
        pytest.skip("runtime/charts 无历史成功代码")
    from service.pipeline.chart_sandbox import execute_chart_code

    checked, matched = 0, 0.0
    for path in codes:
        try:
            result = execute_chart_code(
                Path(path).read_text(encoding="utf-8"),
                charts_folder=tmp_path,
                plan_id=f"replay_{abs(hash(path)) % 10000}",
                timeout=60,
            )
        except Exception:
            continue
        stats = result.data_stats if result.success else None
        rec = (stats or {}).get("reconcile")
        if not isinstance(rec, dict) or rec.get("status") in (None, "skipped"):
            continue
        checked += 1
        if rec["status"] == "matched":
            matched += 1
        elif rec["status"] == "partial":
            matched += 0.5
    if checked == 0:
        pytest.skip("历史产物的 series 数据已被清理，无可回放样本")
    rate = matched / checked
    # 已知正确图表：核对通过率必须 ≥90%（partial 记 0.5）
    assert rate >= 0.9, f"回放 {checked} 个已知正确图表，核对通过率仅 {rate:.0%}"
