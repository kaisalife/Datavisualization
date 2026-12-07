"""图表视觉后处理回归（无需 LLM）。

覆盖：默认配色/标题/图例避让、柱宽、标签位置与自动隐藏、千分位、
饼图半径、长类目旋转、Grid 多图、显式配置保留、渲染链路。
"""
from __future__ import annotations

import copy
from pathlib import Path

import pytest
from pyecharts import options as opts
from pyecharts.charts import (
    Bar,
    Boxplot,
    Funnel,
    Gauge,
    Graph,
    Grid,
    Line,
    Pie,
    Radar,
    Sankey,
    Scatter,
    Sunburst,
    TreeMap,
    WordCloud,
)

from service.pipeline.chart_polish import PALETTE, polish_chart, polish_options
from service.pipeline.chart_sandbox import execute_chart_code
from service.pipeline.chart_theme import (
    CHART_TEMPLATES,
    DVS_PALETTE,
    TONE_DARK,
    TONE_LIGHT,
    get_template,
    template_from_config,
    tone_for,
)

pytestmark = pytest.mark.whitebox


# ---------- 主题常量层 ----------


def test_theme_palette_is_tableau10_unique():
    assert DVS_PALETTE == PALETTE  # polish 兼容导出同一来源
    assert len(DVS_PALETTE) == 10
    assert len(set(DVS_PALETTE)) == 10
    assert all(c.startswith("#") for c in DVS_PALETTE)


def test_theme_tones_are_complete_pairs():
    required = {
        "title", "subtitle", "legend_text", "axis_label", "axis_name",
        "data_label", "tooltip_text", "treemap_label",
        "treemap_label_border", "treemap_label_border_alt",
    }
    assert set(TONE_LIGHT) == required
    assert set(TONE_DARK) == required
    assert tone_for(False) is TONE_LIGHT and tone_for(True) is TONE_DARK


def test_dark_background_detection_switches_tone():
    from types import SimpleNamespace

    # set_dark_mode() 只改 backgroundColor、不改 theme 属性
    chart = (
        Bar()
        .add_xaxis(["北京", "上海", "广州"])
        .add_yaxis("销售额", [1200, 1500, 900])
    )
    chart.options["backgroundColor"] = "#100C2A"
    theme_like = SimpleNamespace(
        options=chart.options, width="900px", theme="", _datavis_polished=False
    )
    assert polish_chart(theme_like) is True
    assert _label(chart.options["series"][0])["color"] == TONE_DARK["data_label"]

    # 浅色背景不受影响
    light_chart = (
        Bar()
        .add_xaxis(["北京", "上海", "广州"])
        .add_yaxis("销售额", [1200, 1500, 900])
    )
    light_theme_like = SimpleNamespace(
        options=light_chart.options, width="900px", theme="", _datavis_polished=False
    )
    assert polish_chart(light_theme_like) is True
    assert _label(light_chart.options["series"][0])["color"] == TONE_LIGHT["data_label"]


def _dict(value):
    """把 pyecharts BasicOpts / dict 统一成 dict（测试辅助）。"""
    if isinstance(value, dict):
        return value
    raw = getattr(value, "opts", None)
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list) and raw and isinstance(raw[0], dict):
        return raw[0]
    return None


def _label(series):
    return _dict(series.get("label"))


def test_bar_defaults_are_polished():
    chart = (
        Bar()
        .add_xaxis(["北京", "上海", "广州", "深圳"])
        .add_yaxis("销售额", [1200, 1500, 900, 1100])
        .set_global_opts(
            title_opts=opts.TitleOpts(title="各城市销售额"),
            yaxis_opts=opts.AxisOpts(name="销售额（万元）"),
        )
    )
    polish_options(chart.options, width=900)

    series = chart.options["series"][0]
    assert chart.options["color"] == list(PALETTE)
    assert series["barMaxWidth"] == 42

    label = _label(series)
    assert label["show"] is True
    assert label["position"] == "top"
    assert label["color"] == "#334155"

    # 默认顶部居中的图例与标题会重叠，应被移到下方
    legend = chart.options["legend"][0]
    assert legend["bottom"] == "2%"
    assert legend["top"] is None

    grid = chart.options["grid"][0]
    assert grid["containLabel"] is True
    assert grid["top"] == "13%"  # 有标题、无顶部图例
    assert grid["bottom"] == "14%"

    tooltip = _dict(chart.options["tooltip"])
    assert tooltip["trigger"] == "axis"
    assert tooltip["axisPointer"]["type"] == "shadow"

    dumped = chart.dump_options()
    assert "toLocaleString" in dumped
    assert "#4E79A7" in dumped


def test_x_axis_name_is_centered_and_not_clipped():
    """x 轴名称不能贴着轴末端画，否则长名称会在右侧被裁掉。"""
    chart = (
        Bar()
        .add_xaxis(["北京", "上海", "广州", "深圳"])
        .add_yaxis("销售额", [1200, 1500, 900, 1100])
        .set_global_opts(
            title_opts=opts.TitleOpts(title="各城市销售额"),
            xaxis_opts=opts.AxisOpts(name="城市"),
            yaxis_opts=opts.AxisOpts(name="销售额（万元）"),
        )
    )
    polish_options(chart.options, width=900)

    x_axis = _dict(chart.options["xAxis"][0])
    assert x_axis["nameLocation"] == "middle"
    assert x_axis["nameGap"] >= 30
    assert chart.options["grid"][0]["bottom"] == "16%"


