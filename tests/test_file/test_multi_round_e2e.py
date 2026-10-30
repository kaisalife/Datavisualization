"""多轮对话（AC-06）后端契约端到端回归（真实模型）。

前端「修改需求」策略 = 还原数据源 + 用户补全后的自包含修改指令，作为**新任务**
提交（后端无跨任务历史注入，属既定架构）。本用例把该两轮序列固化为可执行规格：

- 第 1 轮：「画各月销售额趋势」→ Line（时间序列）；
- 第 2 轮：同一数据源还原 + 改指令「用柱状图对比各区域的销售额」→ Bar，
  遵循新指令而不是延续第 1 轮的图型（AC-06：不要求用户重复完整描述，
  修改后的意图被准确执行）；
- 两轮任务各自登记资产，互不污染（会话隔离，FR-50）。

默认测试集排除 needs_llm；显式运行：

    .venv/Scripts/python.exe -m pytest tests/test_file/test_multi_round_e2e.py \
        -o addopts="" -m "needs_llm and integration" -q
"""
from __future__ import annotations

import random
from pathlib import Path
from types import SimpleNamespace

import pytest

from service.data_ingestion import DataSource, ingest
from service.pipeline.agent_pipeline import run_agent_pipeline

pytestmark = [pytest.mark.needs_llm, pytest.mark.integration]


@pytest.fixture
def monthly_region_csv(tmp_path: Path) -> Path:
    """明细长表：2025 年 12 个月 × 3 区域销售额（36 行）。"""
    rng = random.Random(7)
    regions = ["华东", "华南", "华北"]
    lines = ["月份,区域,销售额"]
    for month in range(1, 13):
        for region in regions:
            base = {"华东": 900, "华南": 700, "华北": 500}[region]
            lines.append(
                f"2025-{month:02d}月,{region},{base + rng.randint(-80, 120)}"
            )
    path = tmp_path / "月度区域销售.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _model(prompt: str, csv_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        user_prompt=prompt,
        file_paths=[str(csv_path)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )


async def test_two_round_modify_follows_new_instruction(
    real_agent, monthly_region_csv: Path, tmp_path: Path
):
    profile = await ingest(
        DataSource(kind="file", path=str(monthly_region_csv), name="月度区域销售")
    )
    assert profile.series_catalog is not None

    # ── 第 1 轮：趋势 ─────────────────────────────────────────
    r1 = await run_agent_pipeline(
        real_agent, _model("画各月销售额趋势", monthly_region_csv),
        profile, tmp_path, task_id=None, max_iterations=16,
    )
    assert r1["successful_charts"], "第 1 轮失败:\n" + "\n".join(r1["agent_logs"][-8:])
    r1_types = {
        str((c.get("plan") or {}).get("chart_type", "")).lower()
        for c in r1["successful_charts"]
    }
    assert r1_types & {"line", "area"}, f"第 1 轮趋势语义应出 Line/Area: {r1_types}"

    # ── 第 2 轮：同数据源 + 修改指令（前端还原后的自包含表述）──
    r2 = await run_agent_pipeline(
        real_agent,
        _model("用柱状图对比各区域的销售额", monthly_region_csv),
        profile, tmp_path, task_id=None, max_iterations=16,
    )
    assert r2["successful_charts"], "第 2 轮失败:\n" + "\n".join(r2["agent_logs"][-8:])
    r2_types = {
        str((c.get("plan") or {}).get("chart_type", "")).lower()
        for c in r2["successful_charts"]
    }
    assert r2_types & {"bar"}, f"第 2 轮点名柱状图应出 Bar: {r2_types}"

    # ── 会话隔离：两轮产物分属不同输出集，互不覆盖 ─────────────
    r1_files = {Path(c["chart_path"]).name for c in r1["successful_charts"]}
    r2_files = {Path(c["chart_path"]).name for c in r2["successful_charts"]}
    assert r1_files and r2_files
    assert r1_files != r2_files or not (r1_files & r2_files), "两轮产物不应互相覆盖"
