"""保底出图（template_render）测试（批次 4-F）。

真实走沙箱执行链：series 注入 + 模板代码 + polish + 数值核对钩子，
覆盖各类型模板、字段缺失降级、失败保留原因，以及 can_fallback 判定。
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from service.pipeline.template_render import (
    can_fallback,
    fallback_warning,
    render_fallback_chart,
)

_READ_CODE = '''\
import pandas as _pd
df = _pd.read_parquet(r"{parquet}")
'''


def _plan(chart_type="Line", x="月份", ys=None, title="测试图"):
    return {
        "plan_id": "fb1",
        "plan_name": title,
        "chart_type": chart_type,
        "chart_title": title,
        "x_axis": x,
        "y_axis": ys if ys is not None else ["销售额"],
        "series_id": "t.销售额",
    }


@pytest.fixture()
def sales_parquet(tmp_path):
    df = pd.DataFrame({
        "月份": [f"{i}月" for i in range(1, 7)],
        "销售额": [100.0 * i for i in range(1, 7)],
        "利润": [10.0 * i for i in range(1, 7)],
    })
    p = tmp_path / "t.parquet"
    df.to_parquet(p)
    return str(p)


def _render(tmp_path, sales_parquet, plan, charts_name="c"):
    read_code = _READ_CODE.format(parquet=sales_parquet)
    return render_fallback_chart(
        plan, read_code,
        charts_folder=tmp_path / charts_name,
        plan_id=plan["plan_id"],
        template="business",
    )


def test_line_fallback_success(tmp_path, sales_parquet):
    plan = _plan()
    ok, path, code, error, stats = _render(tmp_path, sales_parquet, plan)
    assert ok, error
    assert Path(path).exists() and Path(path).stat().st_size > 0
    assert "add_yaxis" in code
    assert stats and stats.get("reconcile", {}).get("status") == "matched"
    assert stats.get("insight", {}).get("facts")


def test_bar_pie_scatter_area_fallback(tmp_path, sales_parquet):
    for chart_type in ("Bar", "Area"):
        ok, path, _code, error, _s = _render(
            tmp_path, sales_parquet, _plan(chart_type=chart_type), charts_name=chart_type)
        assert ok, (chart_type, error)
    # 饼图：x 类目 + 单数值
    ok, _p, _c, error, _s = _render(
        tmp_path, sales_parquet, _plan(chart_type="Pie"), charts_name="Pie")
    assert ok, error
    # 散点：x 数值化
    df = pd.DataFrame({"x": [1.0, 2.0, 3.0, 4.0], "y": [2.0, 4.0, 5.5, 8.0]})
    p2 = tmp_path / "s.parquet"
    df.to_parquet(p2)
    read_code = _READ_CODE.format(parquet=p2)
    ok, _p, _c, error, _s = render_fallback_chart(
        _plan(chart_type="Scatter", x="x", ys=["y"]), read_code,
        charts_folder=tmp_path / "Scatter", plan_id="fb_scat", template="business",
    )
    assert ok, error


def test_fallback_missing_columns_fails_cleanly(tmp_path, sales_parquet):
    plan = _plan(x="不存在", ys=["也没有"])
    ok, _path, _code, error, stats = _render(tmp_path, sales_parquet, plan)
    assert not ok
    assert "字段" in error or "数值列" in error


def test_can_fallback_rules():
    assert can_fallback(_plan(chart_type="Line"))
    assert not can_fallback(_plan(chart_type="Heatmap"))
    assert not can_fallback(_plan(ys=[]))
    assert not can_fallback({"chart_type": "Line", "y_axis": ["a"]})   # 无 x


def test_fallback_warning_shape():
    warn = fallback_warning(_plan())
    assert warn["code"] == "CHART_FALLBACK_TEMPLATE"
    assert "基础图" in warn["message"]