def test_rotated_x_labels_reserve_space_for_axis_name():
    """旋转标签 + 轴名时需要更大的底部边距和 nameGap。"""
    categories = [f"2023年第{i}季度" for i in range(1, 9)]
    chart = (
        Bar()
        .add_xaxis(categories)
        .add_yaxis("销售额", list(range(8)))
        .set_global_opts(xaxis_opts=opts.AxisOpts(name="季度"))
    )
    polish_options(chart.options, width=600)

    x_axis = _dict(chart.options["xAxis"][0])
    assert _dict(x_axis["axisLabel"])["rotate"] in (30, 45, 60)
    assert x_axis["nameLocation"] == "middle"
    assert x_axis["nameGap"] >= 60
    assert _pct(chart.options["grid"][0]["bottom"]) >= 20


def test_horizontal_bar_labels_are_on_the_right():
    chart = (
        Bar()
        .add_xaxis(["北京", "上海"])
        .add_yaxis("销售额", [1200, 1500])
        .reversal_axis()
        .set_global_opts(title_opts=opts.TitleOpts(title="城市销售"))
    )
    polish_options(chart.options, width=900)
    assert _label(chart.options["series"][0])["position"] == "right"


def test_line_value_axis_scales_to_data_range():
    chart = (
        Line()
        .add_xaxis(["00:00", "00:01", "00:02"])
        .add_yaxis("温度", [70.1, 70.3, 70.2])
        .set_global_opts(yaxis_opts=opts.AxisOpts(type_="value", name="温度（℃）"))
    )
    polish_options(chart.options, width=900)

    y_axis = _dict(chart.options["yAxis"][0])
    assert y_axis["scale"] is True


def test_bar_and_area_keep_zero_baseline():
    bar = (
        Bar()
        .add_xaxis(["A", "B"])
        .add_yaxis("销量", [10, 12])
        .set_global_opts(yaxis_opts=opts.AxisOpts(type_="value"))
    )
    polish_options(bar.options, width=900)
    assert _dict(bar.options["yAxis"][0]).get("scale") is not True

    area = (
        Line()
        .add_xaxis(["A", "B"])
        .add_yaxis("销量", [10, 12], areastyle_opts=opts.AreaStyleOpts(opacity=0.12))
        .set_global_opts(yaxis_opts=opts.AxisOpts(type_="value"))
    )
    polish_options(area.options, width=900)
    assert _dict(area.options["yAxis"][0]).get("scale") is not True


def test_mixed_area_fill_on_multi_line_is_removed():
    chart = (
        Line()
        .add_xaxis(["A", "B", "C"])
        .add_yaxis(
            "设备A", [70, 72, 74],
            areastyle_opts=opts.AreaStyleOpts(opacity=0.12),
        )
        .add_yaxis("设备B", [65, 66, 68])
        .set_global_opts(yaxis_opts=opts.AxisOpts(type_="value"))
    )
    polish_options(chart.options, width=900)

    first = _dict(chart.options["series"][0]).get("areaStyle") or {}
    second = _dict(chart.options["series"][1]).get("areaStyle") or {}
    assert _dict(first).get("opacity") == 0
    assert _dict(second).get("opacity", 0) == 0
    # 去掉填充后是纯折线，数值轴应贴合 65–74，而不是从 0 开始
    assert _dict(chart.options["yAxis"][0])["scale"] is True


def test_line_with_many_points_hides_symbols_and_labels():
    chart = Line().add_xaxis([str(i) for i in range(40)]).add_yaxis(
        "访问量", [i * 10 for i in range(40)]
    )
    polish_options(chart.options, width=900)

    series = chart.options["series"][0]
    assert series["showSymbol"] is False
    assert _label(series)["show"] is False


def test_flat_treemap_hides_breadcrumb_upper_label_and_legend():
    chart = (
        TreeMap()
        .add(
            "销售额（元）",
            [
                {"value": 980, "name": "北京"},
                {"value": 870, "name": "上海"},
                {"value": 760, "name": "广州"},
            ],
        )
        .set_global_opts(
            title_opts=opts.TitleOpts(
                title="各城市销售额构成",
                subtitle="矩形面积与销售额成正比",
            ),
            legend_opts=opts.LegendOpts(pos_bottom="2%"),
        )
    )
    polish_options(chart.options, width=900)

    series = chart.options["series"][0]
    assert series["top"] == "14%"
    assert series["bottom"] == "4%"
    assert _dict(series["breadcrumb"])["show"] is False
    assert _dict(series["upperLabel"])["show"] is False
    assert chart.options["legend"][0]["show"] is False

    label = _label(series)
    assert label["fontFamily"]
    assert label["color"] == "#1f2937"
    assert label["textBorderWidth"] == 2
    assert label["textBorderColor"].startswith("rgba(255")


def test_treemap_preserves_explicit_white_label_with_dark_outline():
    chart = TreeMap().add(
        "销售额",
        [{"value": 980, "name": "北京"}, {"value": 870, "name": "上海"}],
        label_opts=opts.LabelOpts(color="#fff"),
    )
    polish_options(chart.options, width=900)

    label = _label(chart.options["series"][0])
    assert label["color"] == "#fff"
    assert label["textBorderColor"].startswith("rgba(15")


def test_hierarchical_treemap_keeps_breadcrumb():
    chart = TreeMap().add(
        "文件大小",
        [
            {"value": 40, "name": "A"},
            {
                "value": 180,
                "name": "B",
                "children": [
                    {"value": 76, "name": "B-1"},
                    {"value": 104, "name": "B-2"},
                ],
            },
        ],
    )
    polish_options(chart.options, width=900)

    series = chart.options["series"][0]
    breadcrumb = _dict(series.get("breadcrumb"))
    assert breadcrumb is None or breadcrumb.get("show") is not False


