"""编辑代码重渲染（FR-61 后半：用户编辑生成代码后重新执行，无 LLM）。

流程：chart_id 反查资产 → 读用户编辑代码 → 剥离旧注入段、按 series 重新注入
读取代码（与优化流程同约定，防误删注入段/数据副本路径变化）→ 沙箱执行 →
登记新资产版本（原图保留，命名 ``<原 plan_id>_edit<N>`` 永不覆盖）。

返回结构与 ``optimize_chart_main`` 对齐（successful_charts / failed_plans / agent_logs），
复用既有任务状态与 WebSocket 推送管线（``_run_rerun_in_executor``）。
"""
from __future__ import annotations

import json
from pathlib import Path

from service.observability import get_logger
from service.runtime.chart_assets import (
    find_asset_by_chart_id,
    load_assets,
    next_optimize_version,
    record_chart,
)
from service.runtime.exceptions import ConfigError

try:
    from Entity.plan_models import plan_get
except ImportError:
    from ..plan_models import plan_get  # type: ignore  # pragma: no cover

logger = get_logger(__name__)


def _save_code(code_folder: Path, plan_id: str, suffix: str, code: str) -> Path:
    """重渲染代码落盘（契约与首次生成/优化一致：code_<plan_id>_<suffix>.py）。"""
    code_file = code_folder / f"code_{plan_id}_{suffix}.py"
    with open(code_file, "w", encoding="utf-8") as f:
        f.write(code)
    logger.info("代码已保存", code_file=str(code_file), suffix=suffix)
    return code_file


def _serialize_result(item_plan: dict, chart_path: str, code: str) -> dict:
    return {
        "plan": item_plan,
        "chart_path": chart_path,
        "code": code,
        "generation": {},
        "validation": {},
    }


async def rerun_chart_code(chart_id: str, code: str, task_id=None) -> dict:
    """按用户编辑后的代码重新渲染单张图表（任务级入口）。

    Args:
        chart_id: 被重渲染的 HTML 文件名（前端资产卡/查看器提供）
        code: 用户编辑后的完整代码（查看器里展示的自包含版本）
        task_id: 任务 ID（用于资产登记）

    Returns:
        dict: {"successful_charts", "failed_plans", "agent_logs"}
            （形状与 service_main / optimize 对齐，任务状态与 WS 管线直接复用）

    Raises:
        ConfigError: 资产不存在 / 代码为空 / series 数据文件缺失。
    """
    agent_logs: list[str] = ["🛠️ 编辑代码重渲染（不调用模型）"]

    asset = find_asset_by_chart_id(chart_id)
    if asset is None:
        raise ConfigError(f"未找到图表资产: {chart_id}（不存在或已清理）")
    output_folder = Path(asset["output_folder"])
    code_folder = output_folder / "code"
    charts_folder = output_folder / "charts"
    for folder in (code_folder, charts_folder):
        folder.mkdir(parents=True, exist_ok=True)

    edited = str(code or "").strip()
    if not edited:
        raise ConfigError("编辑后的代码为空，请先在代码面板修改生成代码")

    body = _strip_injection_header(edited)
    data_path = str(asset.get("data_path") or "")
    if data_path:
        if not Path(data_path).is_file():
            raise ConfigError(
                f"series 数据文件缺失: {data_path}（会话目录可能已被清理）"
            )
        from service.pipeline.chart_optimizer import _read_code_from_data_path

        read_code = _read_code_from_data_path(data_path)
        if read_code:
            body = read_code + "\n" + body

    plan_file = output_folder / "plans" / f"plan_{asset['plan_id']}.json"
    plan: dict = {}
    if plan_file.is_file():
        try:
            plan = json.loads(plan_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("原 plan 解析失败，资产登记用空 plan", error=str(e))

    from service.pipeline.chart_sandbox import execute_chart_code

    loop_id = plan_get(plan, "plan_id", "unknown")
    version = next_optimize_version(load_assets(output_folder), asset["chart_id"])
    plan_id = f"{loop_id}_edit{version}"
    agent_logs.append(
        f"🎯 重渲染目标: {asset.get('plan_name') or asset['chart_id']}"
        f"（{asset.get('chart_type') or '?'}, 版本 {version}）"
    )

    template = str(asset.get("template") or "business")
    result = execute_chart_code(
        body,
        charts_folder=charts_folder,
        plan_id=plan_id,
        template=template,
    )
    if not result.success:
        _save_code(code_folder, plan_id, "failed", body)
        agent_logs.append(f"❌ 重渲染失败: {result.output[:300]}")
        return {
            "successful_charts": [],
            "failed_plans": [{"plan": plan, "error": result.output}],
            "agent_logs": agent_logs,
        }

    code_path = str(_save_code(code_folder, plan_id, "success", body))

    from service.monitoring.tracer import _conversation_id as _ctx_conversation_id

    record_chart(
        output_folder,
        task_id=task_id or "",
        conversation_id=_ctx_conversation_id.get() or "",
        plan={**plan, "plan_id": plan_id},
        chart_path=result.chart_path,
        code_path=code_path,
        data_path=data_path,
        origin_chart_id=asset["chart_id"],
        version=version,
        extra={"rerun": "edited_code", "template": template},
    )
    agent_logs.append(
        f"✅ 重渲染完成: {Path(result.chart_path).name}（版本 {version}，原图保留）"
    )

    plan_snapshot = {**plan, "plan_id": plan_id, "rerun_of": asset["chart_id"]}
    return {
        "successful_charts": [_serialize_result(plan_snapshot, result.chart_path, body)],
        "failed_plans": [],
        "agent_logs": agent_logs,
    }


def _strip_injection_header(code: str) -> str:
    """去掉守护层注入的 series 读取段（与 optimize_flow 同一约定，重新注入前剥离）。"""
    from service.pipeline.optimize_flow import _strip_injection_header as _strip

    return _strip(code)
