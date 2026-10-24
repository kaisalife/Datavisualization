"""转化漏斗场景回归（无 LLM）：fixture 口径 + 接入形态 + 技能命中。

数据与验收基准见 tests/fixtures/industry/funnel_conversion/README.md；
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

FIXTURE_DIR = Path(__file__).resolve().parents[0] / "fixtures" / "industry" / "funnel_conversion"
CSV_PATH = FIXTURE_DIR / "signup_funnel.csv"
STAGES = [("访问", 120_000), ("注册", 48_000), ("激活", 21_600), ("下单", 6_480), ("支付", 4_860)]


@pytest.fixture(scope="module")
def raw_funnel() -> pd.DataFrame:
    return pd.read_csv(CSV_PATH, encoding="gbk")


def test_fixture_is_realistic_and_baseline_matches(raw_funnel: pd.DataFrame):
    assert (FIXTURE_DIR / "README.md").is_file()
    assert (FIXTURE_DIR / "make_signup_funnel.py").is_file()

    assert list(raw_funnel.columns) == ["环节", "到达人数"]
    assert list(zip(raw_funnel["环节"], raw_funnel["到达人数"])) == STAGES
    # 严格递减，保持业务顺序
    assert raw_funnel["到达人数"].tolist() == sorted(raw_funnel["到达人数"], reverse=True)
    overall = raw_funnel["到达人数"].iloc[-1] / raw_funnel["到达人数"].iloc[0] * 100
    assert round(float(overall), 2) == 4.05
    step = (
        raw_funnel["到达人数"].iloc[1:] / raw_funnel["到达人数"].iloc[:-1].to_numpy() * 100
    )
    assert [round(float(v), 1) for v in step] == [40.0, 45.0, 30.0, 75.0]


async def test_ingest_keeps_ordered_stage_series(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="注册转化环节")
    )
    series = list(profile.series_catalog.series)
    assert len(series) == 1, [(s.name, s.column_label_columns) for s in series]

    spec = series[0]
    assert spec.axis_kind == "categorical_comparison"
    assert spec.row_label_column == "环节"
    assert list(spec.column_label_columns) == ["到达人数"]
    shape = spec.extra_semantics.get("shape") or {}
    assert shape.get("time_like") is False
    assert shape.get("rows") == 5
    assert shape.get("measure_count") == 1

    df = pd.read_parquet(spec.data_path)
    assert list(df.columns) == ["环节", "到达人数"]
    assert list(zip(df["环节"], df["到达人数"])) == STAGES


def test_funnel_skill_is_keyword_gated_and_selected():
    registry = get_skill_registry()
    skill = registry.get("funnel-conversion")
    assert skill is not None
    assert skill.metadata.get("require_keywords") is True
    assert "Funnel" in (skill.metadata.get("chart_types") or [])

    common = dict(
        chart_type="Funnel",
        analysis_task="composition",
        time_like=False,
        rows=5,
        series_count=1,
    )
    assert skill.matches(
        user_prompt="帮我分析从访问到支付的转化情况，看看每个环节流失了多少", **common
    )
    assert not skill.matches(user_prompt="各城市销售额排行", **common)


def test_funnel_skill_body_preserves_order_and_scale():
    body = (Path(__file__).resolve().parents[1] / "skills" / "funnel-conversion" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    code_blocks = "\n".join(
        match.group(1) for match in re.finditer(r"```python(.*?)```", body, re.S)
    )
    assert "from pyecharts.charts import Funnel" in code_blocks
    assert 'sort_="none"' in code_blocks
    assert "max_=top" in code_blocks
    assert "warnings.warn" in code_blocks
    assert "reversal_axis()" not in code_blocks
    assert "Funnel.add(" not in code_blocks