def test_pie_uses_safe_radius_and_label_template():
    chart = (
        Pie()
        .add("", [("A", 30), ("B", 20), ("C", 50)])
        .set_global_opts(title_opts=opts.TitleOpts(title="销售额占比"))
    )
    polish_options(chart.options, width=900)

    series = chart.options["series"][0]
    assert series["radius"] == ["32%", "58%"]
    assert series["center"] == ["50%", "55%"]
    assert series["avoidLabelOverlap"] is True
    label = _label(series)
    assert label["position"] == "outside"
    assert label["formatter"] == "{b}: {d}%"


def test_pie_with_many_slices_hides_labels():
    chart = Pie().add("", [(str(i), i + 1) for i in range(20)])
    polish_options(chart.options, width=900)
    assert _label(chart.options["series"][0])["show"] is False


def test_long_category_labels_rotate():
    categories = [
        "北京市朝阳区",
        "上海市浦东新区",
        "广州市天河区",
        "深圳市南山区",
        "杭州市西湖区",
        "成都市高新区",
        "武汉市洪山区",
        "南京市鼓楼区",
    ]
    chart = Bar().add_xaxis(categories).add_yaxis("销售额", list(range(8)))
    polish_options(chart.options, width=600)

    label_opts = _dict(chart.options["xAxis"][0]["axisLabel"])
    assert label_opts["rotate"] in (30, 45, 60)
    assert label_opts.get("interval") == 0


def test_horizontal_long_category_labels_are_truncated_not_rotated():
    chart = (
        Bar()
        .add_xaxis(["北京市朝阳区某某街道", "上海市浦东新区某某街道"])
        .add_yaxis("销售额", [1, 2])
        .reversal_axis()
    )
    polish_options(chart.options, width=900)

    label_opts = _dict(chart.options["yAxis"][0]["axisLabel"])
    assert label_opts["width"] == 140
    assert label_opts["overflow"] == "truncate"
    assert label_opts.get("rotate") is None


def test_stacked_bars_put_labels_inside():
    chart = (
        Bar()
        .add_xaxis(["A", "B"])
        .add_yaxis("线上", [1, 2], stack="渠道", label_opts=opts.LabelOpts(is_show=True))
        .add_yaxis("线下", [2, 3], stack="渠道", label_opts=opts.LabelOpts(is_show=True))
    )
    polish_options(chart.options, width=900)
    assert [_label(series)["position"] for series in chart.options["series"]] == [
        "inside",
        "inside",
    ]


def test_explicit_user_style_is_preserved():
    chart = (
        Bar()
        .add_xaxis(["A", "B"])
        .add_yaxis(
            "销售额",
            [1, 2],
            label_opts=opts.LabelOpts(is_show=True, position="inside"),
        )
        .set_colors(["#111111"])
        .set_global_opts(
            title_opts=opts.TitleOpts(title="标题"),
            tooltip_opts=opts.TooltipOpts(trigger="item", formatter="{b}: {c}"),
        )
    )
    polish_options(chart.options, width=900)

    assert chart.options["color"] == ["#111111"]
    assert _label(chart.options["series"][0])["position"] == "inside"
    assert _dict(chart.options["tooltip"])["trigger"] == "item"


def test_legend_moves_only_when_it_would_overlap_title():
    short = (
        Bar()
        .add_xaxis(["A"])
        .add_yaxis("销售", [1])
        .set_global_opts(
            title_opts=opts.TitleOpts(title="销售"),
            legend_opts=opts.LegendOpts(pos_top="2%", pos_right="3%"),
        )
    )
    polish_options(short.options, width=900)
    assert short.options["legend"][0].get("bottom") is None

    long = (
        Bar()
        .add_xaxis(["A"])
        .add_yaxis("销售额", [1])
        .set_global_opts(
            title_opts=opts.TitleOpts(
                title="二〇二四年全国各城市销售额对比分析报告（含线上、线下、批发、零售全部渠道）"
            ),
            legend_opts=opts.LegendOpts(pos_top="2%", pos_right="3%"),
        )
    )
    polish_options(long.options, width=900)
    assert long.options["legend"][0]["bottom"] == "2%"


def test_grid_layout_is_not_forced_for_multi_chart():
    top = (
        Bar()
        .add_xaxis(["A", "B"])
        .add_yaxis("销售额", [1, 2])
        .set_global_opts(title_opts=opts.TitleOpts(title="图一", pos_top="2%"))
    )
    bottom = (
        Line()
        .add_xaxis(["A", "B"])
        .add_yaxis("访问量", [2, 3])
        .set_global_opts(title_opts=opts.TitleOpts(title="图二", pos_top="55%"))
    )
    grid = (
        Grid()
        .add(top, grid_opts=opts.GridOpts(pos_top="12%"))
        .add(bottom, grid_opts=opts.GridOpts(pos_top="60%"))
    )
    polish_options(grid.options, width=900)

    grids = [_dict(item) for item in grid.options["grid"]]
    assert [item["top"] for item in grids] == ["12%", "60%"]
    assert all(item["containLabel"] is True for item in grids)
    assert grid.options["legend"][0].get("bottom") is None


