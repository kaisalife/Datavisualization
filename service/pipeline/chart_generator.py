"""图表生成编排（v4 series 化，沙箱执行已拆至 chart_sandbox.py，RAG 检索拆至 chart_rag.py）。

流程（每 plan）：
1. 解析 series（plan.series_id -> 目录），运行时加载得到 df 预览
2. LLM 只看数据契约（df schema + 样本行），只写变换与绘图代码
3. 守护层拼接 read_code（从 series .parquet 加载 df）+ LLM 代码 -> 沙箱执行 -> 产物校验
4. 失败回喂 debug 重试；产物落盘（注入版自包含代码）
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from agent import BaseAgent
from service.data_ingestion.series import load_series_df, series_snippet
from service.data_ingestion.series.models import SeriesCatalog
from service.monitoring import trace
from service.observability import get_logger
from service.pipeline import generation_validation as gv
from service.pipeline.chart_rag import retrieve_reference_docs
from service.pipeline.chart_sandbox import _RENDER_HEADER, execute_chart_code  # noqa: F401  向后兼容旧 import
from service.pipeline.chart_theme import template_from_config
from service.runtime.utils import extract_code_from_response
from service.skills import get_skill_registry

try:
    from Entity.plan_models import plan_get
except ImportError:
    from ..plan_models import plan_get

logger = get_logger(__name__)


def _reference_docs_for_attempt(retriever, plan: dict, attempt: int) -> str:
    """按 ``CHART_RAG_MODE`` 决定本次尝试是否注入 RAG 参考文档。

    - ``on_demand``（默认）：首轮生成不检索（省 prompt token），进入 debug
      轮次才检索注入，作为修复回合的 API 兜底——消融证据
      （docs/消融实验报告_2026-10-30.md §4.2/§4.4/§7）显示强先验模型首轮
      质量不依赖 RAG；12 场景行业 e2e 复验后已于 2026-10-31 切为默认；
    - ``always``：首轮生成即检索（5.0 之前的历史行为，检索带 TTL 缓存），
      作为逃生口保留。

    retriever 为 None（RAG 未加载/关闭）时恒返回空串。
    """
    if retriever is None:
        return ""
    mode = (os.getenv("CHART_RAG_MODE", "on_demand") or "on_demand").strip().lower()
    if attempt == 0 and mode == "on_demand":
        return ""
    return retrieve_reference_docs(retriever, plan)


def _template_from_user_config(user_config: str) -> str | dict:
    """从用户 chart config JSON 取视觉模板；非法/缺省回退 business。"""
    return template_from_config(user_config, "business")


def _build_series_hint(series_id: str, df_preview: str = "") -> str:
    """构建注入 prompt 的数据契约（df 已就绪，禁止自己读数据）。"""
    if not series_id:
        return "(无)"
    hint = (
        f"读取代码已由守护层完成（变量 df=已从 series {series_id} 加载）。\n"
        "【硬性约束】禁止 import duckdb、禁止 read_parquet 重新加载、禁止重新定义 df，"
        "直接在 df 上做数据变换与绘图。"
    )
    if df_preview:
        hint += f"\n\ndf 真实预览（前几行，直接用）:\n{df_preview}"
    return hint


async def _invoke_llm(engine, chat: BaseAgent, prompt, input_data: dict) -> str:
    """统一 LLM 调用：QueryEngine 优先 -> prompt+chat -> 裸 chat（兜底）。

    prompt 缺失（测试/兜底路径）时把输入 dict 渲染成可读文本，
    包成 {"user_prompt": ...}（BaseAgent.ainvoke 只认 ChatPromptValue 或含 user_prompt 的 dict）。
    """
    if engine is not None and prompt is not None:
        return await engine.run_prompt(prompt.invoke(input_data))
    if prompt is not None:
        payload: object = prompt.invoke(input_data)
    else:
        rendered = "\n".join(f"{k}: {v}" for k, v in input_data.items())
        payload = {"user_prompt": rendered}
    response = await chat.ainvoke(payload)
    return response["content"] if isinstance(response, dict) else str(response)


def _save_code(code_folder: Path, plan_id: str, suffix: str, code: str) -> Path:
    """落盘代码文件（success/failed/rejected 命名契约）。"""
    code_file = code_folder / f"code_{plan_id}_{suffix}.py"
    with open(code_file, "w", encoding="utf-8") as f:
        f.write(code)
    logger.info("代码已保存", code_file=str(code_file), suffix=suffix)
    return code_file


def _finalize_generation(
    plan: dict,
    output_folder: Path,
    *,
    plan_id: str,
    ok: bool,
    attempts: int,
    started_at: float,
    code_path: str = "",
    html_path: str = "",
    report: dict | None = None,
) -> dict:
    """构建并落盘 GenerationResult，同时写回 plan["generation"]。"""
    result = gv.build_generation_result(
        plan_id=plan_id,
        ok=ok,
        attempts=attempts,
        duration_ms=(time.perf_counter() - started_at) * 1000,
        code_path=code_path,
        html_path=html_path,
        report=report,
    )
    if isinstance(plan, dict):
        plan["generation"] = result
    else:
        try:
            setattr(plan, "generation", result)
        except Exception:
            logger.warning("plan 不支持写回 generation", plan_id=plan_id)
    try:
        gv.write_generation_result(output_folder, result)
    except Exception as e:
        # 生成结果落盘失败不能掩盖图表本身的结果
        logger.warning("GenerationResult 落盘失败", plan_id=plan_id, error=str(e))
    return result


@trace(category="chart_gen")
async def generate_single_chart(
    chat: BaseAgent,
    plan: dict,
    data_file_path: str,
    data_preview: str,
    output_folder: Path,
    engine=None,
    generate_prompt=None,
    debug_prompt=None,
    generate_chain=None,
    debug_chain=None,
    retriever=None,
    max_retries: int = 3,
    dataset_summary: str = "",
    user_config: str = "(未提供)",
    catalog: "SeriesCatalog | None" = None,
    user_prompt: str = "",
) -> tuple[bool, str, str, str]:
    """生成并执行单个图表计划（v4）。

    Args:
        catalog: 语义 series 目录（plan.series_id 解析为 df 加载）
        user_prompt: 用户原始话术——技能选择要用它做 require_keywords 门控，

    Returns:
        (成功与否, chart_path, 最终代码, 错误信息)
    """
    plan_id = plan_get(plan, "plan_id", "unknown")
    plan_name = plan_get(plan, "plan_name", "Unknown Plan")
    template = _template_from_user_config(user_config)
    logger.info("开始执行计划", plan_id=plan_id, plan_name=plan_name, template=template)

    plans_folder = output_folder / "plans"
    code_folder = output_folder / "code"
    charts_folder = output_folder / "charts"
    for folder in (plans_folder, code_folder, charts_folder):
        folder.mkdir(parents=True, exist_ok=True)
    with open(plans_folder / f"plan_{plan_id}.json", "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)

    plan_details = json.dumps(plan, ensure_ascii=False, indent=2)
    # 读取代码只从 series 目录物化（单一真相），不取 plan.read_code——plan_details 不进读取代码
    series_id = plan_get(plan, "series_id", "")
    series = catalog.by_id(series_id) if catalog is not None and series_id else None
    read_code = series_snippet(series) if series is not None else ""
    # 数据契约：真实加载 series 给出 df 预览，LLM 信任 df 直接绘图
    df_preview = ""
    if series is not None:
        try:
            df_preview = load_series_df(series, limit=5).to_string(max_colwidth=30)
        except Exception as e:
            logger.warning("series 预览失败", series_id=series_id, error=str(e))
    series_hint = _build_series_hint(series_id, df_preview)
    reference_docs = _reference_docs_for_attempt(retriever, plan, attempt=0)
    # 技能按计划类型 + series 形态选择；只有命中时才把完整正文放进 prompt。
    # user_prompt 必须传：require_keywords 门控（如同为 Bar+comparison 的普通排行
    # 与帕累托）要靠用户话术区分，不传则这类技能在生成阶段永远注入不进来。
    skill_context = get_skill_registry().context_for_plan(
        plan=plan, series=series, user_prompt=user_prompt
    )

    final_code = ""
    code = ""
    last_error = ""
    started_at = time.perf_counter()

    for attempt in range(max_retries):
        attempts = attempt + 1
        if engine and engine.aborted:
            logger.warning("QueryEngine 已中止，停止生成")
            break

        if attempt == 0:
            content = await _invoke_llm(engine, chat, generate_prompt, {
                "data_file_path": data_file_path,
                "data_preview": data_preview,
                "plan_details": plan_details,
                "reference_docs": reference_docs,
                "dataset_summary": dataset_summary or "(未提供)",
                "user_config": user_config,
                "read_recipe_hint": series_hint,
                "skill_context": skill_context,
            })
            code = extract_code_from_response(content)
        else:
            # debug：agent 工具循环优先（真实报错 + 真实数据），prompt 重试兜底
            # 按需 RAG：首轮没检索的，修复回合补上（API 示例对修错有边际价值）
            if not reference_docs and retriever is not None:
                reference_docs = _reference_docs_for_attempt(retriever, plan, attempt)
            from service.pipeline.chart_debugger import debug_code
            code = await debug_code(
                chat,
                engine=engine,
                debug_prompt=debug_prompt,
                plan_details=plan_details,
                code=code,
                last_error=last_error,
                dataset_summary=dataset_summary or "(未提供)",
                read_recipe_hint=series_hint,
                output_folder=output_folder,
                catalog=catalog,
                read_code=read_code,
                skill_context=skill_context,
                reference_docs=reference_docs,
            )
        final_code = code

        if not final_code.strip():
            last_error = "LLM 未返回有效代码（提取到空代码块）"
            logger.warning("代码为空，跳过执行", attempt=attempts)
            code_path = ""
            if attempt >= max_retries - 1:
                code_path = str(_save_code(code_folder, plan_id, "failed", final_code))
            report = gv.runtime_report(ok=False, attempt=attempts, error=last_error)
            _finalize_generation(
                plan, output_folder,
                plan_id=plan_id, ok=False, attempts=attempts, started_at=started_at,
                code_path=code_path, report=report,
            )
            continue

        # 守护层拼接：read_code（真实 series 加载代码）+ LLM 代码（变换+绘图）
        body = (read_code + "\n" + code) if read_code else code

        result = execute_chart_code(
            body,
            charts_folder=charts_folder,
            plan_id=plan_id,
            template=template,
        )

        if result.success:
            report = gv.runtime_report(
                ok=True, attempt=attempts, chart_path=result.chart_path,
                data_stats=getattr(result, "data_stats", None),
                chart_type=plan_get(plan, "chart_type", ""),
            )
            if report["ok"]:
                # 产物落盘：注入版自包含代码（拷走 py + 对应 series .parquet 即可独立运行）
                code_path = str(_save_code(code_folder, plan_id, "success", body))
                _finalize_generation(
                    plan, output_folder,
                    plan_id=plan_id, ok=True, attempts=attempts, started_at=started_at,
                    code_path=code_path, html_path=result.chart_path, report=report,
                )
                # 资产登记（弱依赖）：前端资产管理与二次优化入口都靠它反查
                try:
                    from service.monitoring.tracer import (
                        _conversation_id as _ctx_conversation_id,
                        _task_id as _ctx_task_id,
                    )
                    from service.runtime.chart_assets import record_chart

                    extra: dict = {"template": template}
                    try:
                        gen_data = ((plan.get("generation") or {}).get("validation") or {}).get("data") or {}
                    except Exception:
                        gen_data = {}
                    if isinstance(gen_data, dict) and gen_data:
                        from service.pipeline.chart_reconcile import contract_text as _ctext

                        rec = gen_data.get("reconcile") if isinstance(gen_data.get("reconcile"), dict) else {}
                        ins = gen_data.get("insight") if isinstance(gen_data.get("insight"), dict) else {}
                        if rec:
                            extra["contract_text"] = _ctext(rec.get("contract"))
                            extra["verified"] = rec.get("status") == "matched"
                        if ins.get("facts"):
                            extra["facts"] = [str(f) for f in ins["facts"]][:5]

                    record_chart(
                        output_folder,
                        task_id=_ctx_task_id.get() or "",
                        conversation_id=_ctx_conversation_id.get() or "",
                        plan=plan if isinstance(plan, dict) else None,
                        chart_path=result.chart_path,
                        code_path=code_path,
                        data_path=str(series.data_path) if series is not None else "",
                        extra=extra,
                    )
                except Exception as asset_err:
                    logger.warning("图表资产登记失败", plan_id=plan_id, error=str(asset_err))
                logger.info("计划执行成功", plan_id=plan_id, chart_path=result.chart_path)
                return True, result.chart_path, body, ""

            # 执行成功但 HTML 不完整：当作可修复失败回喂 debug
            last_error = gv.format_report_errors(report)
            logger.error("产物校验失败", error=last_error)
            code_path = str(_save_code(code_folder, plan_id, "failed", final_code))
            _finalize_generation(
                plan, output_folder,
                plan_id=plan_id, ok=False, attempts=attempts, started_at=started_at,
                code_path=code_path, html_path=result.chart_path, report=report,
            )
            if attempt >= max_retries - 1:
                return False, "", final_code, last_error
            continue

        last_error = result.output
        logger.error("执行失败", error=last_error)
        report = gv.runtime_report(ok=False, attempt=attempts, error=last_error)
        code_path = ""

        # 沙箱静态拒绝（AST 安全检查）不适合走 debug，debug 也改不了规则
        if "安全检查失败" in last_error:
            code_path = str(_save_code(code_folder, plan_id, "rejected", final_code))
            _finalize_generation(
                plan, output_folder,
                plan_id=plan_id, ok=False, attempts=attempts, started_at=started_at,
                code_path=code_path, report=report,
            )
            break
        if attempt >= max_retries - 1:
            code_path = str(_save_code(code_folder, plan_id, "failed", final_code))
        _finalize_generation(
            plan, output_folder,
            plan_id=plan_id, ok=False, attempts=attempts, started_at=started_at,
            code_path=code_path, report=report,
        )

    # 保底出图（批次 4-F）：LLM 链路耗尽时按计划画基础图，不让用户空手而归；
    # 产物带 CHART_FALLBACK_TEMPLATE 警告标识，原失败代码仍保留可查。
    try:
        from service.pipeline.template_render import (
            can_fallback as _can_fallback,
            fallback_warning as _fallback_warning,
            render_fallback_chart as _render_fallback_chart,
        )

        if _can_fallback(plan):
            fb_ok, fb_path, fb_code, _fb_err, fb_stats = _render_fallback_chart(
                plan, read_code, charts_folder=charts_folder,
                plan_id=plan_id, template=template,
            )
            if fb_ok:
                report = gv.runtime_report(
                    ok=True, attempt=attempts, chart_path=fb_path,
                    data_stats=fb_stats,
                    chart_type=str(plan_get(plan, "chart_type", "")),
                )
                warn = _fallback_warning(plan)
                gv.add_warning(report, warn["code"], warn["message"])
                code_path = str(_save_code(code_folder, plan_id, "success", fb_code))
                _finalize_generation(
                    plan, output_folder,
                    plan_id=plan_id, ok=True, attempts=attempts, started_at=started_at,
                    code_path=code_path, html_path=fb_path, report=report,
                )
                try:
                    from service.monitoring.tracer import (
                        _conversation_id as _ctx_conversation_id,
                        _task_id as _ctx_task_id,
                    )
                    from service.runtime.chart_assets import record_chart

                    record_chart(
                        output_folder,
                        task_id=_ctx_task_id.get() or "",
                        conversation_id=_ctx_conversation_id.get() or "",
                        plan=plan if isinstance(plan, dict) else None,
                        chart_path=fb_path,
                        code_path=code_path,
                        data_path=str(series.data_path) if series is not None else "",
                        extra={"template": template, "fallback": True},
                    )
                except Exception as asset_err:
                    logger.warning("保底图表资产登记失败", plan_id=plan_id, error=str(asset_err))
                return True, fb_path, fb_code, ""
    except Exception as fallback_exc:
        logger.warning("保底出图尝试异常", plan_id=plan_id, error=str(fallback_exc))

    return False, "", final_code, last_error