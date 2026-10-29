"""零售促销期场景回归（无 LLM）：fixture 口径 + 接入形态 + 技能命中。

数据与验收基准见 tests/fixtures/industry/retail_promotion/README.md。
真模型 e2e 见 tests/test_file/test_industry_e2e.py（needs_llm，后续补齐）。
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from service.data_ingestion import DataSource, ingest
from service.skills import get_skill_registry

pytestmark = pytest.mark.whitebox

FIXTURE_DIR = Path(__file__).resolve().parents[0] / "fixtures" / "industry" / "retail_promotion"
CSV_PATH = FIXTURE_DIR / "daily_sales.csv"

EXPECTED_TOTAL_SALES = 837_986
EXPECTED_TOTAL_ORDERS = 2_485
EXPECTED_PROMO_DATES = [
    "2026-06-01", "2026-06-02", "2026-06-03",
    "2026-06-16", "2026-06-17", "2026-06-18",
]


@pytest.fixture(scope="module")
def raw_sales() -> pd.DataFrame:
    return pd.read_csv(CSV_PATH, encoding="gbk")


def test_fixture_is_realistic_and_baseline_matches(raw_sales: pd.DataFrame):
    assert (FIXTURE_DIR / "README.md").is_file()
    assert (FIXTURE_DIR / "make_daily_sales.py").is_file()

    assert list(raw_sales.columns) == ["日期", "销售额", "订单数", "促销标记"]
    assert len(raw_sales) == 61
    assert raw_sales["日期"].is_unique
    assert raw_sales["日期"].tolist() == sorted(raw_sales["日期"].tolist())
    assert int(raw_sales["销售额"].sum()) == EXPECTED_TOTAL_SALES
    assert int(raw_sales["订单数"].sum()) == EXPECTED_TOTAL_ORDERS

    promo_days = raw_sales.loc[raw_sales["促销标记"] == 1, "日期"].tolist()
    assert promo_days == EXPECTED_PROMO_DATES
    assert int(raw_sales["促销标记"].sum()) == 6

    normal_avg = raw_sales.loc[raw_sales["促销标记"] == 0, "销售额"].mean()
    preheat = raw_sales[raw_sales["日期"].between("2026-06-01", "2026-06-03")]
    climax = raw_sales[raw_sales["日期"].between("2026-06-16", "2026-06-18")]
    assert round(float(normal_avg), 2) == 13_190.76
    assert round(float(preheat["销售额"].mean()), 2) == 15_028.00
    assert round(float(climax["销售额"].mean()), 2) == 22_470.00

    peak = raw_sales.loc[raw_sales["销售额"].idxmax()]
    assert peak["日期"] == "2026-06-18"
    assert int(peak["销售额"]) == 22_635


def test_promotion_ranges_follow_contiguous_flag(raw_sales: pd.DataFrame):
    """技能正文的区间推导逻辑：连续标记合并，中间断开就是两段。"""
    dates = pd.to_datetime(raw_sales["日期"], errors="coerce")
    flag = pd.to_numeric(raw_sales["促销标记"], errors="coerce").fillna(0)
    active = dates.loc[flag > 0].sort_values()

    ranges: list[list[pd.Timestamp]] = []
    for day in active:
        if ranges and (day - ranges[-1][1]).days <= 1:
            ranges[-1][1] = day
        else:
            ranges.append([day, day])

    assert [
        [start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")]
        for start, end in ranges
    ] == [["2026-06-01", "2026-06-03"], ["2026-06-16", "2026-06-18"]]


async def test_ingest_keeps_time_series_and_promotion_flag(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="618大促日销售")
    )
    series = list(profile.series_catalog.series)
    assert len(series) == 1, [(s.name, s.column_label_columns) for s in series]

    spec = series[0]
    assert spec.axis_kind == "time_series"
    assert spec.row_label_column == "日期"
    assert list(spec.column_label_columns) == ["销售额", "订单数", "促销标记"]
    shape = spec.extra_semantics.get("shape") or {}
    assert shape.get("time_like") is True
    assert shape.get("rows") == 61
    assert shape.get("row_labels") == 61
    assert shape.get("measure_count") == 3

    df = pd.read_parquet(spec.data_path)
    assert list(df.columns) == ["日期", "销售额", "订单数", "促销标记"]
    assert int(df["销售额"].sum()) == EXPECTED_TOTAL_SALES
    assert int(df["促销标记"].sum()) == 6


def test_retail_promotion_skill_is_keyword_gated():
    registry = get_skill_registry()
    skill = registry.get("retail-promotion")
    assert skill is not None
    assert skill.metadata.get("require_keywords") is True
    assert "Line" in (skill.metadata.get("chart_types") or [])
    assert "Area" in (skill.metadata.get("chart_types") or [])
    assert skill.metadata.get("time_like") is True
    assert int(skill.metadata.get("min_rows") or 0) >= 7
    assert len(skill.metadata.get("user_keywords") or []) >= 5

    common = dict(
        chart_type="Line",
        analysis_task="trend",
        time_like=True,
        rows=61,
        series_count=1,
    )
    assert skill.matches(
        user_prompt="帮我看看618大促期间销售额的变化，把活动期在图上标出来", **common
    )
    assert not skill.matches(user_prompt="最近销售额趋势", **common)


async def test_retail_promotion_skill_is_selected_for_real_series(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="618大促日销售")
    )
    series = list(profile.series_catalog.series)[0]
    registry = get_skill_registry()

    selected = registry.select(
        plan={"chart_type": "Line", "analysis_task": "trend"},
        series=series,
        user_prompt="帮我看看618大促期间销售额的变化，把活动期在图上标出来",
    )
    assert any(skill.name == "retail-promotion" for skill in selected)

    plain = registry.select(
        plan={"chart_type": "Line", "analysis_task": "trend"},
        series=series,
        user_prompt="最近销售额趋势",
    )
    assert all(skill.name != "retail-promotion" for skill in plain)


def test_skill_body_requires_exact_markarea_alignment():
    body = (
        Path(__file__).resolve().parents[1] / "skills" / "retail-promotion" / "SKILL.md"
    ).read_text(encoding="utf-8")
    assert "markarea_opts" in body
    assert "opts.MarkAreaItem" in body
    assert "x=(start.strftime" in body
    assert "逐字一致" in body
    assert "活动日期只能来自数据标记或用户明确" in body
    assert "2026-06-18" not in body