def test_overlay_grid_merges_duplicate_axes_and_legend():
    values = [98, 102, 97, 105, 110, 99, 101, 108]
    box = (
        Boxplot()
        .add_xaxis(["销售额"])
        .add_yaxis("销售额", Boxplot.prepare_data([[94, 97, 102, 108, 113]]))
    )
    scatter = (
        Scatter()
        .add_xaxis(["销售额"] * len(values))
        .add_yaxis("观测值", values)
    )
    grid_opts = opts.GridOpts(
        pos_top="12%", pos_bottom="18%", pos_left="8%", pos_right="5%"
    )
    chart = Grid().add(box, grid_opts=grid_opts).add(scatter, grid_opts=grid_opts)
    polish_options(chart.options, width=900)

    series = chart.options["series"]
    assert series[1]["xAxisIndex"] == 0
    assert series[1]["yAxisIndex"] == 0
    assert _dict(chart.options["xAxis"][1])["show"] is False
    assert _dict(chart.options["yAxis"][1])["show"] is False

    legends = [_dict(item) for item in chart.options["legend"]]
    assert legends[0]["show"] is True
    assert legends[0]["data"] == ["销售额", "观测值"]
    assert legends[1]["show"] is False


def test_boxplot_scatter_multi_category_pairs_keep_all_points():
    """多部门箱线图叠加散点时，散点必须保留 120 个 [部门, 月薪] 数据对。"""
    groups = ["研发", "销售", "市场", "职能"]
    box_values = [
        [8000, 12000, 18000, 25000, 60000],
        [7000, 9500, 14500, 21000, 48000],
        [6500, 8800, 12800, 17100, 20500],
        [6000, 8100, 10500, 16000, 30000],
    ]
    box = Boxplot().add_xaxis(groups).add_yaxis(
        "月薪", Boxplot.prepare_data(box_values), label_opts=opts.LabelOpts(is_show=False)
    )
    scatter_data = []
    for group in groups:
        scatter_data.extend([[group, 8000 + i * 500] for i in range(30)])
    scatter = Scatter().add_xaxis([]).add_yaxis(
        "员工月薪", scatter_data, label_opts=opts.LabelOpts(is_show=False)
    )
    scatter.options["xAxis"][0]["data"] = groups
    grid_opts = opts.GridOpts(
        pos_top="12%", pos_bottom="18%", pos_left="8%", pos_right="5%"
    )
    chart = Grid().add(box, grid_opts=grid_opts).add(scatter, grid_opts=grid_opts)
    polish_options(chart.options, width=900)

    series = chart.options["series"]
    assert series[0]["type"] == "boxplot"
    assert series[1]["type"] == "scatter"
    assert len(series[1]["data"]) == 120
    assert series[1]["data"][0][0] == "研发"
    assert series[1]["xAxisIndex"] == 0
    assert _dict(chart.options["xAxis"][0])["data"] == groups
    assert _dict(chart.options["xAxis"][1])["show"] is False


def test_non_overlay_grid_keeps_separate_axes():
    top = Bar().add_xaxis(["A", "B"]).add_yaxis("销售额", [1, 2])
    bottom = Line().add_xaxis(["A", "B"]).add_yaxis("访问量", [2, 3])
    chart = (
        Grid()
        .add(top, grid_opts=opts.GridOpts(pos_top="12%", pos_bottom="55%"))
        .add(bottom, grid_opts=opts.GridOpts(pos_top="58%", pos_bottom="12%"))
    )
    polish_options(chart.options, width=900)

    assert chart.options["series"][1]["xAxisIndex"] == 1
    assert chart.options["series"][1]["yAxisIndex"] == 1
    assert _dict(chart.options["xAxis"][1])["show"] is not False


def test_polish_is_idempotent():
    chart = (
        Bar()
        .add_xaxis(["A", "B"])
        .add_yaxis("销售额", [1, 2])
        .set_global_opts(title_opts=opts.TitleOpts(title="销售"))
    )
    polish_options(chart.options, width=900)
    first = chart.dump_options()
    polish_options(chart.options, width=900)
    assert chart.dump_options() == first


def test_bar_hides_zero_value_labels():
    chart = Bar().add_xaxis(["A", "B", "C"]).add_yaxis("频数", [0, 5, 0])
    polish_options(chart.options, width=900)

    formatter = _label(chart.options["series"][0])["formatter"]
    assert "v === 0" in formatter.js_code


def test_dark_theme_uses_light_label_text():
    chart = Bar().add_xaxis(["A"]).add_yaxis("销售额", [1])
    polish_options(chart.options, width=900, dark=True)
    label = _label(chart.options["series"][0])
    assert label["color"] == "#e2e8f0"


def test_render_pipeline_applies_polish(tmp_path: Path):
    code = """
from pyecharts import options as opts
from pyecharts.charts import Bar

chart = (
    Bar()
    .add_xaxis(['北京', '上海', '广州'])
    .add_yaxis('销售额', [1200, 1500, 900])
    .set_global_opts(
        title_opts=opts.TitleOpts(title='各城市销售额'),
        yaxis_opts=opts.AxisOpts(name='销售额（万元）'),
    )
)
chart.render()
"""
    result = execute_chart_code(code, charts_folder=tmp_path, plan_id="polish")
    assert result.success, result.output
    html = Path(result.chart_path).read_text(encoding="utf-8")
    for token in (
        "#4E79A7",
        '"barMaxWidth": 42',
        '"position": "top"',
        '"containLabel": true',
        "toLocaleString",
        '"saveAsImage"',
        '"pixelRatio": 2',
    ):
        assert token in html


# ---------- 标签/组件重叠防护 ----------


def _pct(value) -> float:
    return float(str(value).rstrip("%"))


def test_line_pair_label_formatter_reads_numeric_value():
    """折线数据是 [类目, 数值]，标签不能把整个数组拼成“类目,数值”。"""
    chart = (
        Line()
        .add_xaxis(["2026-01", "2026-02", "2026-03"])
        .add_yaxis("销售额", [1240, 1280, 1320])
    )
    polish_options(chart.options, width=900)

    label = _label(chart.options["series"][0])
    code = label["formatter"].js_code
    assert "Array.isArray" in code
    assert "p.value.length - 1" in code
    assert "toLocaleString" in code


