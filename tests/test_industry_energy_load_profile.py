"""能源日负荷曲线场景回归（无 LLM）：fixture 口径 + 多日对齐 + 技能命中。"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from service.data_ingestion import DataSource, ingest
from service.skills import get_skill_registry

pytestmark = pytest.mark.whitebox

FIXTURE_DIR = Path(__file__).resolve().parents[0] / "fixtures" / "industry" / "energy_load_profile"
CSV_PATH = FIXTURE_DIR / "hourly_load.csv"


@pytest.fixture(scope="module")
def raw_load() -> pd.DataFrame:
    return pd.read_csv(CSV_PATH, encoding="gbk")


def test_fixture_is_hourly_and_baseline_matches(raw_load: pd.DataFrame):
    assert (FIXTURE_DIR / "README.md").is_file()
    assert (FIXTURE_DIR / "make_hourly_load.py").is_file()
    assert list(raw_load.columns) == ["采集时间", "有功负荷", "温度"]
    assert len(raw_load) == 168
    assert int(raw_load["有功负荷"].sum()) == 81_721
    assert round(float(raw_load["有功负荷"].mean()), 2) == 486.43

    work = raw_load.copy()
    work["采集时间"] = pd.to_datetime(work["采集时间"])
    work["日期"] = work["采集时间"].dt.strftime("%Y-%m-%d")
    work["小时"] = work["采集时间"].dt.hour
    assert work["日期"].nunique() == 7
    assert work.groupby("日期").size().to_dict() == {
        f"2026-09-{day:02d}": 24 for day in range(1, 8)
    }

    # 周末整体负荷低于工作日
    weekday_avg = work[work["采集时间"].dt.weekday < 5]["有功负荷"].mean()
    weekend_avg = work[work["采集时间"].dt.weekday >= 5]["有功负荷"].mean()
    assert weekend_avg < weekday_avg


def test_multi_day_alignment_and_peak_valley_windows(raw_load: pd.DataFrame):
    work = raw_load.copy()
    work["采集时间"] = pd.to_datetime(work["采集时间"])
    work["日期"] = work["采集时间"].dt.strftime("%Y-%m-%d")
    work["小时"] = work["采集时间"].dt.hour
    wide = (
        work.pivot_table(
            index="小时", columns="日期", values="有功负荷", aggfunc="mean"
        )
        .reindex(range(24))
    )
    assert wide.shape == (24, 7)
    assert int(wide.isna().sum().sum()) == 0

    avg = wide.mean(axis=1)
    assert int(avg.idxmax()) == 17
    assert int(avg.idxmin()) == 0
    assert round(float(avg.max()), 2) == 729.14
    assert round(float(avg.min()), 2) == 268.29

    roll = avg.rolling(3).mean()
    peak_end = int(roll.idxmax())
    valley_end = int(roll.idxmin())
    peak = (max(0, peak_end - 2), peak_end)
    valley = (max(0, valley_end - 2), valley_end)
    assert peak == (17, 19)
    assert valley == (0, 2)


async def test_ingest_keeps_hourly_time_series(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="园区变压器负荷")
    )
    series = list(profile.series_catalog.series)
    assert len(series) == 1, [(s.name, s.column_label_columns) for s in series]

    spec = series[0]
    assert spec.axis_kind == "time_series"
    assert spec.row_label_column == "采集时间"
    assert list(spec.column_label_columns) == ["有功负荷", "温度"]
    shape = spec.extra_semantics.get("shape") or {}
    assert shape.get("time_like") is True
    assert shape.get("rows") == 168
    assert shape.get("measure_count") == 2

    df = pd.read_parquet(spec.data_path)
    assert list(df.columns) == ["采集时间", "有功负荷", "温度"]
    assert len(df) == 168
    assert int(df["有功负荷"].sum()) == 81_721


def test_energy_skill_is_keyword_gated_and_selected():
    registry = get_skill_registry()
    skill = registry.get("energy-load-profile")
    assert skill is not None
    assert skill.metadata.get("require_keywords") is True
    assert "Line" in (skill.metadata.get("chart_types") or [])
    assert skill.metadata.get("time_like") is True
    assert int(skill.metadata.get("min_rows") or 0) >= 48

    common = dict(
        chart_type="Line",
        analysis_task="trend",
        time_like=True,
        rows=168,
        series_count=1,
    )
    assert skill.matches(
        user_prompt="帮我看看这7天的日负荷曲线，标出高峰和低谷时段", **common
    )
    assert not skill.matches(user_prompt="最近销售额趋势", **common)


async def test_energy_skill_selected_for_real_series(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="园区变压器负荷")
    )
    series = list(profile.series_catalog.series)[0]
    registry = get_skill_registry()

    selected = registry.select(
        plan={"chart_type": "Line", "analysis_task": "trend"},
        series=series,
        user_prompt="帮我看看这7天的日负荷曲线，标出高峰和低谷时段",
    )
    assert any(skill.name == "energy-load-profile" for skill in selected)

    plain = registry.select(
        plan={"chart_type": "Line", "analysis_task": "trend"},
        series=series,
        user_prompt="最近销售额趋势",
    )
    assert all(skill.name != "energy-load-profile" for skill in plain)


def test_skill_body_requires_hour_pivot_and_markarea():
    body = (
        Path(__file__).resolve().parents[1]
        / "skills" / "energy-load-profile" / "SKILL.md"
    ).read_text(encoding="utf-8")
    assert "pivot_table" in body
    assert "reindex(range(24))" in body
    assert "markarea_opts" in body
    assert "rolling(3)" in body
    assert "end - 2" in body
    assert "fillna(0)" in body
    assert "温度" in body
