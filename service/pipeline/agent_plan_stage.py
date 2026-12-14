"""agent 流水线 · 图表规划阶段（v4 series 化）。

主路径：arun_with_tools 会话 —— agent 用 4 个工具自主浏览语义 series、
采样验证、逐个 create_plan 提交；守护层即时校验，plans 收于会话状态。
回退：会话异常 / 无目录 / 零 plan 时退回旧的一次 LLM 调用规划（chart_designer）。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from prompts.agent_planning_prompt import build_planning_prompt
from service.monitoring.stage_timer import stage_timer
from service.observability import get_logger
from service.pipeline.chart_recommend import (
    build_deterministic_plans,
    diversify_plans,
    requested_chart_count,
)
from service.pipeline.plan_state import PlanSessionState
from service.pipeline.plan_toolpool import build_plan_tool_pool
from service.skills import get_skill_registry

logger = get_logger(__name__)

PLAN_MAX_ITERATIONS = 20


def _plan_workflow_steps(catalog) -> str | None:
    """小目录时返回精简工作流，省掉必然无收获的 list_series 轮次。

    只在 series 数量很少（<=2）时启用：此时索引已完整列出全部系列，
    再调用 list_series 只是重复上下文。多系列/宽表仍走默认流程。
    """
    if catalog is None:
        return None
    try:
        count = len(catalog.series or [])
    except Exception:
        return None
    if count < 1 or count > 2:
        return None
    return (
        f"1. 下方 series 索引已列出全部 {count} 条可用系列，无需再调用 list_series\n"
        "2. 直接从索引读取行/列标签与数据形态；只有列名或取值不确定时，"
        "最多用 preview_series 抽样一次\n"
        "3. 为每个图表 create_plan 提交一个 plan，直到覆盖用户需求\n"
        "4. 全部提交后给出最终回答（N 个 plan 摘要），不要在未提交完时提前结束"
    )


# ---------------------------------------------------------------- 旧路径（回退）
async def _legacy_plan_via_prompt(chat, model_, profile, catalog, agent_logs: list) -> list:
    """旧规划路径：一次 LLM 调用产出 plans JSON（agent 会话不可用时的回退）。"""
    from prompts.agent_prompt import get_agent_chart_designer_prompt
    from service.pipeline.plan_validator import validate_plans
    from service.runtime.utils import extract_json_from_response
    from service.skills import get_skill_registry

    canonical_dataset = "(未提供)"
    if profile is not None:
        try:
            canonical_dataset = json.dumps(
                profile.to_prompt_dict(include_series=False),
                ensure_ascii=False,
                indent=2,
            )
        except Exception as e:
            agent_logs.append(f"⚠️ DataProfile 序列化失败: {e}")

    plan_input = {
        "data_file_path": ", ".join(model_.file_paths or []) if model_.file_paths else "",
        "data_preview": profile.to_prompt_str(include_series=False) if profile else "",
        "data_interface_info": "",
        "canonical_dataset": canonical_dataset,
        "series_index": catalog.to_index_prompt() if catalog is not None else "(未提供)",
        # 回退路径没有 load_skill 工具，至少要把技能索引给到 LLM 才能选对
        # 图表类型/分析角度（技能正文会在生成阶段由 context_for_plan 注入）
        "skill_index": get_skill_registry().index_text(),
        "user_chart_config": (model_.config or "(未提供)") if model_.config else "(未提供)",
        "user_prompt": model_.user_prompt,
        "mcp_prompt": getattr(model_, "mcp_prompt", "") or "",
        "skill_prompt": getattr(model_, "skill_prompt", "") or "",
    }
    try:
        plan_result = await chat.ainvoke(get_agent_chart_designer_prompt().invoke(plan_input))
        plan_content = plan_result["content"] if isinstance(plan_result, dict) else str(plan_result)
    except Exception as e:
        agent_logs.append(f"⚠️ 规划失败({e})，返回空")
        return []
    plans_data = extract_json_from_response(plan_content)
    if isinstance(plans_data, list):
        plans_data = {"plans": plans_data}
    plans = plans_data.get("plans", []) if isinstance(plans_data, dict) else []
    if not plans:
        return []
    return validate_plans(plans, catalog, profile, agent_logs)


def _deterministic_fallback(
    plans: list,
    catalog,
    user_prompt: str,
    agent_logs: list,
) -> list:
    """LLM 规划完全失败时，用数据形态生成保守的确定性计划。

    这比“无 series 的自主图表”可靠：计划仍绑定真实 series，生成阶段能正常
    注入 df；单列数值会得到 Histogram/Boxplot，多类别会得到 Bar/Treemap。
    """
    if plans or catalog is None or not getattr(catalog, "series", None):
        return plans
    agent_logs.append("⚠️ LLM 规划无产出，使用数据驱动的确定性计划")
    generated = build_deterministic_plans(catalog, user_prompt, agent_logs)
    if not generated:
        return plans
    from service.pipeline.plan_validator import validate_plans

    return validate_plans(generated, catalog, None, agent_logs)


def _persist_plans(plans: list, output_folder: Path, agent_logs: list) -> None:
    """all_plans.json 落盘。"""
    try:
        (output_folder / "all_plans.json").write_text(
            json.dumps({"plans": plans}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as e:
        logger.warning("all_plans.json 落盘失败", error=str(e))
    agent_logs.append(f"📋 plan 层规划 {len(plans)} 个图表（已校验）")


def _prompt_hits_scenario(user_prompt: str) -> bool:
    """提示词是否命中场景技能的用户关键词（命中则不走快速规划路径）。

    require_keywords 的技能把 user_keywords 当硬门槛——用户点名了这些
    词汇意味着需要技能正文支撑，单次调用的快速规划路径不该跳过它们。
    """
    text = str(user_prompt or "")
    if not text.strip():
        return False
    try:
        from service.skills import get_skill_registry

        for skill in get_skill_registry().skills:
            for keyword in _keyword_list(skill.metadata.get("user_keywords")):
                if keyword and keyword in text:
                    return True
    except Exception:
        return True  # 判断不了时按复杂请求处理，回到完整工具循环
    return False


# ---------------------------------------------------------------- 主路径
async def run_plan_stage(
    chat,
    *,
    model_,
    profile,
    output_folder: Path,
    task_id: str | None,
    catalog,
    agent_logs: list,
) -> list[dict]:
    """执行图表规划阶段（阶段 2 agent 会话，v4）。

    Args:
        chat: 已初始化 BaseAgent（须有 arun_with_tools）
        model_: GenerateChartWithPromptRequest
        profile: DataProfile
        output_folder: 输出目录（all_plans.json 落盘处）
        task_id: 任务ID（计时）
        catalog: SeriesCatalog | None
        agent_logs: 前端展示日志，就地追加

    Returns:
        校验后的 plans 列表（可能为空 -> 调用方走 agent 自主规划）
    """
    if catalog is None or not catalog.series:
        agent_logs.append("⚠️ 无系列目录，回退旧规划路径")
        plans = await _legacy_plan_via_prompt(chat, model_, profile, catalog, agent_logs)
        plans = diversify_plans(plans, catalog, model_.user_prompt, agent_logs)
        _persist_plans(plans, output_folder, agent_logs)
        return plans

    def _new_state() -> "PlanSessionState":
        return PlanSessionState(
            catalog=catalog,
            agent_logs=agent_logs,
            profile=profile,
            user_prompt=model_.user_prompt,
        )

    state = _new_state()
    # 用户明确说“画两个图/三张图”时，提交够数量就不再多跑一轮“总结”LLM；
    # 未明确数量时保持原行为，避免过早结束。
    plan_target = requested_chart_count(model_.user_prompt)
    if plan_target is not None:
        agent_logs.append(f"🎯 plan 目标数量: {plan_target}")

    # 快速规划（批次 5-G）：系列少、请求简单（无场景词、无硬数量）时先走
    # 单次调用路径，省掉工具循环的 1–2 轮往返；无产出或 PLAN_FAST_PATH=0
    # 时回到完整 agent 会话路径。
    from service.runtime.utils import get_env_int

    if (
        get_env_int("PLAN_FAST_PATH", 1) == 1
        and plan_target is None
        and len(catalog.series) <= 3
        and not _prompt_hits_scenario(model_.user_prompt)
    ):
        agent_logs.append("⚡ 快速规划路径（单次调用）")
        fast_plans = await _legacy_plan_via_prompt(chat, model_, profile, catalog, agent_logs)
        fast_plans = diversify_plans(fast_plans, catalog, model_.user_prompt, agent_logs)
        if fast_plans:
            _persist_plans(fast_plans, output_folder, agent_logs)
            return fast_plans
        agent_logs.append("↩️ 快速规划无产出，回到 agent 会话路径")

    workflow_steps = _plan_workflow_steps(catalog)
    plan_prompt_vars = {
        "user_prompt": model_.user_prompt,
        "profile_str": profile.to_prompt_str(include_series=False) if profile else "(未提供)",
        "series_index": catalog.to_index_prompt(),
        "skill_index": get_skill_registry().index_text(),
    }
    if workflow_steps:
        plan_prompt_vars["workflow_steps"] = workflow_steps
    plan_message = build_planning_prompt().invoke(plan_prompt_vars)

    # 网关偶发 400（tool_calls 未被 tool 消息回填 / reasoning_content 未回传）
    # 会让整段会话作废；先换新会话重试一次，避免直接掉到无 load_skill 工具的
    # 回退路径（那会丢掉技能索引，规划质量明显下降）。
    last_error: Exception | None = None
    for attempt in range(2):
        try:
            tools = build_plan_tool_pool(state)
            with stage_timer.stage(task_id, "plan", "图表规划(agent)"):
                result = await chat.arun_with_tools(
                    plan_message,
                    max_iterations=PLAN_MAX_ITERATIONS,
                    tools=tools,
                    should_stop=(
                        None
                        if plan_target is None
                        else lambda: len(state.plans) >= plan_target
                    ),
                )
            logs = result.get("agent_logs", []) if isinstance(result, dict) else []
            for line in logs:
                agent_logs.append(f"📋 [plan agent] {line}")
            last_error = None
            break
        except Exception as e:
            last_error = e
            logger.warning("plan agent 会话异常", attempt=attempt + 1, error=str(e))
            if attempt == 0:
                agent_logs.append(
                    f"⚠️ plan agent 会话异常({type(e).__name__})，换新会话重试一次"
                )
                state = _new_state()  # 丢弃半途 plan，避免重试产物重复
            else:
                agent_logs.append(f"⚠️ plan agent 会话失败({e})，回退旧规划路径")

    if last_error is not None:
        plans = await _legacy_plan_via_prompt(chat, model_, profile, catalog, agent_logs)
        plans = _deterministic_fallback(
            plans, catalog, model_.user_prompt, agent_logs
        )
        plans = diversify_plans(plans, catalog, model_.user_prompt, agent_logs)
        _persist_plans(plans, output_folder, agent_logs)
        return plans

    plans = state.plans
    for dropped in state.dropped:
        agent_logs.append(f"❌ plan {dropped.get('plan_id', '?')} {dropped.get('plan_name', '')} 被守护层拒绝")

    if not plans:
        agent_logs.append("⚠️ agent 未提交有效 plan，回退旧规划路径")
        plans = await _legacy_plan_via_prompt(chat, model_, profile, catalog, agent_logs)
        plans = _deterministic_fallback(
            plans, catalog, model_.user_prompt, agent_logs
        )

    plans = diversify_plans(plans, catalog, model_.user_prompt, agent_logs)
    _persist_plans(plans, output_folder, agent_logs)
    return plans


def build_default_plan(model_) -> dict:
    """plan 阶段无产出时的默认自主规划（无 series，生成阶段走兼容路径）。"""
    return [{
        "plan_id": "1",
        "plan_name": "自主图表",
        "chart_type": "auto",
        "chart_title": model_.user_prompt[:30],
        "use_column_names": True,
        "data_interface": {"available": False},
    }]