"""编辑代码重渲染端到端回归（真实模型）。

真实生成一张图 → 用生成的自包含代码**原样**重执行（应登记 v1）→
编辑代码后再重执行（应登记 v2）→ 坏代码重执行（应失败并落盘 failed 代码）。

默认测试集排除 needs_llm；显式运行：

    .venv/Scripts/python.exe -m pytest tests/test_file/test_rerun_e2e.py \
        -o addopts="" -m "needs_llm and integration" -q -s

验收口径（FR-61 后半 + FR-30 可追溯）：

- 重执行不调用模型（agent_logs 注明"不调用模型"），产物 HTML 可打开；
- 每次重执行在 assets.json 追加版本记录（origin_chart_id 指向原图，原图保留）；
- 失败路径：错误回传到 failed_plans，failed 代码落盘，不影响已成功图表。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import service.pipeline.rerun_flow as rerun_flow_module
import service.runtime.chart_assets as chart_assets
from service.data_ingestion import DataSource, ingest
from service.pipeline.agent_pipeline import run_agent_pipeline
from service.pipeline.rerun_flow import rerun_chart_code
from service.runtime.chart_assets import find_asset_by_chart_id, load_assets

pytestmark = [pytest.mark.needs_llm, pytest.mark.integration]


@pytest.fixture
def monthly_sales_csv(tmp_path: Path) -> Path:
    path = tmp_path / "月度销售.csv"
    path.write_text(
        "月份,销售额\n"
        "1月,1200\n2月,1350\n3月,1180\n4月,1500\n5月,1420\n6月,1600\n",
        encoding="utf-8",
    )
    return path


async def test_rerun_edited_code_end_to_end(
    real_agent, monthly_sales_csv: Path, tmp_path: Path, monkeypatch
):
    # --- 真实生成一张图（用户显式指定柱状图，规划确定性高）---
    profile = await ingest(DataSource(kind="file", path=str(monthly_sales_csv), name="月度销售"))
    assert profile.series_catalog is not None

    model_ = SimpleNamespace(
        user_prompt="用柱状图展示各月销售额",
        file_paths=[str(monthly_sales_csv)],
        config=None,
        mcp_prompt="",
        skill_prompt="",
        model_type="deepseek",
    )
    # 传 task_id：run_agent_pipeline 会注入 _task_id 上下文，
    # QueryEngine 的 token 用量应进 trace_store（AC-14 单任务 token 口径）
    task_id = "rerun_e2e_task"
    result = await run_agent_pipeline(real_agent, model_, profile, tmp_path, task_id=task_id)
    assert result["successful_charts"], "生成失败:\n" + "\n".join(result["agent_logs"][-8:])

    from service.monitoring.trace_store import trace_store

    token_totals = trace_store.get_tokens(task_id)
    assert int(token_totals.get("total_tokens") or 0) > 0, "任务级 token 汇总不应为空"
    assert int(token_totals.get("call_count") or 0) >= 2, "规划+生成至少两次模型调用"
    print(
        f"\n[task token] calls={token_totals.get('call_count')} "
        f"prompt={token_totals.get('total_prompt_tokens')} "
        f"completion={token_totals.get('total_completion_tokens')} "
        f"total={token_totals.get('total_tokens')}"
    )

    chart = result["successful_charts"][0]
    chart_id = Path(chart["chart_path"]).name
    asset = find_asset_by_chart_id(chart_id, charts_root=tmp_path)
    assert asset is not None, "生成结果未登记资产"

    original_code = Path(asset["code_path"]).read_text(encoding="utf-8")
    # rerun_flow 顶层绑定了默认 charts_root；测试指向 tmp_path
    real_find = chart_assets.find_asset_by_chart_id
    monkeypatch.setattr(
        rerun_flow_module, "find_asset_by_chart_id",
        lambda cid, charts_root=None: real_find(cid, charts_root or tmp_path),
    )

    # --- 1) 原样重执行：不调用模型，产 v1 ---
    r1 = await rerun_chart_code(chart_id, original_code, task_id="rerun_e2e_v1")
    assert r1["successful_charts"], "原样重执行失败:\n" + "\n".join(r1["agent_logs"][-5:])
    assert any("不调用模型" in log for log in r1["agent_logs"])
    v1 = Path(r1["successful_charts"][0]["chart_path"])
    assert v1.exists() and v1.name != chart_id, "重执行应产出新 HTML 而非覆盖原图"
    assert r1["successful_charts"][0]["plan"]["plan_id"].endswith("_edit1")

    assets = load_assets(tmp_path)
    rerun_records = [a for a in assets if a.get("rerun") == "edited_code"]
    assert len(rerun_records) == 1
    assert rerun_records[0]["origin_chart_id"] == chart_id
    assert rerun_records[0]["version"] == 1
    assert find_asset_by_chart_id(chart_id, charts_root=tmp_path) is not None, "原图资产应保留"

    # --- 2) 编辑代码后重执行：产 v2 ---
    edited_code = original_code + "\n# edited by rerun e2e\n"
    r2 = await rerun_chart_code(chart_id, edited_code, task_id="rerun_e2e_v2")
    assert r2["successful_charts"], "编辑后重执行失败:\n" + "\n".join(r2["agent_logs"][-5:])
    assert r2["successful_charts"][0]["plan"]["plan_id"].endswith("_edit2")
    v2 = Path(r2["successful_charts"][0]["chart_path"])
    assert v2.exists() and v2.name != v1.name
    assert len([a for a in load_assets(tmp_path) if a.get("rerun")]) == 2

    # --- 3) 坏代码：失败回传 + failed 代码落盘，已成功图表不受影响 ---
    bad_code = original_code + "\nraise RuntimeError('rerun e2e broken')\n"
    r3 = await rerun_chart_code(chart_id, bad_code, task_id="rerun_e2e_v3")
    assert not r3["successful_charts"]
    assert r3["failed_plans"] and "rerun e2e broken" in r3["failed_plans"][0]["error"]
    failed_files = list((tmp_path / "code").glob("code_*_edit3_failed.py"))
    assert failed_files, "失败代码应落盘供追溯"
    assert len([a for a in load_assets(tmp_path) if a.get("rerun")]) == 2, "失败不应登记资产"
