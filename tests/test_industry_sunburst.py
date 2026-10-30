"""层级构成旭日图（hierarchy-sunburst）场景回归（无 LLM）。

fixture 口径 + 宽表建树范式实跑 + 技能命中 + Sunburst schema/守护同步 + prompt 契约。
数据与验收基准见 tests/fixtures/industry/hierarchy_sunburst/README.md；
真模型 e2e 在 tests/test_file/test_industry_e2e.py（needs_llm）。
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import pytest

from service.data_ingestion import DataSource, ingest
from service.pipeline.chart_data_check import chart_type_mismatch, summarize_chart_options
from service.skills import get_skill_registry

pytestmark = pytest.mark.whitebox

FIXTURE_DIR = Path(__file__).resolve().parents[0] / "fixtures" / "industry" / "hierarchy_sunburst"
CSV_PATH = FIXTURE_DIR / "部门预算.csv"
SUBJECTS = ["人力成本", "设备采购", "差旅费", "培训费"]
SKILL_BODY = (Path(__file__).resolve().parents[1] / "skills" / "hierarchy-sunburst" / "SKILL.md").read_text(
    encoding="utf-8"
)


@pytest.fixture(scope="module")
def budget() -> pd.DataFrame:
    return pd.read_csv(CSV_PATH, encoding="gbk")


# ── fixture 口径 ──────────────────────────────────────────────


def test_fixture_is_realistic_and_baseline_matches(budget: pd.DataFrame):
    assert (FIXTURE_DIR / "README.md").is_file()
    assert (FIXTURE_DIR / "make_department_budget.py").is_file()

    assert list(budget.columns) == ["部门", *SUBJECTS]
    assert budget["部门"].tolist() == ["研发部", "市场部", "销售部", "售后部", "行政部"]
    assert round(float(budget[SUBJECTS].to_numpy().sum()), 1) == 1976.0
    assert float(budget.loc[budget["部门"] == "研发部", "人力成本"].iloc[0]) == 480.0
    # 0 值陷阱：行政部培训费
    assert float(budget.loc[budget["部门"] == "行政部", "培训费"].iloc[0]) == 0.0


# ── 接入形态：宽表层级被 series 契约完整承载 ──────────────────


async def test_ingest_keeps_wide_hierarchy_shape(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="部门预算")
    )
    series = list(profile.series_catalog.series)
    assert len(series) == 1, [(s.name, s.column_label_columns) for s in series]

    spec = series[0]
    assert spec.axis_kind == "categorical_comparison"
    assert spec.row_label_column == "部门"
    assert list(spec.column_label_columns) == SUBJECTS

    df = pd.read_parquet(spec.data_path)
    assert list(df.columns) == ["部门", *SUBJECTS]  # 父级 + 全部子级列都在


# ── 技能正文范式实跑：宽表 → 嵌套树（含 0 值剔除） ────────────


def test_skill_body_builds_tree_from_wide_table(budget: pd.DataFrame):
    """技能正文的建树范式必须能在 fixture 上实跑出正确的树。"""
    blocks = re.findall(r"```python(.*?)```", SKILL_BODY, re.S)
    build_blocks = [b for b in blocks if '"children"' in b and 'df.columns[0]' in b]
    assert build_blocks, "技能正文缺少可执行的建树范式代码块"

    ns: dict = {"df": budget.copy()}
    exec(compile(build_blocks[0], "<skill>", "exec"), ns)
    tree = ns["tree"]

    by_name = {node["name"]: node for node in tree}
    assert set(by_name) == {"研发部", "市场部", "销售部", "售后部", "行政部"}

    rd = by_name["研发部"]
    assert set(rd) == {"name", "children"}  # 父级节点不带 value
    rd_children = {c["name"]: c["value"] for c in rd["children"]}
    assert rd_children["人力成本"] == 480.0

    # 0 值剔除：行政部只有 3 个子级，培训费不出现
    admin = by_name["行政部"]
    admin_children = {c["name"] for c in admin["children"]}
    assert admin_children == {"人力成本", "设备采购", "差旅费"}
    assert "培训费" not in admin_children

    # 全树无 0/负值
    for node in tree:
        for child in node["children"]:
            assert child["value"] > 0, child


def test_map_skill_style_body_contract():
    code_blocks = "\n".join(
        match.group(1) for match in re.finditer(r"```python(.*?)```", SKILL_BODY, re.S)
    )
    assert "from pyecharts.charts import Sunburst" in code_blocks
    assert 'radius=["12%", "88%"]' in code_blocks
    assert 'formatter="{b}"' in code_blocks
    assert "groupby" in SKILL_BODY  # 同名父级先聚合（范式说明）
    # 长表两级明确回退，不写 df["子类"] 的臆造访问
    assert "两级长表" in SKILL_BODY


# ── 技能命中 ──────────────────────────────────────────────────


def test_sunburst_skill_is_keyword_gated_and_selected():
    registry = get_skill_registry()
    skill = registry.get("hierarchy-sunburst")
    assert skill is not None
    assert skill.metadata.get("require_keywords") is True
    assert "Sunburst" in (skill.metadata.get("chart_types") or [])

    common = dict(
        chart_type="Sunburst",
        analysis_task="composition",
        time_like=False,
        rows=5,
        series_count=1,
    )
    assert skill.matches(user_prompt="用旭日图展示各部门的费用构成", **common)
    assert skill.matches(user_prompt="看下预算树里每个部门的钱花在哪，要层级构成", **common)
    assert not skill.matches(user_prompt="各产品销售额占比", **common)  # 无层级语义 → Pie/Treemap
    assert not skill.matches(user_prompt="按月份画销售额趋势", **common)


# ── schema / 守护层 / prompt 同步 ─────────────────────────────


def test_sunburst_schema_and_guard_sync():
    """真机教训（Map 轮）：所有类型枚举必须与 ChartType 同步。"""
    from Entity.plan_models import ChartPlan
    from service.pipeline.chart_recommend import chart_family
    from service.pipeline.plan_validator import CHART_TYPE_WHITELIST

    plan = ChartPlan(
        plan_id="1", chart_type="Sunburst", series_id="t.部门",
        x_axis="部门", y_axis=SUBJECTS,
    )
    assert plan.chart_type == "Sunburst"
    assert "sunburst" in CHART_TYPE_WHITELIST
    assert chart_family("Sunburst") == "composition"  # 构成家族，守护层可保留/转换

    from prompts.agent_planning_prompt import planning_system_prompt

    assert "Sunburst" in planning_system_prompt


def test_sunburst_series_type_matches_data_check():
    options = {
        "series": [{
            "type": "sunburst",
            "radius": ["12%", "88%"],
            "data": [{"name": "研发部", "children": [{"name": "人力成本", "value": 480.0}]}],
        }]
    }
    summary = summarize_chart_options(options)
    assert chart_type_mismatch(summary, "Sunburst") is None
    bar_summary = summarize_chart_options({"series": [{"type": "bar", "data": []}]})
    assert chart_type_mismatch(bar_summary, "Sunburst") is not None


def test_generate_prompt_explains_sunburst_tree_and_zero_removal():
    from prompts.chart_gen_prompt import agent_generate_chart_prompt

    assert "from pyecharts.charts import Sunburst" in agent_generate_chart_prompt
    assert '"children"' in agent_generate_chart_prompt
    assert 'radius=["12%", "88%"]' in agent_generate_chart_prompt
    assert "负值/0 值必须剔除" in agent_generate_chart_prompt


def test_diversify_keeps_explicit_sunburst_plan(tmp_path: Path):
    """点名'旭日图'时 Sunburst（other 家族）不被守护层改造成 Pie/Bar。"""
    from service.data_ingestion.series.models import SemanticSeries, SeriesCatalog
    from service.pipeline.chart_recommend import diversify_plans

    df = pd.read_csv(CSV_PATH, encoding="gbk")
    df.to_parquet(tmp_path / "budget.parquet", index=False)
    series = SemanticSeries(
        series_id="部门预算.部门", name="部门预算.部门",
        axis_kind="categorical_comparison", row_label_column="部门",
        column_label_columns=SUBJECTS,
        data_path=str(tmp_path / "budget.parquet"),
        source_table="t", description="部门预算",
        extra_semantics={"shape": {
            "shape_version": 1, "rows": 5, "row_labels": 5,
            "measure_count": 4, "time_like": False, "non_negative": True,
        }},
    )
    catalog = SeriesCatalog(datasets_dir=str(tmp_path), series=[series])

    plans = [{
        "plan_id": "1", "plan_name": "费用构成", "chart_type": "Sunburst",
        "chart_title": "各部门费用构成", "series_id": "部门预算.部门",
        "x_axis": "部门", "y_axis": SUBJECTS, "use_column_names": True,
        "execution_order": 1,
    }]
    logs: list[str] = []
    selected = diversify_plans(
        plans, catalog, "用旭日图展示各部门的费用构成", agent_logs=logs,
    )

    assert len(selected) == 1
    assert str(selected[0].get("chart_type")).lower() == "sunburst", (selected, logs)
