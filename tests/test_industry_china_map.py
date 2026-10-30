"""省级区域分布图（china-region-map）场景回归（无 LLM）。

fixture 口径 + 地名清洗 + 地名列检测 + 技能命中 + Map schema/守护 + 资产捆绑内联。
数据与验收基准见 tests/fixtures/industry/china_map/README.md；
真模型 e2e 在 tests/test_file/test_industry_e2e.py（needs_llm）。
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import pytest

from service.data_ingestion import DataSource, ingest
from service.data_ingestion.series.models import SemanticSeries
from service.data_ingestion.series.shape import compute_series_shape
from service.pipeline.chart_data_check import chart_type_mismatch, summarize_chart_options
from service.pipeline.chart_recommend import (
    chart_family,
    detect_region_column,
    explicit_chart_types,
    normalize_region_name,
    recommend_chart_types,
)
from service.skills import get_skill_registry

pytestmark = pytest.mark.whitebox

FIXTURE_DIR = Path(__file__).resolve().parents[0] / "fixtures" / "industry" / "china_map"
CSV_PATH = FIXTURE_DIR / "各省销售.csv"

MAP_ASSET_URL = "https://assets.pyecharts.org/assets/v6/maps/china.js"


@pytest.fixture(scope="module")
def province_sales() -> pd.DataFrame:
    return pd.read_csv(CSV_PATH, encoding="gbk")


# ── fixture 口径 ──────────────────────────────────────────────


def test_fixture_is_realistic_and_baseline_matches(province_sales: pd.DataFrame):
    assert (FIXTURE_DIR / "README.md").is_file()
    assert (FIXTURE_DIR / "make_province_sales.py").is_file()

    assert list(province_sales.columns) == ["省份", "销售额（万元）", "门店数"]
    assert len(province_sales) == 32  # 31 省 + 1 行海外订单
    assert province_sales["省份"].iloc[0] == "广东省"
    assert province_sales["省份"].iloc[-1] == "海外订单"
    # 地名全部带行政后缀（考验清洗），广东省销售额最高
    assert province_sales["省份"].str.endswith(("省", "市", "自治区")).iloc[:31].all()
    assert float(province_sales["销售额（万元）"].iloc[0]) == 1850.6
    assert round(float(province_sales["销售额（万元）"].iloc[:31].sum()), 1) == 17720.1


# ── 地名清洗与检测 ────────────────────────────────────────────


def test_normalize_region_name_strips_suffixes():
    cases = {
        "北京市": "北京",
        "广东省": "广东",
        "内蒙古自治区": "内蒙古",
        "广西壮族自治区": "广西",
        "新疆维吾尔自治区": "新疆",
        "宁夏回族自治区": "宁夏",
        "香港特别行政区": "香港",
        "西藏自治区": "西藏",
        "黑龙江": "黑龙江",  # 已是短名不误剥
        "海外订单": "海外订单",
    }
    for raw, expected in cases.items():
        assert normalize_region_name(raw) == expected, raw


def test_detect_region_column_ratio():
    provinces = ["北京市", "广东省", "浙江省", "山东省", "四川省"]
    assert detect_region_column(provinces) == 1.0
    assert detect_region_column(["珠海市", "厦门市", "苏州市"]) == 0.0  # 地级市不是省级
    assert detect_region_column(provinces + ["海外订单"]) == pytest.approx(5 / 6)
    assert detect_region_column(["北京", "x"]) == 0.0  # 样本过少不判定


# ── 接入形态 + 推荐提示 ───────────────────────────────────────


async def test_ingest_shape_and_region_hint(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="各省销售")
    )
    series = list(profile.series_catalog.series)
    assert len(series) == 1, [(s.name, s.column_label_columns) for s in series]

    spec = series[0]
    assert spec.axis_kind == "categorical_comparison"
    assert spec.row_label_column == "省份"
    assert "销售额（万元）" in list(spec.column_label_columns)

    # 地名列检测：Map 进备选但不抢首选（用户没点名地理视角时仍推荐 Bar）
    advice = recommend_chart_types(spec, "看看各省的销售情况")
    assert advice["region_ratio"] == pytest.approx(31 / 32, abs=0.01)
    assert "Map" in advice["alternatives"]
    assert "省级地名列" in advice["reason"]
    assert advice["recommended"][0] == "Bar"


def test_explicit_map_alias_hits(tmp_path: Path):
    df = pd.read_csv(CSV_PATH, encoding="gbk")
    spec = _series(tmp_path, df, "categorical_comparison", "省份", ["销售额（万元）"], "各省销售.省份")

    assert explicit_chart_types("画一张中国地图展示各省份销售额") == ["map"]
    advice = recommend_chart_types(spec, "画一张中国地图展示各省份销售额")
    assert advice["explicit_types"] == ["Map"]
    assert advice["recommended"][0] == "Map"


def _series(
    tmp_path: Path,
    df: pd.DataFrame,
    axis_kind: str,
    row: str,
    columns: list[str],
    series_id: str,
) -> SemanticSeries:
    path = tmp_path / f"{series_id.replace('.', '_')}.parquet"
    df.to_parquet(path, index=False)
    shape = compute_series_shape(df, axis_kind, row, columns)
    return SemanticSeries(
        series_id=series_id,
        name=series_id,
        axis_kind=axis_kind,
        row_label_column=row,
        column_label_columns=columns,
        data_path=str(path),
        source_table="t",
        description="测试系列",
        extra_semantics={"shape": shape},
    )


# ── 技能命中与正文契约 ────────────────────────────────────────


def test_map_skill_is_keyword_gated_and_selected():
    registry = get_skill_registry()
    skill = registry.get("china-region-map")
    assert skill is not None
    assert skill.metadata.get("require_keywords") is True
    assert "Map" in (skill.metadata.get("chart_types") or [])

    common = dict(
        chart_type="Map",
        analysis_task="comparison",
        time_like=False,
        rows=32,
        series_count=1,
    )
    assert skill.matches(user_prompt="画一张中国地图，展示各省份销售额分布", **common)
    assert skill.matches(user_prompt="看看全国各省的门店分布情况", **common)
    assert not skill.matches(user_prompt="各城市销售额排行", **common)
    assert not skill.matches(user_prompt="按月份画销售额趋势", **common)


def test_map_skill_body_enforces_cleaning_and_filtering():
    body = (Path(__file__).resolve().parents[1] / "skills" / "china-region-map" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    code_blocks = "\n".join(
        match.group(1) for match in re.finditer(r"```python(.*?)```", body, re.S)
    )
    assert "from pyecharts.charts import Map" in code_blocks
    assert '"china"' in code_blocks
    assert "KNOWN_REGIONS" in code_blocks  # 只保留能匹配省级 region 键的行
    assert "isin(KNOWN_REGIONS)" in code_blocks
    assert "(维吾尔|壮族|回族)?自治区$" in code_blocks  # 地名清洗正则
    assert "groupby" in code_blocks
    assert "visualmap_opts" in code_blocks


# ── schema / 守护层 ───────────────────────────────────────────


def test_map_chart_type_in_contract_and_family():
    from Entity.plan_models import ChartPlan

    plan = ChartPlan(
        plan_id="1", chart_type="Map", series_id="t.省",
        x_axis="省份", y_axis=["销售额（万元）"],
    )
    assert plan.chart_type == "Map"
    # Map 不属于五大分析家族：守护层按 "other" 保留，不做类型改造
    assert chart_family("Map") == "other"


def test_map_series_type_matches_data_check():
    """Map plan 的实际 series type 是 map，不算类型偏离。"""
    options = {"series": [{"type": "map", "name": "销售额", "mapType": "china", "data": []}]}
    summary = summarize_chart_options(options)
    assert chart_type_mismatch(summary, "Map") is None
    # 反例：Map 计划配 Bar series 应给偏离警告
    bar_summary = summarize_chart_options({"series": [{"type": "bar", "data": []}]})
    assert chart_type_mismatch(bar_summary, "Map") is not None


# ── 多样性守护：用户点名"地图 + 柱状图"组合不被改造 ───────────


def test_diversify_keeps_explicit_map_with_bar(tmp_path: Path):
    """AC-07 组合点名：'地图 + 柱状图'两图都要保留，Map 不被硬转成 Bar/Pie。"""
    from service.data_ingestion.series.models import SeriesCatalog
    from service.pipeline.chart_recommend import diversify_plans

    df = pd.read_csv(CSV_PATH, encoding="gbk")
    df.to_parquet(tmp_path / "province.parquet", index=False)
    series = SemanticSeries(
        series_id="各省销售.省份", name="各省销售.省份",
        axis_kind="categorical_comparison", row_label_column="省份",
        column_label_columns=["销售额（万元）"],
        data_path=str(tmp_path / "province.parquet"),
        source_table="t", description="省级销售额",
        extra_semantics={"shape": {
            "shape_version": 1, "rows": 32, "row_labels": 32,
            "measure_count": 1, "time_like": False, "non_negative": True,
        }},
    )
    catalog = SeriesCatalog(datasets_dir=str(tmp_path), series=[series])

    def _plan(pid: str, chart_type: str) -> dict:
        return {
            "plan_id": pid, "plan_name": f"plan{pid}", "chart_type": chart_type,
            "chart_title": f"plan{pid}", "series_id": "各省销售.省份",
            "x_axis": "省份", "y_axis": ["销售额（万元）"],
            "use_column_names": True, "execution_order": int(pid),
        }

    logs: list[str] = []
    selected = diversify_plans(
        [_plan("1", "Map"), _plan("2", "Bar")],
        catalog,
        "画两个图：一张各省销售额地图，一张柱状图排名",
        agent_logs=logs,
    )
    types = [str(p.get("chart_type", "")).lower() for p in selected]
    assert "map" in types, (types, logs)
    assert "bar" in types, (types, logs)
    assert len(selected) == 2  # 用户点名数量是硬上限


# ── 资产捆绑内联（地图离线自包含） ────────────────────────────


def test_map_asset_served_from_bundled_mirror(tmp_path: Path):
    """官方 CDN 证书过期是长期事实：缓存缺失时必须回退到仓库捆绑镜像。"""
    from service.pipeline.chart_asset_inliner import ensure_remote_asset

    path = ensure_remote_asset(MAP_ASSET_URL, cache_dir=tmp_path, allow_download=False)
    data = path.read_bytes()
    assert data, "捆绑镜像 china.js 不应为空"
    assert b"registerMap" in data or b"echarts" in data[:8192]


def test_map_chart_html_inlines_bundled_asset(tmp_path: Path):
    """含地图 script 引用的产物，内联后不再有 CDN 引用（allow_download=False）。"""
    from service.pipeline.chart_asset_inliner import inline_echarts_assets

    html = (
        '<html><head><script type="text/javascript" '
        f'src="{MAP_ASSET_URL}"></script></head><body></body></html>'
    )
    new_html, inlined, kept = inline_echarts_assets(
        html, allow_download=False, cache_dir=tmp_path
    )
    assert inlined == [MAP_ASSET_URL]
    assert kept == []
    assert MAP_ASSET_URL not in new_html
    assert "registerMap" in new_html
