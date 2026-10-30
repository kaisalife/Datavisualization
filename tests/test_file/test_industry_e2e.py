"""行业场景端到端回归（真实模型）——P0 五个行业技能 + P1 零售促销 / 薪酬分布 / 日负荷 / 组合。

默认测试集排除 needs_llm；显式运行：

    .venv/Scripts/python.exe -m pytest tests/test_file/test_industry_e2e.py \
        -o addopts="" -m "needs_llm and integration" -q -s

用例按 docs/行业场景扩展规划.md §4.1 设计（业务系统原始导出 + 业务话术 +
业务验收），基准数字见各 fixture 的 README.md。

验收口径（业务结果优先，不数 HTML token）：

- 帕累托：Bar 合计 102、降序、11 类目；累计占比终点 ≈100；双轴 + 80% 线；
- KPI：Gauge 96.0% 完成率；
- SPC：X-MR 控制限、3 个超限点；
- 时段热力：7×12 矩阵、周六 10 时空 bucket 不补 0、visualMap 存在；
- 转化漏斗：5 环节业务顺序、原始人数、`sort_="none"`、`max_` 不小于 120000；
- 零售促销：Line/Area + markArea 两段促销窗口，区间字符串与 x 轴类目逐字对齐；
- 薪酬分布：Boxplot + 120 个观测散点，散点类目与箱线图一致，保留 60,000 等离群值；
- 日负荷：7 条日曲线 ×24 小时，峰谷 markArea 与 x 轴类目对齐，缺失小时不补 0；
- 金融组合：10 箱收益分布、-5.55% 最大回撤 Area、4×4 相关性 HeatMap（对角线 1）；
- 区域地图：Map/china、地名清洗成短名（广东 在，广东省 不在）、
  海外订单过滤不臆造、visualMap 量程按数据、HTML 无 CDN 残留（地图 JS 内联）；
- 层级旭日：Sunburst 嵌套树（部门→科目）、父级不带 value、行政部培训费 0 剔除、
  radius 中心空心、研发部人力 480.0 数值保真；
- 关键词词云：WordCloud、0 频词（系统故障）过滤、退款慢 456 保真、
  sizeRange 按量级缩放、echarts-wordcloud 插件内联无 CDN 残留。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

# 先导入 service（规避 service ↔ agent 循环导入），再导入 pyecharts 工具
from service.data_ingestion import DataSource, ingest
from service.pipeline.agent_pipeline import run_agent_pipeline

pytestmark = [pytest.mark.needs_llm, pytest.mark.integration]

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "industry" / "pareto_quality" / "defect_log.csv"
USER_PROMPT = "帮我分析这两周SMT产线的不良集中在哪些项目，做一个主次因素排列图"


def _opts_dict(node):
    """pyecharts BasicOpts / dict 统一成 dict。"""
    if isinstance(node, dict):
        return node
    raw = getattr(node, "opts", None)
    return raw if isinstance(raw, dict) else {}


async def test_pareto_defect_analysis_end_to_end(real_agent, tmp_path: Path, monkeypatch):
    profile = await ingest(
        DataSource(kind="file", path=str(FIXTURE), name="SMT不良判定记录")
    )
    model_ = SimpleNamespace(
        user_prompt=USER_PROMPT,
        file_paths=[str(FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表:\n" + "\n".join(logs[-10:])

    pareto_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() in {"bar", "line"}
    ]
    assert pareto_charts, "帕累托应是 Bar 形态: " + "\n".join(logs[-10:])

    # ---------- 业务验收：重放 success 代码，读 chart.options ----------
    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"

    # 沙箱化重放环境：产物临时落 tmp，不污染项目根（注入头按 env 决定 render 路径）
    monkeypatch.setenv("CHART_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("CHART_OUTPUT_NAME", "pareto_replay.html")

    ns: dict = {"__name__": "pareto_e2e", "__file__": str(code_files[0])}
    code_text = code_files[0].read_text(encoding="utf-8")
    exec(compile(code_text, str(code_files[0]), "exec"), ns)
    chart_obj = ns.get("chart") or next(
        (
            v
            for v in ns.values()
            if hasattr(v, "options") and hasattr(v, "render") and not hasattr(v, "__path__")
        ),
        None,
    )
    assert chart_obj is not None, "成功代码应构造 chart 对象"
    opts = chart_obj.options

    series = [node for node in opts.get("series", []) if _opts_dict(node)]
    bar_series = next((s for s in series if str(_opts_dict(s).get("type")) == "bar"), None)
    assert bar_series is not None, [
        (_opts_dict(s).get("type"), _opts_dict(s).get("name")) for s in series
    ]

    # 1) 聚合口径：数量合计 = 102（README 基准），顺序降序
    bar_values = []
    for item in bar_series.get("data", []):
        if isinstance(item, (int, float)):
            bar_values.append(float(item))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            bar_values.append(float(item[-1]))
    assert len(bar_values) == 11, bar_values
    assert sum(bar_values) == pytest.approx(102), sum(bar_values)
    assert bar_values == sorted(bar_values, reverse=True), bar_values

    # 2) 占比 series 与双轴
    line_series = next(
        (s for s in series
         if str(_opts_dict(s).get("type")) == "line"
         and "占比" in str(_opts_dict(s).get("name") or "")),
        next((s for s in series if str(_opts_dict(s).get("type")) == "line"), None),
    )
    assert line_series is not None, "缺累计占比系列"
    cum_values = [
        float(item[-1]) if isinstance(item, (list, tuple)) and len(item) >= 2 else float(item)
        for item in line_series.get("data", [])
    ]
    assert cum_values == sorted(cum_values), cum_values
    assert cum_values[-1] == pytest.approx(100, abs=0.5), cum_values[-3:]

    y_axes = opts.get("yAxis")
    y_list = y_axes if isinstance(y_axes, list) else [y_axes]
    assert len([a for a in y_list if a]) >= 2, f"应有双轴: {y_axes}"

    # 3) 80% 参考线
    ml = _opts_dict(line_series).get("markLine") or {}
    ml_data = ml.get("data") or []

    def _ml_text(d):
        raw = _opts_dict(d) or getattr(d, "opts", None)
        if not raw:
            return ""
        return " ".join(str(v) for v in raw.values() if v not in (None, ""))

    assert ml_data and any(
        "80" in _ml_text(d) for d in ml_data
    ), str([sorted(getattr(d, "opts", {}).keys()) if hasattr(d, "opts") else d for d in ml_data])[:200]

    # 4) 类目保真：同义类目不合并
    x_axis = opts.get("xAxis")
    x_node = (x_axis[0] if isinstance(x_axis, list) else x_axis) or {}
    x_data = x_node.get("data") or []
    assert x_data and len(x_data) == 11, x_data
    assert "划伤" in x_data and "表面划伤" in x_data, x_data


# ---------------------------------------------------------------------------
# KPI 仪表盘场景
# ---------------------------------------------------------------------------

GAUGE_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "gauge_kpi" / "wind_kpi_log.csv"
)
GAUGE_PROMPT = "3 号机组这个月发电量完成情况怎么样，有没有达标"


def _series_nodes(opts: dict) -> list[dict]:
    return [node for node in opts.get("series", []) if _opts_dict(node)]


def _series_values(series: dict) -> list[float]:
    values = []
    for item in series.get("data", []):
        if isinstance(item, bool):
            continue
        if isinstance(item, (int, float)):
            values.append(float(item))
        elif isinstance(item, (list, tuple)) and len(item) >= 2 and item[-1] is not None:
            values.append(float(item[-1]))
        elif isinstance(item, dict) and isinstance(item.get("value"), (int, float)):
            values.append(float(item["value"]))
    return values


def _replay_chart_options(code_files: list[Path], tmp_path: Path, tag: str) -> list[dict]:
    """重放所有 success 代码，返回每个可执行代码产出的 chart.options。"""
    options: list[dict] = []
    for index, code_file in enumerate(code_files):
        os.environ["CHART_OUTPUT_DIR"] = str(tmp_path)
        os.environ["CHART_OUTPUT_NAME"] = f"{tag}_{index}.html"
        ns: dict = {"__name__": f"{tag}_{index}", "__file__": str(code_file)}
        code_text = code_file.read_text(encoding="utf-8")
        exec(compile(code_text, str(code_file), "exec"), ns)
        chart_obj = ns.get("chart") or next(
            (
                value
                for value in ns.values()
                if hasattr(value, "options") and hasattr(value, "render")
                and not hasattr(value, "__path__")
            ),
            None,
        )
        if chart_obj is not None:
            options.append(chart_obj.options)
    return options


async def test_gauge_kpi_snapshot_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(GAUGE_FIXTURE), name="风电场月度考核")
    )
    model_ = SimpleNamespace(
        user_prompt=GAUGE_PROMPT,
        file_paths=[str(GAUGE_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表:\n" + "\n".join(logs[-10:])

    gauge_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() == "gauge"
    ]
    assert gauge_charts, "单机组达标语义应选 Gauge: " + "\n".join(logs[-10:])

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"
    all_options = _replay_chart_options(code_files, tmp_path, "gauge_replay")

    gauge = next(
        (
            series_node
            for opts in all_options
            for series_node in _series_nodes(opts)
            if str(_opts_dict(series_node).get("type")) == "gauge"
        ),
        None,
    )
    assert gauge is not None, "成功代码里没有 gauge series"

    values = _series_values(gauge)
    # 业务基准：1824 / 1900 = 96.0%，允许 1 位小数以内的生成差异
    assert any(abs(value - 96.0) <= 0.6 for value in values), values
    assert float(gauge.get("max") or 0) >= 100

    detail = _opts_dict(gauge.get("detail")) or {}
    assert "%" in str(detail.get("formatter") or ""), detail


# ---------------------------------------------------------------------------
# SPC 过程稳定性场景
# ---------------------------------------------------------------------------

SPC_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "spc_stability" / "coating_thickness.csv"
)
SPC_PROMPT = "涂布一线的极片面密度这一个月稳不稳定？有没有超出控制限的点，帮我做个控制图看看"


async def test_spc_control_chart_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(SPC_FIXTURE), name="极片涂布面密度")
    )
    model_ = SimpleNamespace(
        user_prompt=SPC_PROMPT,
        file_paths=[str(SPC_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表:\n" + "\n".join(logs[-10:])

    line_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() in {"line", "area"}
    ]
    assert line_charts, "SPC 应是 Line 形态: " + "\n".join(logs[-10:])

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    all_options = _replay_chart_options(code_files, tmp_path, "spc_replay")

    line_pair = next(
        (
            (opts, series_node)
            for opts in all_options
            for series_node in _series_nodes(opts)
            if str(_opts_dict(series_node).get("type")) == "line"
        ),
        None,
    )
    assert line_pair is not None, "成功代码里没有 line series"
    line_options, line_series = line_pair

    series_dict = _opts_dict(line_series)
    # 1) 三条控制限（CL / UCL / LCL），数值与 README 基准一致（±0.06）
    marklines = _opts_dict(series_dict.get("markLine")) or {}
    mark_values = []
    for item in marklines.get("data") or []:
        raw = _opts_dict(item)
        value = raw.get("yAxis", raw.get("y"))
        if isinstance(value, (int, float)):
            mark_values.append(float(value))
    assert len(mark_values) >= 3, mark_values
    assert any(abs(v - 20.0403) <= 0.06 for v in mark_values), mark_values  # CL
    assert any(abs(v - 20.1705) <= 0.06 for v in mark_values), mark_values  # UCL
    assert any(abs(v - 19.9102) <= 0.06 for v in mark_values), mark_values  # LCL

    # 2) 超限点用 markPoint 标出（至少 2 个，数据里实际 3 个）
    markpoints = _opts_dict(series_dict.get("markPoint")) or {}
    point_items = [item for item in (markpoints.get("data") or []) if _opts_dict(item)]
    assert len(point_items) >= 2, len(point_items)
    coords = [_opts_dict(item).get("coord") for item in point_items]
    assert all(isinstance(coord, (list, tuple)) and len(coord) == 2 for coord in coords), coords

    # 3) 缺失值不插值：29 个有效观测（时间轴 29 或 30 个类目）
    values = _series_values(series_dict)
    assert len(values) == 29, len(values)

    x_axis = line_options.get("xAxis")
    x_node = (x_axis[0] if isinstance(x_axis, list) else x_axis) or {}
    x_data = x_node.get("data") or []
    assert 29 <= len(x_data) <= 30, x_data


# ---------------------------------------------------------------------------
# 时段×星期热力矩阵场景
# ---------------------------------------------------------------------------

HEATMAP_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "temporal_heatmap" / "traffic_week_hour.csv"
)
HEATMAP_PROMPT = "工作日和周末的客流高峰在哪些时段？想看看时段热力分布"


def _heatmap_points(series: dict) -> list[tuple[int, int, object]]:
    points: list[tuple[int, int, object]] = []
    for item in series.get("data") or []:
        if isinstance(item, dict):
            item = item.get("value")
        if isinstance(item, (list, tuple)) and len(item) >= 3:
            points.append((int(item[0]), int(item[1]), item[2]))
    return points


async def test_temporal_heatmap_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(HEATMAP_FIXTURE), name="人民广场站客流")
    )
    model_ = SimpleNamespace(
        user_prompt=HEATMAP_PROMPT,
        file_paths=[str(HEATMAP_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表:\n" + "\n".join(logs[-10:])

    heatmap_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() == "heatmap"
    ]
    assert heatmap_charts, "时段×星期语义应选 Heatmap: " + "\n".join(logs[-10:])

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"
    all_options = _replay_chart_options(code_files, tmp_path, "heatmap_replay")

    pair = next(
        (
            (opts, series_node)
            for opts in all_options
            for series_node in _series_nodes(opts)
            if str(_opts_dict(series_node).get("type")) == "heatmap"
        ),
        None,
    )
    assert pair is not None, "成功代码里没有 heatmap series"
    heatmap_options, heatmap_series = pair

    # 1) 二维矩阵：一个轴 7 个星期、另一个轴 12 个时段（轴向允许转置，业务等价）
    x_axis = heatmap_options.get("xAxis")
    x_node = (x_axis[0] if isinstance(x_axis, list) else x_axis) or {}
    x_data = [str(v) for v in (x_node.get("data") or [])]
    y_axis = heatmap_options.get("yAxis")
    y_node = (y_axis[0] if isinstance(y_axis, list) else y_axis) or {}
    y_data = [str(v) for v in (y_node.get("data") or [])]
    week_axis = next((a for a in (x_data, y_data) if len(a) == 7), None)
    hour_axis = next((a for a in (x_data, y_data) if len(a) == 12), None)
    assert week_axis is not None and hour_axis is not None, (x_data, y_data)
    assert week_axis == ["周一", "周二", "周三", "周四", "周五", "周六", "周日"], week_axis
    assert all(a.endswith("时") for a in hour_axis), hour_axis

    # 2) 空 bucket 不补 0：84 个星期×时段组合只渲染出 80~84 个点。
    #    缺失 bucket 的合法表现是"点缺失"（<84）或显式 None；补 0 凑成满阵才算失败
    points = _heatmap_points(_opts_dict(heatmap_series))
    none_points = [p for p in points if p[2] is None]
    assert 80 <= len(points) <= 84, len(points)
    assert len(points) < 84 or none_points, "空 bucket 应保留缺失（少点或 None），不要补 0"

    # 3) visualMap 必须存在且量程来自数据
    visual = heatmap_options.get("visualMap")
    visual_node = _opts_dict(visual[0] if isinstance(visual, list) else visual) or {}
    assert visual_node, visual
    assert float(visual_node.get("max") or 0) > 0, visual_node


# ---------------------------------------------------------------------------
# 转化漏斗场景
# ---------------------------------------------------------------------------

FUNNEL_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "funnel_conversion" / "signup_funnel.csv"
)
FUNNEL_PROMPT = "帮我分析从访问到支付的转化情况，看看每个环节流失了多少"


async def test_funnel_conversion_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(FUNNEL_FIXTURE), name="注册转化环节")
    )
    model_ = SimpleNamespace(
        user_prompt=FUNNEL_PROMPT,
        file_paths=[str(FUNNEL_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表:\n" + "\n".join(logs[-10:])

    funnel_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() == "funnel"
    ]
    assert funnel_charts, "转化/环节语义应选 Funnel: " + "\n".join(logs[-10:])

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"
    all_options = _replay_chart_options(code_files, tmp_path, "funnel_replay")

    funnel = next(
        (
            series_node
            for opts in all_options
            for series_node in _series_nodes(opts)
            if str(_opts_dict(series_node).get("type")) == "funnel"
        ),
        None,
    )
    assert funnel is not None, "成功代码里没有 funnel series"
    funnel_dict = _opts_dict(funnel)

    # 1) 业务顺序与原始人数（不能按值重排、不能换成百分比）
    data = []
    for item in funnel_dict.get("data") or []:
        raw = _opts_dict(item)
        data.append((str(raw.get("name") or ""), float(raw.get("value") or 0)))
    assert [name for name, _ in data] == ["访问", "注册", "激活", "下单", "支付"], data
    assert [value for _, value in data] == [120000.0, 48000.0, 21600.0, 6480.0, 4860.0], data

    # 2) 显式保持顺序 + 原始计数满量程
    assert str(funnel_dict.get("sort") or "") == "none", funnel_dict.get("sort")
    assert float(funnel_dict.get("max") or 0) >= 120000, funnel_dict.get("max")


# ---------------------------------------------------------------------------
# 零售促销期场景
# ---------------------------------------------------------------------------

RETAIL_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "retail_promotion" / "daily_sales.csv"
)
RETAIL_PROMPT = "帮我看看618大促期间销售额的变化，把活动期在图上标出来"


def _markarea_ranges(series: dict) -> list[tuple[str, str]]:
    """从 markArea 取出 (起, 止) 类目字符串，用于校验与 x 轴逐字对齐。"""
    markarea = _opts_dict(series.get("markArea")) or {}
    ranges: list[tuple[str, str]] = []
    for item in markarea.get("data") or []:
        raw = item.opts if hasattr(item, "opts") else item
        if not isinstance(raw, list) or len(raw) < 2:
            continue
        start = (raw[0] or {}).get("xAxis")
        end = (raw[1] or {}).get("xAxis")
        if start is not None and end is not None:
            ranges.append((str(start), str(end)))
    return ranges


async def test_retail_promotion_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(RETAIL_FIXTURE), name="618大促日销售")
    )
    model_ = SimpleNamespace(
        user_prompt=RETAIL_PROMPT,
        file_paths=[str(RETAIL_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表\n" + "\n".join(logs[-10:])

    line_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() in {"line", "area"}
    ]
    assert line_charts, "促销期日销售应出 Line/Area: " + "\n".join(logs[-10:])

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"
    all_options = _replay_chart_options(code_files, tmp_path, "retail_promo_replay")

    pair = next(
        (
            (opts, series_node)
            for opts in all_options
            for series_node in _series_nodes(opts)
            if str(_opts_dict(series_node).get("type")) in {"line", "area"}
            and _markarea_ranges(_opts_dict(series_node))
        ),
        None,
    )
    assert pair is not None, "成功代码里没有带 markArea 的 Line/Area series"
    chart_options, series_node = pair
    ranges = _markarea_ranges(_opts_dict(series_node))

    # 1) 两段促销窗口（6/1-6/3、6/16-6/18），不能把整月涂成活动期
    assert len(ranges) >= 2, ranges

    # 2) markArea 起止必须出现在 x 轴类目里（同格式、同补零）
    x_axis = chart_options.get("xAxis")
    x_node = (x_axis[0] if isinstance(x_axis, list) else x_axis) or {}
    x_data = [str(value) for value in (x_node.get("data") or [])]
    assert len(x_data) >= 30, x_data
    for start, end in ranges:
        assert start in x_data, (start, x_data[:5], x_data[-5:])
        assert end in x_data, (end, x_data[:5], x_data[-5:])


# ---------------------------------------------------------------------------
# HR 薪酬分布场景
# ---------------------------------------------------------------------------

HR_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "hr_compensation" / "employee_salary.csv"
)
HR_PROMPT = "帮我看看各部门的月薪分布和异常值，重点看中位数和波动"


def _scatter_categories(series: dict) -> list[str]:
    categories: list[str] = []
    for item in series.get("data") or []:
        raw = _opts_dict(item) if isinstance(item, dict) else item
        if isinstance(raw, (list, tuple)) and len(raw) >= 2:
            categories.append(str(raw[0]))
        elif isinstance(raw, dict):
            value = raw.get("value")
            if isinstance(value, (list, tuple)) and value:
                categories.append(str(value[0]))
    return categories


def _scatter_values(series: dict) -> list[float]:
    values: list[float] = []
    for item in series.get("data") or []:
        raw = _opts_dict(item) if isinstance(item, dict) else item
        if isinstance(raw, (list, tuple)) and len(raw) >= 2:
            values.append(float(raw[-1]))
        elif isinstance(raw, dict):
            value = raw.get("value")
            if isinstance(value, (list, tuple)) and len(value) >= 2:
                values.append(float(value[-1]))
    return values


async def test_hr_compensation_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(HR_FIXTURE), name="员工薪酬明细")
    )
    model_ = SimpleNamespace(
        user_prompt=HR_PROMPT,
        file_paths=[str(HR_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表\n" + "\n".join(logs[-10:])

    box_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() == "boxplot"
    ]
    assert box_charts, "薪酬分布语义应出 Boxplot: " + "\n".join(logs[-10:])

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"
    all_options = _replay_chart_options(code_files, tmp_path, "hr_comp_replay")

    pair = next(
        (
            (opts, series_node)
            for opts in all_options
            for series_node in _series_nodes(opts)
            if str(_opts_dict(series_node).get("type")) == "boxplot"
        ),
        None,
    )
    assert pair is not None, "成功代码里没有 boxplot series"
    chart_options, box_series = pair
    box_dict = _opts_dict(box_series)
    box_data = [
        item for item in (box_dict.get("data") or [])
        if isinstance(item, (list, tuple)) and len(item) >= 5
    ]
    assert len(box_data) == 4, box_data
    maxes = sorted(float(item[-1]) for item in box_data)
    assert max(maxes) >= 50000, maxes
    assert min(maxes) >= 15000, maxes

    scatter = next(
        (
            series_node
            for series_node in _series_nodes(chart_options)
            if str(_opts_dict(series_node).get("type")) == "scatter"
        ),
        None,
    )
    assert scatter is not None, "箱线图应叠加员工观测散点"
    scatter_dict = _opts_dict(scatter)
    categories = _scatter_categories(scatter_dict)
    assert len(categories) == 120, len(categories)
    assert set(categories) == {"研发", "销售", "市场", "职能"}, set(categories)
    values = _scatter_values(scatter_dict)
    assert 60000.0 in values and 48000.0 in values and 30000.0 in values, values[:5]

    x_axis = chart_options.get("xAxis")
    x_axes = x_axis if isinstance(x_axis, list) else [x_axis]
    x_node = _opts_dict(x_axes[0]) or {}
    x_data = [str(value) for value in (x_node.get("data") or [])]
    assert set(x_data) == {"研发", "销售", "市场", "职能"}, x_data

    # 重放代码不经过 polish 的坐标轴合并；散点自己的 x 轴也必须与箱线图同组
    scatter_axis_index = int(scatter_dict.get("xAxisIndex") or 0)
    assert 0 <= scatter_axis_index < len(x_axes)
    scatter_axis = _opts_dict(x_axes[scatter_axis_index]) or {}
    scatter_x_data = [str(value) for value in (scatter_axis.get("data") or [])]
    assert set(scatter_x_data) == {"研发", "销售", "市场", "职能"}, scatter_x_data


# ---------------------------------------------------------------------------
# 能源日负荷曲线场景
# ---------------------------------------------------------------------------

ENERGY_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "energy_load_profile" / "hourly_load.csv"
)
ENERGY_PROMPT = "帮我看看这7天的日负荷曲线，标出高峰和低谷时段"


def _energy_hour(label: object) -> int | None:
    digits = "".join(ch for ch in str(label) if ch.isdigit())
    if not digits:
        return None
    return int(digits[:2]) if len(digits) >= 2 else int(digits)


async def test_energy_load_profile_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(ENERGY_FIXTURE), name="园区变压器负荷")
    )
    model_ = SimpleNamespace(
        user_prompt=ENERGY_PROMPT,
        file_paths=[str(ENERGY_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表\n" + "\n".join(logs[-10:])

    line_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() in {"line", "area"}
    ]
    assert line_charts, "日负荷曲线应出 Line/Area: " + "\n".join(logs[-10:])

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"
    all_options = _replay_chart_options(code_files, tmp_path, "energy_replay")

    candidate = None
    for opts in all_options:
        line_series = [
            node for node in _series_nodes(opts)
            if str(_opts_dict(node).get("type")) in {"line", "area"}
        ]
        x_axis = opts.get("xAxis")
        x_node = (x_axis[0] if isinstance(x_axis, list) else x_axis) or {}
        x_data = [str(value) for value in (x_node.get("data") or [])]
        if len(line_series) >= 7 and len(x_data) == 24:
            candidate = (opts, line_series, x_data)
            break
    assert candidate is not None, "未找到 7 条日曲线 × 24 小时的 Line 图"

    opts, line_series, x_data = candidate
    # 类目可以是 0时/00/00:00，只要 24 个且顺序正确
    assert [_energy_hour(value) for value in x_data] == list(range(24)), x_data
    assert all("温度" not in str(_opts_dict(node).get("name") or "") for node in line_series)

    ranges = _markarea_ranges(_opts_dict(line_series[0]))
    assert len(ranges) >= 2, ranges
    for start, end in ranges:
        assert start in x_data, (start, x_data)
        assert end in x_data, (end, x_data)
    flat_hours = [
        _energy_hour(value) for pair in ranges for value in pair
    ]
    assert any(hour is not None and 17 <= hour <= 18 for hour in flat_hours), flat_hours
    assert any(hour is not None and 0 <= hour <= 2 for hour in flat_hours), flat_hours


# ---------------------------------------------------------------------------
# 金融组合收益 / 回撤 / 相关性场景
# ---------------------------------------------------------------------------

FINANCE_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "finance_portfolio" / "portfolio_nav.csv"
)
FINANCE_PROMPT = "帮我分析这个组合的收益分布、最大回撤和资产相关性，看看风险收益特征"


def _heatmap_points(series: dict) -> list[tuple[int, int, float]]:
    points: list[tuple[int, int, float]] = []
    for item in series.get("data") or []:
        raw = _opts_dict(item) if isinstance(item, dict) else item
        if isinstance(raw, (list, tuple)) and len(raw) >= 3:
            points.append((int(raw[0]), int(raw[1]), float(raw[2])))
    return points


async def test_finance_portfolio_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(FINANCE_FIXTURE), name="组合净值")
    )
    model_ = SimpleNamespace(
        user_prompt=FINANCE_PROMPT,
        file_paths=[str(FINANCE_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表\n" + "\n".join(logs[-10:])

    chart_types = {
        str((chart.get("plan") or {}).get("chart_type", "")).lower()
        for chart in result["successful_charts"]
    }
    assert "histogram" in chart_types, chart_types
    assert "heatmap" in chart_types, chart_types
    assert chart_types & {"area", "line"}, chart_types

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"
    all_options = _replay_chart_options(code_files, tmp_path, "finance_replay")

    # 1) 收益分布：Bar 频数合计 = 129（129 个日收益）
    hist_pair = None
    for opts in all_options:
        for series_node in _series_nodes(opts):
            series_dict = _opts_dict(series_node)
            if str(series_dict.get("type")) != "bar":
                continue
            values = _series_values(series_dict)
            if 5 <= len(values) <= 12 and abs(sum(values) - 129) <= 3:
                hist_pair = (opts, series_dict)
                break
        if hist_pair:
            break
    assert hist_pair is not None, "未找到频数合计约 129 的收益分布 Bar"
    hist_opts, hist_series = hist_pair
    x_axis = hist_opts.get("xAxis")
    x_node = (x_axis[0] if isinstance(x_axis, list) else x_axis) or {}
    hist_labels = [str(value) for value in (x_node.get("data") or [])]
    assert any("%" in value for value in hist_labels), hist_labels

    # 2) 回撤：Line/Area 数值 <=0，最低点约 -5.55%
    drawdown_series = None
    for opts in all_options:
        for series_node in _series_nodes(opts):
            series_dict = _opts_dict(series_node)
            if str(series_dict.get("type")) not in {"line", "area"}:
                continue
            values = _series_values(series_dict)
            if len(values) >= 100 and min(values) <= -3 and max(values) <= 0.5:
                drawdown_series = values
                break
        if drawdown_series:
            break
    assert drawdown_series is not None, "未找到回撤曲线"
    assert min(drawdown_series) == pytest.approx(-5.55, abs=0.2)

    # 3) 相关性 Heatmap：4×4，对角线 1，沪深300-中证500 ≈0.81
    heat_pair = None
    for opts in all_options:
        for series_node in _series_nodes(opts):
            series_dict = _opts_dict(series_node)
            if str(series_dict.get("type")) == "heatmap":
                points = _heatmap_points(series_dict)
                if len(points) >= 9:
                    heat_pair = (opts, series_dict, points)
                    break
        if heat_pair:
            break
    assert heat_pair is not None, "未找到相关性 Heatmap"
    heat_opts, heat_series, points = heat_pair
    x_axis = heat_opts.get("xAxis")
    x_node = (x_axis[0] if isinstance(x_axis, list) else x_axis) or {}
    assets = [str(value) for value in (x_node.get("data") or [])]
    assert len(assets) == 4, assets
    assert len(points) == 16, points
    matrix = {(x, y): value for x, y, value in points}
    assert all(abs(matrix.get((i, i), 0) - 1.0) <= 0.01 for i in range(4))
    if "沪深300" in assets and "中证500" in assets:
        i, j = assets.index("沪深300"), assets.index("中证500")
        assert matrix.get((i, j), 0) == pytest.approx(0.81, abs=0.03)

    # 4) 相关性 Heatmap 的 visualMap 是 -1~1（下限为负）
    visual = heat_opts.get("visualMap")
    visual_node = _opts_dict(visual[0] if isinstance(visual, list) else visual) or {}
    assert float(visual_node.get("min") or 0) <= -0.9, visual_node
    assert float(visual_node.get("max") or 0) >= 0.9, visual_node


# ---------------------------------------------------------------------------
# 省级区域分布图（中国地图）场景
# ---------------------------------------------------------------------------

MAP_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "china_map" / "各省销售.csv"
)
MAP_PROMPT = "画一张中国地图，展示各省份销售额分布"


def _map_series_data(series: dict) -> list[dict]:
    """map series 的数据项（pyecharts Map 输出 {"name": ..., "value": ...}）。"""
    return [item for item in (series.get("data") or []) if isinstance(item, dict)]


async def test_china_region_map_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(MAP_FIXTURE), name="各省销售")
    )
    model_ = SimpleNamespace(
        user_prompt=MAP_PROMPT,
        file_paths=[str(MAP_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表\n" + "\n".join(logs[-10:])

    map_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() == "map"
    ]
    assert map_charts, "点名'中国地图'应选 Map 类型: " + "\n".join(logs[-10:])

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"
    all_options = _replay_chart_options(code_files, tmp_path, "china_map_replay")

    map_series = next(
        (
            _opts_dict(node)
            for opts in all_options
            for node in _series_nodes(opts)
            if str(_opts_dict(node).get("type")) == "map"
        ),
        None,
    )
    assert map_series is not None, "成功代码里没有 map series"

    # 1) maptype 是 china（pyecharts Map.add 第 3 参数 → series.map）
    assert str(map_series.get("map")) == "china", map_series.get("map")

    # 2) 地名清洗成短名：广东省 不在，广东 在；海外订单（非省级行）被过滤不臆造
    data = _map_series_data(map_series)
    names = [str(item.get("name") or "") for item in data]
    assert names, "map series 无数据"
    assert not any(
        name.endswith(("省", "市", "自治区", "特别行政区")) for name in names
    ), f"存在未清洗的行政后缀地名: {names[:5]}"
    assert "广东" in names and "西藏" in names
    assert "海外订单" not in names

    # 3) 数值保真：广东 1850.6 / 西藏 60.2（README 基准）
    values = {str(item.get("name")): item.get("value") for item in data}
    assert float(values["广东"]) == pytest.approx(1850.6, abs=0.01)
    assert float(values["西藏"]) == pytest.approx(60.2, abs=0.01)

    # 4) visualMap 量程按数据范围（非写死 0-100）
    visual_map = all_options[0].get("visualMap") if all_options else None
    visual_map = (visual_map[0] if isinstance(visual_map, list) else visual_map) or {}
    vm_min, vm_max = visual_map.get("min"), visual_map.get("max")
    assert vm_min is not None and vm_max is not None, "Map 必须显式设置 visualMap 量程"
    assert float(vm_max) >= 1850.0 and float(vm_min) <= 100.0

    # 5) 产物自包含：无 CDN 残留（地图 JS 已内联），含 registerMap 数据
    for chart in map_charts:
        html = Path(chart["chart_path"]).read_text(encoding="utf-8")
        assert "assets.pyecharts.org" not in html, "地图产物不应依赖 CDN"
        assert "registerMap" in html


# ---------------------------------------------------------------------------
# 层级构成旭日图（部门 × 费用科目）场景
# ---------------------------------------------------------------------------

SUNBURST_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "hierarchy_sunburst" / "部门预算.csv"
)
SUNBURST_PROMPT = "用旭日图展示各部门的费用构成"


def _sunburst_children(series: dict, parent_name: str) -> list[dict]:
    """取 sunburst 树里指定父级节点的 children（{"name","value"} 列表）。"""
    for node in series.get("data") or []:
        if isinstance(node, dict) and str(node.get("name")) == parent_name:
            return [c for c in (node.get("children") or []) if isinstance(c, dict)]
    return []


async def test_hierarchy_sunburst_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(SUNBURST_FIXTURE), name="部门预算")
    )
    model_ = SimpleNamespace(
        user_prompt=SUNBURST_PROMPT,
        file_paths=[str(SUNBURST_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表\n" + "\n".join(logs[-10:])

    sunburst_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() == "sunburst"
    ]
    assert sunburst_charts, "点名'旭日图'应选 Sunburst 类型: " + "\n".join(logs[-10:])

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"
    all_options = _replay_chart_options(code_files, tmp_path, "sunburst_replay")

    sunburst_series = next(
        (
            _opts_dict(node)
            for opts in all_options
            for node in _series_nodes(opts)
            if str(_opts_dict(node).get("type")) == "sunburst"
        ),
        None,
    )
    assert sunburst_series is not None, "成功代码里没有 sunburst series"

    # 1) radius 双层留中心空心（两级可读）
    radius = sunburst_series.get("radius")
    assert isinstance(radius, (list, tuple)) and len(radius) == 2, radius

    # 2) 树结构：5 个部门父级节点，父级只带 name+children
    data = [node for node in (sunburst_series.get("data") or []) if isinstance(node, dict)]
    names = {str(node.get("name")) for node in data}
    assert {"研发部", "市场部", "销售部", "售后部", "行政部"} <= names, names
    for node in data:
        assert "children" in node and node.get("children"), node
        assert "value" not in node, f"父级节点不应带 value: {node.get('name')}"

    # 3) 数值保真：研发部人力成本 480.0（README 基准）
    rd_children = {c["name"]: float(c["value"]) for c in _sunburst_children(sunburst_series, "研发部")}
    assert rd_children.get("人力成本") == pytest.approx(480.0, abs=0.01)

    # 4) 0 值剔除：行政部只有 3 个子级，培训费不出现
    admin_children = {c["name"] for c in _sunburst_children(sunburst_series, "行政部")}
    assert admin_children == {"人力成本", "设备采购", "差旅费"}, admin_children

    # 5) 全树无 0/负值
    for node in data:
        for child in node.get("children") or []:
            assert float(child.get("value") or 0) > 0, child


# ---------------------------------------------------------------------------
# 关键词词云（客服工单关键词）场景
# ---------------------------------------------------------------------------

WORDCLOUD_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures" / "industry" / "keyword_wordcloud" / "工单关键词.csv"
)
WORDCLOUD_PROMPT = "用词云展示这批工单的高频关键词"


async def test_keyword_wordcloud_end_to_end(real_agent, tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(WORDCLOUD_FIXTURE), name="工单关键词")
    )
    model_ = SimpleNamespace(
        user_prompt=WORDCLOUD_PROMPT,
        file_paths=[str(WORDCLOUD_FIXTURE)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )

    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=18
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], "未产出任何图表\n" + "\n".join(logs[-10:])

    wc_charts = [
        chart for chart in result["successful_charts"]
        if str((chart.get("plan") or {}).get("chart_type", "")).lower() == "wordcloud"
    ]
    assert wc_charts, "点名'词云'应选 WordCloud 类型: " + "\n".join(logs[-10:])

    code_files = sorted(tmp_path.glob("**/code/*success*.py"))
    assert code_files, f"没有 success 代码: {logs[-10:]}"
    all_options = _replay_chart_options(code_files, tmp_path, "wordcloud_replay")

    wc_series = next(
        (
            _opts_dict(node)
            for opts in all_options
            for node in _series_nodes(opts)
            if str(_opts_dict(node).get("type")) == "wordCloud"
        ),
        None,
    )
    assert wc_series is not None, "成功代码里没有 wordCloud series"

    # 1) 字号量程：上界 72，下界按量级缩放且不低于 12
    size_range = [float(v) for v in (wc_series.get("sizeRange") or [])]
    assert len(size_range) == 2 and size_range[1] == 72.0, size_range
    assert 12.0 <= size_range[0] < 72.0, size_range

    # 2) 数据：0 频词被过滤，数值保真，全部 > 0
    items = wc_series.get("data") or []
    freq = {}
    for item in items:
        if isinstance(item, dict):
            freq[str(item.get("name"))] = float(item.get("value") or 0)
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            freq[str(item[0])] = float(item[1] or 0)
    assert freq, "词云无数据"
    assert "系统故障" not in freq, "0 频词必须被过滤"
    assert freq.get("退款慢") == pytest.approx(456.0, abs=0.01)
    assert freq.get("说明书不清") == pytest.approx(8.0, abs=0.01)
    assert all(v > 0 for v in freq.values())

    # 3) 产物自包含：echarts 与 wordcloud 插件都内联，无 CDN 残留
    for chart in wc_charts:
        html = Path(chart["chart_path"]).read_text(encoding="utf-8")
        assert "assets.pyecharts.org" not in html, "词云产物不应依赖 CDN"