def test_custom_c_template_is_converted_without_invalid_quotes():
    """LLM 常写 formatter="{c}%"；成对数据下必须只显示数值，且 JS 语法合法。"""
    chart = (
        Line()
        .add_xaxis(["2026-01", "2026-02"])
        .add_yaxis(
            "销售额",
            [1240, 1280],
            label_opts=opts.LabelOpts(is_show=True, position="top", formatter="{c}%"),
        )
    )
    polish_options(chart.options, width=900)

    code = _label(chart.options["series"][0])["formatter"].js_code
    assert "String.fromCharCode" in code
    assert '\\"' not in code  # pyecharts 会把双引号转义成非法 JS


def test_bar_label_position_follows_bar_direction():
    vertical = (
        Bar()
        .add_xaxis(["A", "B", "C"])
        .add_yaxis(
            "销售额",
            [1200, 1500, 900],
            label_opts=opts.LabelOpts(is_show=True, position="right"),
        )
    )
    polish_options(vertical.options, width=900)
    # 竖柱写 right 会落在柱身中间，应改为 top
    assert _label(vertical.options["series"][0])["position"] == "top"

    horizontal = (
        Bar()
        .add_xaxis(["A", "B", "C"])
        .add_yaxis(
            "销售额",
            [1200, 1500, 900],
            label_opts=opts.LabelOpts(is_show=True, position="top"),
        )
        .reversal_axis()
    )
    polish_options(horizontal.options, width=900)
    assert _label(horizontal.options["series"][0])["position"] == "right"

    negative = (
        Bar()
        .add_xaxis(["A", "B"])
        .add_yaxis(
            "增长率",
            [-12, -8],
            label_opts=opts.LabelOpts(is_show=True, position="top"),
        )
    )
    polish_options(negative.options, width=900)
    assert _label(negative.options["series"][0])["position"] == "bottom"


def test_labels_hide_overlap_and_markline_moves_inside():
    chart = (
        Bar()
        .add_xaxis(["A", "B", "C"])
        .add_yaxis(
            "完成率",
            [95, 100, 105],
            label_opts=opts.LabelOpts(is_show=True, position="top"),
            markline_opts=opts.MarkLineOpts(
                data=[opts.MarkLineItem(y=100, name="目标")]
            ),
        )
    )
    polish_options(chart.options, width=900)

    series = chart.options["series"][0]
    assert series["labelLayout"]["hideOverlap"] is True
    mark_label = _dict(_dict(series["markLine"])["label"])
    assert mark_label["position"] == "insideStartTop"


def test_vertical_markline_keeps_label_at_top_end():
    """垂直线（xAxis 标线）仍放在顶端，不能套用水平线的方位。"""
    chart = (
        Line()
        .add_xaxis(["A", "B", "C"])
        .add_yaxis(
            "销售额",
            [10, 20, 30],
            markline_opts=opts.MarkLineOpts(
                data=[opts.MarkLineItem(x="B", name="节点")]
            ),
        )
    )
    polish_options(chart.options, width=900)

    series = chart.options["series"][0]
    mark_label = _dict(_dict(series["markLine"])["label"])
    assert mark_label["position"] == "insideEndTop"


def test_too_many_long_categories_fall_back_to_auto_interval():
    """20 个长类目即使旋转 60° 也放不下，硬转会叠成一片，应交给自动间隔。"""
    names = [f"华东区域第{i}销售网点" for i in range(1, 21)]
    chart = (
        Bar()
        .add_xaxis(names)
        .add_yaxis("销售额", [120 + i * 7 for i in range(20)])
    )
    polish_options(chart.options, width=900)

    axis_label = _dict(_dict(chart.options["xAxis"][0])["axisLabel"])
    assert axis_label.get("rotate") in (None, 0)
    assert axis_label.get("interval") == "auto"


def test_rotation_steps_up_to_60_when_30_does_not_fit():
    """30° 放不下但 60° 放得下时，应升级到 60° 并保留全部标签。"""
    categories = [f"2023年第{i}季度" for i in range(1, 13)]
    chart = (
        Bar()
        .add_xaxis(categories)
        .add_yaxis("销售额", list(range(12)))
        .set_global_opts(xaxis_opts=opts.AxisOpts(name="季度"))
    )
    polish_options(chart.options, width=900)

    axis_label = _dict(_dict(chart.options["xAxis"][0])["axisLabel"])
    assert axis_label.get("rotate") == 60
    assert axis_label.get("interval") == 0


def test_many_series_wrap_horizontally_without_scroll_pager():
    """16 个系列横向折行，不切纵向滚动图例（翻页指示器会压住第一项）。"""
    chart = Bar()
    chart.add_xaxis(["一季度", "二季度", "三季度", "四季度"])
    for index in range(16):
        chart.add_yaxis(
            f"区域{index + 1}销售额",
            [100 + index * 5 + j * 10 for j in range(4)],
            label_opts=opts.LabelOpts(is_show=False),
        )
    chart.set_global_opts(
        title_opts=opts.TitleOpts(title="各区域季度销售额"),
        legend_opts=opts.LegendOpts(pos_top="2%", orient="horizontal"),
    )
    polish_options(chart.options, width=900)

    legend = _dict(chart.options["legend"][0])
    assert legend["orient"] == "horizontal"
    assert legend.get("type") != "scroll"
    assert _pct(chart.options["grid"][0]["bottom"]) >= 22


