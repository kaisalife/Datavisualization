"""HR 薪酬分布场景回归（无 LLM）：fixture 口径 + 接入形态 + 技能命中。"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from service.data_ingestion import DataSource, ingest
from service.skills import get_skill_registry

pytestmark = pytest.mark.whitebox

FIXTURE_DIR = Path(__file__).resolve().parents[0] / "fixtures" / "industry" / "hr_compensation"
CSV_PATH = FIXTURE_DIR / "employee_salary.csv"

DEPTS = ["研发", "销售", "市场", "职能"]
COUNTS = {"研发": 40, "销售": 30, "市场": 25, "职能": 25}
SUMMARY = {
    "研发": [3500.0, 12648.75, 17952.0, 25882.0, 60000.0],
    "销售": [3500.0, 9511.0, 14582.0, 21132.0, 48000.0],
    "市场": [7795.0, 8830.0, 12861.0, 17139.0, 20476.0],
    "职能": [7335.0, 8110.0, 10566.0, 16093.0, 30000.0],
}


@pytest.fixture(scope="module")
def raw_salary() -> pd.DataFrame:
    return pd.read_csv(CSV_PATH, encoding="gbk")


def test_fixture_is_employee_level_and_baseline_matches(raw_salary: pd.DataFrame):
    assert (FIXTURE_DIR / "README.md").is_file()
    assert (FIXTURE_DIR / "make_employee_salary.py").is_file()
    assert list(raw_salary.columns) == ["员工编号", "部门", "职级", "月薪", "年度奖金", "司龄"]
    assert len(raw_salary) == 120
    assert raw_salary["员工编号"].is_unique
    assert raw_salary["部门"].nunique() == 4
    assert raw_salary["部门"].value_counts().to_dict() == COUNTS
    assert int(raw_salary["月薪"].sum()) == 1_910_470
    assert float(raw_salary["月薪"].median()) == 14_320.0


def test_department_boxplot_five_number_summary(raw_salary: pd.DataFrame):
    stats = {}
    for dept, group in raw_salary.groupby("部门"):
        q1, median, q3 = group["月薪"].quantile([0.25, 0.5, 0.75])
        stats[dept] = [
            float(group["月薪"].min()),
            round(float(q1), 2),
            float(median),
            float(q3),
            float(group["月薪"].max()),
        ]
    assert stats == SUMMARY

    order = sorted(SUMMARY, key=lambda d: SUMMARY[d][2], reverse=True)
    assert order == ["研发", "销售", "市场", "职能"]

    # 每个部门按 1.5×IQR 统计离群点：研发/销售/职能各 1 个，市场 0 个
    outlier_counts = {}
    for dept, group in raw_salary.groupby("部门"):
        q1, q3 = group["月薪"].quantile([0.25, 0.75])
        iqr = q3 - q1
        low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        outlier_counts[dept] = int(
            ((group["月薪"] < low) | (group["月薪"] > high)).sum()
        )
    assert outlier_counts == {"研发": 1, "销售": 1, "市场": 0, "职能": 1}
    peak = raw_salary.loc[raw_salary["月薪"].idxmax()]
    assert peak["员工编号"] == "E0004"
    assert int(peak["月薪"]) == 60000


async def test_ingest_keeps_raw_employee_rows_and_group_column(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="员工薪酬明细")
    )
    series = list(profile.series_catalog.series)
    assert len(series) == 1, [(s.name, s.column_label_columns) for s in series]

    spec = series[0]
    assert spec.axis_kind == "categorical_comparison"
    assert spec.row_label_column == "部门"
    assert list(spec.column_label_columns) == ["月薪", "年度奖金", "司龄"]
    shape = spec.extra_semantics.get("shape") or {}
    assert shape.get("time_like") is False
    assert shape.get("rows") == 120
    assert shape.get("row_labels") == 4
    assert shape.get("measure_count") == 3

    df = pd.read_parquet(spec.data_path)
    assert list(df.columns) == ["部门", "月薪", "年度奖金", "司龄"]
    assert len(df) == 120
    assert int(df["月薪"].sum()) == 1_910_470


def test_hr_skill_is_keyword_gated_and_selected():
    registry = get_skill_registry()
    skill = registry.get("hr-compensation")
    assert skill is not None
    assert skill.metadata.get("require_keywords") is True
    assert "Boxplot" in (skill.metadata.get("chart_types") or [])
    assert skill.metadata.get("time_like") is False
    assert int(skill.metadata.get("min_rows") or 0) >= 20

    common = dict(
        chart_type="Boxplot",
        analysis_task="distribution",
        time_like=False,
        rows=120,
        series_count=1,
    )
    assert skill.matches(
        user_prompt="帮我看看各部门的月薪分布和异常值，重点看中位数和波动", **common
    )
    assert not skill.matches(user_prompt="各部门销售额排行", **common)


async def test_hr_skill_selected_for_real_series(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="员工薪酬明细")
    )
    series = list(profile.series_catalog.series)[0]
    registry = get_skill_registry()

    selected = registry.select(
        plan={"chart_type": "Boxplot", "analysis_task": "distribution"},
        series=series,
        user_prompt="帮我看看各部门的月薪分布和异常值，重点看中位数和波动",
    )
    assert any(skill.name == "hr-compensation" for skill in selected)

    plain = registry.select(
        plan={"chart_type": "Boxplot", "analysis_task": "distribution"},
        series=series,
        user_prompt="各部门销售额排行",
    )
    assert all(skill.name != "hr-compensation" for skill in plain)


def test_skill_body_uses_correct_boxplot_scatter_pattern():
    body = (
        Path(__file__).resolve().parents[1] / "skills" / "hr-compensation" / "SKILL.md"
    ).read_text(encoding="utf-8")
    assert "Boxplot.prepare_data" in body
    assert "add_xaxis([])" in body
    assert 'scatter.options["xAxis"][0]["data"] = order' in body
    assert "自动 `zip`" in body
    assert "不要先 groupby 求均值" in body
    assert "年度奖金" in body
