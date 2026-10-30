"""金融组合场景回归（无 LLM）：净值口径 + 收益/回撤/相关性基准 + 技能命中。"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from service.data_ingestion import DataSource, ingest
from service.skills import get_skill_registry

pytestmark = pytest.mark.whitebox

FIXTURE_DIR = Path(__file__).resolve().parents[0] / "fixtures" / "industry" / "finance_portfolio"
CSV_PATH = FIXTURE_DIR / "portfolio_nav.csv"

ASSETS = ["沪深300", "中证500", "债券", "黄金"]
CORR = [
    [1.0000, 0.8087, 0.0565, 0.0290],
    [0.8087, 1.0000, 0.1321, 0.0000],
    [0.0565, 0.1321, 1.0000, 0.0581],
    [0.0290, 0.0000, 0.0581, 1.0000],
]


@pytest.fixture(scope="module")
def raw_nav() -> pd.DataFrame:
    return pd.read_csv(CSV_PATH, encoding="gbk")


def test_fixture_is_portfolio_nav_and_baseline_matches(raw_nav: pd.DataFrame):
    assert (FIXTURE_DIR / "README.md").is_file()
    assert (FIXTURE_DIR / "make_portfolio_nav.py").is_file()
    assert list(raw_nav.columns) == ["日期", "沪深300", "中证500", "债券", "黄金", "等权组合"]
    assert len(raw_nav) == 130
    assert raw_nav["日期"].is_unique

    expected = {
        "沪深300": (1.1785, 17.85, -10.84),
        "中证500": (1.1152, 11.52, -15.37),
        "债券": (1.0431, 4.31, -2.40),
        "黄金": (1.2055, 20.55, -13.12),
        "等权组合": (1.1384, 13.84, -5.55),
    }
    for col, (final, total_return, max_dd) in expected.items():
        series = raw_nav[col]
        assert round(float(series.iloc[-1]), 4) == final
        assert round(float((series.iloc[-1] - 1) * 100), 2) == total_return
        drawdown = series / series.cummax() - 1
        assert round(float(drawdown.min() * 100), 2) == max_dd


def test_returns_drawdown_and_correlation_baseline(raw_nav: pd.DataFrame):
    nav = raw_nav.set_index("日期")
    returns = nav[ASSETS].pct_change().dropna()
    assert returns.shape == (129, 4)
    portfolio_returns = nav["等权组合"].pct_change().dropna()
    assert round(float(portfolio_returns.mean() * 100), 4) == 0.1023

    corr = returns.corr().round(4)
    for i, left in enumerate(ASSETS):
        for j, right in enumerate(ASSETS):
            assert round(float(corr.loc[left, right]), 4) == CORR[i][j]

    bins = min(10, max(4, int(len(portfolio_returns) ** 0.5)))
    counts, edges = pd.cut(portfolio_returns, bins=bins, retbins=True)
    freq = pd.cut(portfolio_returns, bins=edges).value_counts().sort_index().tolist()
    assert bins == 10
    assert len(freq) == 10
    assert sum(freq) == 129
    assert freq == [4, 6, 18, 38, 31, 13, 14, 3, 1, 1]


async def test_ingest_keeps_portfolio_nav_time_series(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="组合净值")
    )
    series = list(profile.series_catalog.series)
    assert len(series) == 1, [(s.name, s.column_label_columns) for s in series]

    spec = series[0]
    assert spec.axis_kind == "time_series"
    assert spec.row_label_column == "日期"
    assert list(spec.column_label_columns) == ["沪深300", "中证500", "债券", "黄金", "等权组合"]
    shape = spec.extra_semantics.get("shape") or {}
    assert shape.get("time_like") is True
    assert shape.get("rows") == 130
    assert shape.get("measure_count") == 5

    df = pd.read_parquet(spec.data_path)
    assert list(df.columns) == ["日期", "沪深300", "中证500", "债券", "黄金", "等权组合"]
    assert len(df) == 130


def test_finance_skill_is_keyword_gated_and_selected():
    registry = get_skill_registry()
    skill = registry.get("finance-portfolio")
    assert skill is not None
    assert skill.metadata.get("require_keywords") is True
    types = set(skill.metadata.get("chart_types") or [])
    assert {"Histogram", "Area", "Heatmap"}.issubset(types)
    assert skill.metadata.get("time_like") is True

    common = dict(
        chart_type="Histogram",
        analysis_task="distribution",
        time_like=True,
        rows=130,
        series_count=1,
    )
    assert skill.matches(
        user_prompt="帮我分析这个组合的收益分布、最大回撤和资产相关性", **common
    )
    assert not skill.matches(user_prompt="最近销售额趋势", **common)


async def test_finance_skill_selected_for_real_series(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="组合净值")
    )
    series = list(profile.series_catalog.series)[0]
    registry = get_skill_registry()

    selected = registry.select(
        plan={"chart_type": "Histogram", "analysis_task": "distribution"},
        series=series,
        user_prompt="帮我分析这个组合的收益分布、最大回撤和资产相关性",
    )
    assert any(skill.name == "finance-portfolio" for skill in selected)

    plain = registry.select(
        plan={"chart_type": "Histogram", "analysis_task": "distribution"},
        series=series,
        user_prompt="最近销售额趋势",
    )
    assert all(skill.name != "finance-portfolio" for skill in plain)


def test_skill_body_uses_returns_drawdown_and_correlation_apis():
    body = (
        Path(__file__).resolve().parents[1]
        / "skills" / "finance-portfolio" / "SKILL.md"
    ).read_text(encoding="utf-8")
    assert "pct_change" in body
    assert "cummax" in body
    assert "HeatMap" in body
    assert "[i, j, float(corr.iloc[i, j])]" in body
    assert "visualmap_opts" in body
    assert "areastyle_opts" in body
    assert "不要直接对净值水平求相关" in body
    assert "不要把累计收益叫回撤" in body