def test_y_axis_name_moves_to_middle_to_avoid_title():
    chart = (
        Bar()
        .add_xaxis(["北京", "上海"])
        .add_yaxis("销售额", [1200, 1500])
        .set_global_opts(
            title_opts=opts.TitleOpts(title="各城市销售额"),
            yaxis_opts=opts.AxisOpts(name="销售额（万元）"),
        )
    )
    polish_options(chart.options, width=900)

    axis = _dict(chart.options["yAxis"][0])
    assert axis["nameLocation"] == "middle"
    assert float(axis["nameGap"]) >= 40


def test_dual_axis_reserves_right_margin_for_name():
    chart = (
        Bar()
        .add_xaxis(["1月", "2月", "3月"])
        .add_yaxis("销售额", [1200, 1500, 1800])
        .extend_axis(
            yaxis=opts.AxisOpts(name="订单量（单）", position="right")
        )
    )
    chart.overlap(
        Line()
        .add_xaxis(["1月", "2月", "3月"])
        .add_yaxis("订单量", [320, 360, 400], yaxis_index=1)
    )
    polish_options(chart.options, width=900)

    assert _pct(chart.options["grid"][0]["right"]) >= 6
    right_axis = _dict(chart.options["yAxis"][1])
    assert right_axis["nameLocation"] == "middle"


def test_wrapped_legend_keeps_rows_inside_canvas():
    chart = Bar()
    chart.add_xaxis(["一季度", "二季度", "三季度", "四季度"])
    for index in range(8):
        chart.add_yaxis(
            f"产品线{index + 1}销售额",
            [120 + index * 15, 140 + index * 15, 160 + index * 15, 180 + index * 15],
            label_opts=opts.LabelOpts(is_show=False),
        )
    chart.set_global_opts(
        title_opts=opts.TitleOpts(title="各产品线季度销售额"),
        legend_opts=opts.LegendOpts(pos_top="2%"),
    )
    polish_options(chart.options, width=900)

    legend = chart.options["legend"][0]
    assert legend["bottom"] == "2%"
    assert legend.get("type") != "scroll"  # 横向滚动图例在 ECharts 6 会溢出
    assert _pct(chart.options["grid"][0]["bottom"]) >= 18


def test_datazoom_is_placed_above_bottom_legend():
    names = [f"第{i}周" for i in range(1, 31)]
    chart = (
        Bar()
        .add_xaxis(names)
        .add_yaxis("指标", [100 + i for i in range(30)])
        .set_global_opts(
            xaxis_opts=opts.AxisOpts(name="周次"),
            legend_opts=opts.LegendOpts(pos_bottom="2%"),
            datazoom_opts=opts.DataZoomOpts(type_="slider", pos_bottom="10%"),
        )
    )
    polish_options(chart.options, width=900)

    # 30 个长类目 -> 自动间隔；底部要同时容纳 x 轴名、滑块和图例
    assert _pct(chart.options["grid"][0]["bottom"]) >= 25
    zoom = _dict(chart.options["dataZoom"])
    assert _pct(zoom["bottom"]) >= 10


def test_long_title_wraps_and_grid_reserves_height():
    long_title = (
        "2026年度全国各区域重点客户销售额月度变化趋势与同比分析报告"
        "（单位：万元，数据统计口径为含税销售额，含线上与线下渠道）"
    ) * 2
    chart = (
        Line()
        .add_xaxis(["1月", "2月"])
        .add_yaxis("销售额", [1200, 1300])
        .set_global_opts(
            title_opts=opts.TitleOpts(
                title=long_title,
                subtitle="数据来源：销售管理系统，统计口径为含税销售额",
            ),
            yaxis_opts=opts.AxisOpts(name="销售额（万元）"),
        )
    )
    polish_options(chart.options, width=900)

    title = _dict(chart.options["title"])
    style = _dict(title["textStyle"])
    assert style.get("width") == int(900 * 0.9)
    assert style.get("overflow") == "break"
    assert _pct(chart.options["grid"][0]["top"]) >= 15


def test_chart_gets_save_as_image_toolbox():
    chart = (
        Bar()
        .add_xaxis(["北京", "上海", "广州"])
        .add_yaxis("销售额", [1200, 1500, 900])
        .set_global_opts(title_opts=opts.TitleOpts(title="各城市销售额"))
    )
    polish_options(chart.options, width=900)

    toolbox = _dict(chart.options.get("toolbox"))
    assert toolbox is not None
    assert toolbox["show"] is True
    assert toolbox["right"] == "2%"
    feature = toolbox["feature"]
    save = feature["saveAsImage"]
    assert save["show"] is True
    assert save["type"] == "png"
    assert save["pixelRatio"] == 2
    assert save["name"] == "各城市销售额"
    # 只保留保存图片，避免默认工具箱塞满按钮
    assert feature["restore"]["show"] is False
    assert feature["dataView"]["show"] is False
    assert feature["dataZoom"]["show"] is False
    assert feature["magicType"]["show"] is False


def test_explicit_toolbox_is_kept():
    chart = (
        Bar()
        .add_xaxis(["北京", "上海"])
        .add_yaxis("销售额", [1200, 1500])
        .set_global_opts(title_opts=opts.TitleOpts(title="显式工具箱"))
    )
    chart.options["toolbox"] = {
        "show": False,
        "feature": {"saveAsImage": {"show": False, "name": "custom"}},
    }
    original = copy.deepcopy(chart.options["toolbox"])
    polish_options(chart.options, width=900)
    assert chart.options["toolbox"] == original


def test_save_as_image_toolbox_is_idempotent_and_filename_is_safe():
    chart = (
        Line()
        .add_xaxis(["1月", "2月"])
        .add_yaxis("销售额", [1200, 1300])
        .set_global_opts(title_opts=opts.TitleOpts(title="2026/销售:趋势?"))
    )
    polish_options(chart.options, width=900)
    first = copy.deepcopy(chart.options["toolbox"])
    polish_options(chart.options, width=900)
    assert chart.options["toolbox"] == first
    save = _dict(chart.options["toolbox"])["feature"]["saveAsImage"]
    assert save["name"] == "2026_销售_趋势"


