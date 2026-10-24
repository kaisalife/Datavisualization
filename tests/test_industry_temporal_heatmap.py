"""时段×星期热力矩阵场景回归（无 LLM）：fixture 口径 + 接入形态 + 技能命中。

数据与验收基准见 tests/fixtures/industry/temporal_heatmap/README.md；
真模型 e2e 在 tests/test_file/test_industry_e2e.py（needs_llm）。
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import pytest

from service.data_ingestion import DataSource, ingest
from service.skills import get_skill_registry

pytestmark = pytest.mark.whitebox

FIXTURE_DIR = Path(__file__).resolve().parents[0] / "fixtures" / "industry" / "temporal_heatmap"
CSV_PATH = FIXTURE_DIR / "traffic_week_hour.csv"
WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
HOURS = [f"{hour:02d}时" for hour in range(8, 20)]


def _column(df: pd.DataFrame, keyword: str) -> str:
    for name in df.columns:
        if keyword in str(name):
            return str(name)
    raise AssertionError(f"缺少列: {keyword} in {list(df.columns)}")


@pytest.fixture(scope="module")
def raw_log() -> pd.DataFrame:
    return pd.read_csv(CSV_PATH, encoding="gbk")


def test_fixture_is_realistic(raw_log: pd.DataFrame):
    assert (FIXTURE_DIR / "README.md").is_file()
    assert (FIXTURE_DIR / "make_traffic_week_hour.py").is_file()

    assert len(raw_log) == 28 * 12
    assert list(raw_log.columns) == ["日期", "小时", "站点", "进站客流", "数据来源"]
    assert raw_log["日期"].nunique() == 28
    assert raw_log["小时"].nunique() == 12
    assert raw_log["站点"].nunique() == 1
    assert raw_log["数据来源"].nunique() == 1
    # 周六 10 时设备检修：4 个缺失，不是 0
    missing = raw_log[raw_log["进站客流"].astype(str) == "—"]
    assert len(missing) == 4
    assert set(missing["小时"]) == {"10时"}
    assert all(pd.to_datetime(missing["日期"]).dt.weekday == 5)


def test_business_matrix_baseline(raw_log: pd.DataFrame):
    work = raw_log.copy()
    work["进站客流"] = pd.to_numeric(work["进站客流"], errors="coerce")
    work["星期"] = pd.to_datetime(work["日期"]).dt.weekday.map(dict(enumerate(WEEKDAYS)))

    matrix = (
        work.groupby(["星期", "小时"])["进站客流"]
        .mean()
        .unstack("小时")
        .reindex(WEEKDAYS)
        .reindex(columns=HOURS)
    )

    assert matrix.shape == (7, 12)
    assert matrix.isna().sum().sum() == 1
    assert pd.isna(matrix.loc["周六", "10时"])
    # 工作日双高峰：18 时最高；周末午后高峰：14 时最高
    assert matrix.loc["周三"].idxmax() == "18时"
    assert matrix.loc["周六"].idxmax() == "14时"
    assert matrix.loc["周日"].idxmax() == "14时"
    assert matrix.loc["周三", "18时"] == pytest.approx(2197.0, abs=0.1)
    assert matrix.loc["周六", "14时"] == pytest.approx(2037.8, abs=0.1)
    assert matrix.max().max() == pytest.approx(2211.0, abs=0.1)
    # 空 bucket 不能是 0（NaN 是缺失，不是真实零）
    assert not (matrix == 0).any().any()


async def test_ingest_produces_date_hour_wide_series(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="人民广场站客流")
    )
    series = list(profile.series_catalog.series)
    assert len(series) == 1, [(s.name, s.column_label_columns) for s in series]

    spec = series[0]
    assert spec.axis_kind == "time_series"
    assert spec.row_label_column == "日期"
    assert list(spec.column_label_columns) == HOURS
    shape = spec.extra_semantics.get("shape") or {}
    assert shape.get("time_like") is True
    assert shape.get("rows") == 28
    assert shape.get("measure_count") == 12
    assert shape.get("numeric_columns") == HOURS

    df = pd.read_parquet(spec.data_path)
    assert list(df.columns) == ["日期", *HOURS]
    assert len(df) == 28
    # 接入层透视必须保留空 bucket 为 NaN，不能变成 0
    missing = df[pd.to_datetime(df["日期"]).dt.weekday == 5]
    assert missing["10时"].isna().all()
    assert shape.get("value_min", 0) > 0


def test_heatmap_skill_is_keyword_gated_and_selected():
    registry = get_skill_registry()
    skill = registry.get("temporal-heatmap")
    assert skill is not None
    assert skill.metadata.get("require_keywords") is True
    assert "Heatmap" in (skill.metadata.get("chart_types") or [])

    common = dict(
        chart_type="Heatmap",
        analysis_task="relationship",
        time_like=True,
        rows=28,
        series_count=12,
    )
    assert skill.matches(
        user_prompt="工作日和周末的客流高峰在哪些时段？想看看时段热力分布", **common
    )
    assert not skill.matches(user_prompt="各城市销售额排行", **common)


def test_heatmap_skill_body_uses_real_api():
    body = (Path(__file__).resolve().parents[1] / "skills" / "temporal-heatmap" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    code_blocks = "\n".join(
        match.group(1) for match in re.finditer(r"```python(.*?)```", body, re.S)
    )
    assert "from pyecharts.charts import HeatMap" in code_blocks
    assert ".add_xaxis(" in code_blocks
    assert ".add_yaxis(" in code_blocks
    assert "visualmap_opts" in code_blocks
    assert "HeatMap.add(" not in code_blocks
    # 空 bucket 不能补 0
    assert "fillna(0)" not in code_blocks
