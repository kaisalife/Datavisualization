"""规划层稳健性扫描（真实模型）：同一业务意图的多种问法 → 分析角度（family）必须稳定。

开题点名要解决"图表类型匹配不合理"：用户不会都用标准措辞描述需求。
本扫描对同一数据集用多种业务化问法（不给图型答案，考验规划器自主选型），
断言落到**分析角度家族**（trend/comparison/...）而不是具体图型——
Line/Area 都算趋势、Bar/Pie 的构成细分不算偏差。

默认测试集排除 needs_llm；显式运行：

    .venv/Scripts/python.exe -m pytest tests/test_file/test_planner_stability_e2e.py \
        -o addopts="" -m "needs_llm and integration" -q

失败即规划层对问法敏感，需要修 prompt/推荐规则（而不是放宽断言）。
"""
from __future__ import annotations

import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from service.data_ingestion import DataSource, ingest
from service.pipeline.agent_pipeline import run_agent_pipeline
from service.pipeline.chart_recommend import chart_family

pytestmark = [pytest.mark.needs_llm, pytest.mark.integration]


@pytest.fixture(scope="module")
def monthly_trend_csv(tmp_path_factory) -> Path:
    """12 个月单指标时间序列（无区域维度，趋势语义明确）。"""
    rng = random.Random(21)
    tmp_path = tmp_path_factory.mktemp("trend")
    lines = ["月份,销售额"]
    for month in range(1, 13):
        lines.append(f"2025-{month:02d}月,{1000 + month * 50 + rng.randint(-60, 60)}")
    path = tmp_path / "月度销售额.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


_TREND_PHRASINGS = [
    "看看这一年的销售额走势",
    "帮我分析下销售额随时间的变化情况",
    "月度销售额的数据给我展示一下变化趋势",
]


@pytest.mark.parametrize("prompt", _TREND_PHRASINGS, ids=["口语走势", "随时间变化", "展示变化趋势"])
async def test_trend_intent_family_stability(
    real_agent, monthly_trend_csv: Path, tmp_path: Path, prompt: str
):
    profile = await ingest(
        DataSource(kind="file", path=str(monthly_trend_csv), name="月度销售额")
    )
    model_ = SimpleNamespace(
        user_prompt=prompt,
        file_paths=[str(monthly_trend_csv)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )
    result = await run_agent_pipeline(
        real_agent, model_, profile, tmp_path, task_id=None, max_iterations=16
    )
    logs = result["agent_logs"]
    assert result["successful_charts"], f"问法 {prompt!r} 未出图:\n" + "\n".join(logs[-8:])

    first_plan = result["successful_charts"][0].get("plan") or {}
    family = chart_family(first_plan.get("chart_type", ""))
    assert family == "trend", (
        f"问法 {prompt!r} 被规划成 {first_plan.get('chart_type')}（{family}），"
        f"时间序列单指标应稳定落在趋势家族\n" + "\n".join(logs[-8:])
    )