def test_chart_templates_are_registered_and_parse_config():
    assert set(CHART_TEMPLATES) == {
        "business",
        "editorial",
        "vibrant",
        "dark",
        "consulting",
        "ocean",
        "forest",
    }
    for name in CHART_TEMPLATES:
        template = get_template(name)
        assert len(template.palette) >= 8
        assert template.background.startswith("#")
        assert set(template.light_tones) == set(TONE_LIGHT)
        assert set(template.dark_tones) == set(TONE_DARK)
    assert get_template("missing").key == "business"
    assert template_from_config('{"template": "editorial"}') == "editorial"
    custom = template_from_config(
        '{"template": {"base": "dark", "background": "#000000"}}'
    )
    assert isinstance(custom, dict)
    assert custom["base"] == "dark"
    assert custom["background"] == "#000000"
    assert template_from_config("not-json", fallback="vibrant") == "vibrant"
    assert template_from_config(None, fallback="vibrant") == "vibrant"


def test_custom_template_components_assemble_from_dict():
    custom = {
        "base": "editorial",
        "label": "品牌模板",
        "background": {"color": "#112233"},
        "palette": {"colors": ["#111111", "#222222", "#333333"]},
        "typography": {"font_family": "SimSun", "title_align": "center"},
        "axis": {"grid_line": "#444444", "axis_line": "#555555"},
        "tooltip": {"background": "#000000", "border": "#666666"},
        "sequential": ["#eeeeee", "#888888", "#333333"],
        "type_options": {"radar": {"line_width": 4, "area_opacity": 0.3}},
    }
    chart = (
        Bar()
        .add_xaxis(["A", "B"])
        .add_yaxis("销售额", [1200, 1500])
        .set_global_opts(title_opts=opts.TitleOpts(title="自定义模板"))
    )
    polish_options(chart.options, width=900, template=custom)

    assert chart.options["backgroundColor"] == "#112233"
    assert chart.options["color"] == ["#111111", "#222222", "#333333"]
    title = _dict(chart.options["title"])
    assert _dict(title["textStyle"])["fontFamily"] == "SimSun"
    assert title["left"] == "center"
    tooltip = _dict(chart.options["tooltip"])
    assert tooltip["backgroundColor"] == "#000000"
    assert tooltip["borderColor"] == "#666666"

    radar = (
        Radar()
        .add_schema(
            schema=[
                opts.RadarIndicatorItem(name="性能", max_=100),
                opts.RadarIndicatorItem(name="稳定", max_=100),
            ]
        )
        .add("方案", [[80, 72]])
    )
    polish_options(radar.options, width=900, template=custom)
    radar_series = radar.options["series"][0]
    assert _dict(radar_series["lineStyle"])["width"] == 4
    assert _dict(radar_series["areaStyle"])["opacity"] == 0.3


def test_custom_type_options_reach_network_pie_and_wordcloud():
    custom = {
        "base": "business",
        "type_options": {
            "sankey": {"node_width": 24, "link_opacity": 0.55},
            "pie": {"border_width": 5, "border_radius": 9},
            "wordcloud": {"shadow_blur": 16},
        },
    }
    sankey = Sankey().add(
        "",
        nodes=[{"name": "A"}, {"name": "B"}],
        links=[{"source": "A", "target": "B", "value": 10}],
    )
    polish_options(sankey.options, width=900, template=custom)
    sankey_series = sankey.options["series"][0]
    assert sankey_series["nodeWidth"] == 24
    assert _dict(sankey_series["lineStyle"])["opacity"] == 0.55

    pie = Pie().add("", [["A", 10], ["B", 6]])
    polish_options(pie.options, width=900, template=custom)
    pie_style = _dict(pie.options["series"][0]["itemStyle"])
    assert pie_style["borderWidth"] == 5
    assert pie_style["borderRadius"] == 9

    wordcloud = WordCloud().add("", [("服务", 10)])
    polish_options(wordcloud.options, width=900, template=custom)
    text_style = _dict(wordcloud.options["series"][0]["textStyle"])
    assert _dict(text_style["emphasis"])["shadowBlur"] == 16


def test_editorial_template_applies_background_palette_and_left_title():
    chart = (
        Bar()
        .add_xaxis(["北京", "上海", "广州"])
        .add_yaxis("销售额", [1200, 1500, 900])
        .set_global_opts(title_opts=opts.TitleOpts(title="各城市销售额"))
    )
    polish_options(chart.options, width=900, template="editorial")

    assert chart.options["backgroundColor"] == "#FAF8F4"
    assert chart.options["color"][:2] == ["#1F4E5F", "#C26D4B"]
    title = _dict(chart.options["title"])
    assert title["left"] == "3%"
    tooltip = _dict(chart.options["tooltip"])
    assert tooltip["backgroundColor"] == "#FFFFFF"
    assert tooltip["borderColor"] == "#E5E0D8"


def test_template_preserves_explicit_colors_and_background():
    chart = (
        Bar()
        .add_xaxis(["A", "B"])
        .add_yaxis("销售额", [1200, 1500])
        .set_colors(["#111111"])
        .set_global_opts(title_opts=opts.TitleOpts(title="显式配色"))
    )
    chart.options["backgroundColor"] = "#123456"
    polish_options(chart.options, width=900, template="editorial")

    assert chart.options["color"] == ["#111111"]
    assert chart.options["backgroundColor"] == "#123456"


