"""图表配方复用测试（批次 5-H）。

用真实资产记录（record_chart 写 assets.json）+ 真实沙箱执行链验证：
同构新数据成功重出；缺列 / 无同名系列 / 非法 chart_id 的失败路径。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pandas as pd
import pytest

from service.pipeline.rerun_flow import (
    _collect_referenced_names,
    apply_recipe_to_new_data,
)


def _make_asset(tmp_path: Path, df: pd.DataFrame, code: str) -> str:
    """构造一条真实资产：plan / code / data / assets.json。"""
    from service.runtime.chart_assets import record_chart

    out = tmp_path / "charts" / "sales"
    (out / "plans").mkdir(parents=True)
    (out / "code").mkdir(parents=True)
    (out / "charts").mkdir(parents=True)
    (out / "data").mkdir(parents=True)

    data_path = out / "data" / "t.月度.parquet"
    df.to_parquet(data_path)

    read_code = f'import pandas as _pd\ndf = _pd.read_parquet(r"{data_path}")\n'
    code_file = out / "code" / "code_p1_success.py"
    code_file.write_text(read_code + code, encoding="utf-8")

    plan = {
        "plan_id": "p1",
        "plan_name": "月度趋势",
        "chart_type": "Line",
        "chart_title": "月度趋势",
        "x_axis": "月份",
        "y_axis": ["销售额"],
        "series_id": "sales.月度",
    }
    (out / "plans" / "plan_p1.json").write_text(
        json.dumps(plan, ensure_ascii=False), encoding="utf-8"
    )
    html = out / "charts" / "chart_p1_20261214_000000.html"
    html.write_text("<html><body><div class=\"chart\"></div></body></html>", encoding="utf-8")

    record_chart(
        out,
        task_id="t1",
        conversation_id="c1",
        plan=plan,
        chart_path=str(html),
        code_path=str(code_file),
        data_path=str(data_path),
        extra={"template": "business"},
    )
    return "chart_p1_20261214_000000.html"


_ORIG_CODE = '''
import pandas as pd
monthly = df.groupby("月份", as_index=False)["销售额"].sum().sort_values("月份")
from pyecharts.charts import Line
from pyecharts import options as opts
chart = Line()
chart.add_xaxis(monthly["月份"].tolist())
chart.add_yaxis("销售额", monthly["销售额"].tolist())
chart.set_global_opts(title_opts=opts.TitleOpts(title="月度趋势"))
chart.render()
'''


def test_collect_referenced_names():
    names = _collect_referenced_names('x = df["月份"]; y = df.销售额')
    assert "月份" in names and "销售额" in names
    assert _collect_referenced_names("1 + 1") == set()


def test_apply_recipe_success(tmp_path):
    old = pd.DataFrame({"月份": ["1月", "2月", "3月"], "销售额": [100.0, 200.0, 150.0]})
    chart_id = _make_asset(tmp_path, old, _ORIG_CODE)

    new_csv = tmp_path / "new_sales.csv"
    new_csv.write_text("月份,销售额\n4月,300\n5月,260\n6月,310\n", encoding="utf-8")

    result = asyncio.run(
        apply_recipe_to_new_data(chart_id, [str(new_csv)], task_id="t2", charts_root=tmp_path / "charts")
    )
    assert result["successful_charts"], result["agent_logs"]
    item = result["successful_charts"][0]
    assert item["plan"]["recipe_of"] == chart_id
    assert item["plan"]["series_id"] and item["plan"]["series_id"] != "sales.月度"  # 已换绑新系列
    # 新版本登记
    assets = json.loads(
        (tmp_path / "charts" / "sales" / "assets.json").read_text(encoding="utf-8")
    )
    versions = [a for a in assets if a.get("recipe_applied")]
    assert versions and versions[0]["origin_chart_id"] == chart_id


def test_apply_recipe_missing_column(tmp_path):
    old = pd.DataFrame({"月份": ["1月", "2月"], "销售额": [100.0, 200.0]})
    chart_id = _make_asset(tmp_path, old, _ORIG_CODE)

    new_csv = tmp_path / "shifted.csv"
    new_csv.write_text("日期,金额\n2026-01,300\n2026-02,260\n", encoding="utf-8")

    with pytest.raises(Exception) as exc:
        asyncio.run(apply_recipe_to_new_data(chart_id, [str(new_csv)], charts_root=tmp_path / "charts"))
    assert "缺少" in str(exc.value) or "系列" in str(exc.value)


def test_apply_recipe_unknown_chart(tmp_path):
    with pytest.raises(Exception) as exc:
        asyncio.run(apply_recipe_to_new_data("chart_missing.html", [str(tmp_path)]))
    assert "未找到" in str(exc.value)