def test_dark_template_sets_dark_canvas_and_light_labels():
    chart = (
        Bar()
        .add_xaxis(["A", "B"])
        .add_yaxis("销售额", [1200, 1500])
        .set_global_opts(title_opts=opts.TitleOpts(title="深色模板"))
    )
    polish_options(chart.options, width=900, template="dark")

    assert chart.options["backgroundColor"] == "#0B1220"
    assert chart.options["color"][0] == "#60A5FA"
    tooltip = _dict(chart.options["tooltip"])
    assert tooltip["backgroundColor"] == "#1E293B"
    assert _label(chart.options["series"][0])["color"] == TONE_DARK["data_label"]


def test_type_specific_styles_cover_radar_gauge_funnel():
    radar = (
        Radar()
        .add_schema(
            schema=[
                opts.RadarIndicatorItem(name="性能", max_=100),
                opts.RadarIndicatorItem(name="稳定", max_=100),
            ]
        )
        .add("方案A", [[80, 72]])
    )
    polish_options(radar.options, width=900, template="editorial")
    radar_series = radar.options["series"][0]
    assert _dict(radar_series["lineStyle"])["show"] is True
    assert _dict(radar_series["lineStyle"])["width"] == get_template("editorial").type_options["radar"]["line_width"]
    assert _dict(radar_series["areaStyle"])["opacity"] == get_template("editorial").type_options["radar"]["area_opacity"]
    radar_axis = _dict(radar.options["radar"][0])
    assert radar_axis["shape"] == "polygon"
    assert radar_axis["splitNumber"] == 4
    assert _dict(_dict(radar_axis["name"])["textStyle"])["color"] == "#6B6258"

    gauge = Gauge().add("", [("完成率", 96)])
    polish_options(gauge.options, width=900, template="dark")
    gauge_series = gauge.options["series"][0]
    progress = _dict(gauge_series["progress"])
    assert progress["show"] is True
    assert progress["roundCap"] is True
    assert progress["width"] == get_template("dark").type_options["gauge"]["progress_width"]
    assert _dict(gauge_series["detail"])["color"] == TONE_DARK["title"]
    assert _dict(_dict(gauge_series["axisLine"])["lineStyle"])["color"] == "#1E293B"

    funnel = Funnel().add("", [["访问", 100], ["支付", 60]], sort_="none")
    polish_options(funnel.options, width=900, template="editorial")
    funnel_series = funnel.options["series"][0]
    assert funnel_series["gap"] == 2
    assert funnel_series["minSize"] == "12%"
    assert _dict(funnel_series["itemStyle"])["borderWidth"] == 2
    assert _dict(funnel_series["label"])["position"] == "inside"


def test_type_specific_styles_cover_network_sunburst_wordcloud():
    sankey = Sankey().add(
        "",
        nodes=[{"name": "访问"}, {"name": "支付"}],
        links=[{"source": "访问", "target": "支付", "value": 10}],
    )
    polish_options(sankey.options, width=900, template="editorial")
    sankey_series = sankey.options["series"][0]
    assert sankey_series["nodeWidth"] == 16
    assert _dict(sankey_series["lineStyle"])["opacity"] == 0.28

    graph = Graph().add(
        "",
        nodes=[{"name": "A"}, {"name": "B"}],
        links=[{"source": "A", "target": "B"}],
    )
    polish_options(graph.options, width=900, template="editorial")
    assert _dict(graph.options["series"][0]["lineStyle"])["opacity"] == 0.35

    sunburst = Sunburst().add(
        "", [{"name": "部门", "children": [{"name": "费用", "value": 10}]}]
    )
    polish_options(sunburst.options, width=900, template="editorial")
    assert _dict(sunburst.options["series"][0]["itemStyle"])["borderWidth"] == 2

    wordcloud = WordCloud().add("", [("服务", 10), ("质量", 6)])
    polish_options(wordcloud.options, width=900, template="editorial")
    text_style = _dict(wordcloud.options["series"][0]["textStyle"])
    assert "Microsoft YaHei" in _dict(text_style["normal"])["fontFamily"]


def test_sandbox_render_accepts_custom_template_dict(tmp_path: Path):
    code = """
from pyecharts import options as opts
from pyecharts.charts import Bar

chart = (
    Bar()
    .add_xaxis(['A', 'B'])
    .add_yaxis('销售额', [1200, 1500])
    .set_global_opts(title_opts=opts.TitleOpts(title='自定义模板渲染'))
)
chart.render()
"""
    custom = {
        "base": "editorial",
        "background": "#112233",
        "palette": {"colors": ["#111111", "#222222"]},
        "typography": {"font_family": "SimSun"},
    }
    result = execute_chart_code(
        code, charts_folder=tmp_path, plan_id="custom-template", template=custom
    )
    assert result.success, result.output
    html = Path(result.chart_path).read_text(encoding="utf-8")
    assert "#112233" in html
    assert "#111111" in html
    assert "SimSun" in html


def test_sandbox_render_applies_template_env(tmp_path: Path):
    code = """
from pyecharts import options as opts
from pyecharts.charts import Bar

chart = (
    Bar()
    .add_xaxis(['北京', '上海', '广州'])
    .add_yaxis('销售额', [1200, 1500, 900])
    .set_global_opts(title_opts=opts.TitleOpts(title='模板渲染'))
)
chart.render()
"""
    result = execute_chart_code(
        code, charts_folder=tmp_path, plan_id="template", template="editorial"
    )
    assert result.success, result.output
    html = Path(result.chart_path).read_text(encoding="utf-8")
    assert "#FAF8F4" in html
    assert "#1F4E5F" in html
