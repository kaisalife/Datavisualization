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


# ---------------------------------------------------------------------------
# 图表配方复用（批次 5-H）：换数据重出同构图表
# ---------------------------------------------------------------------------

def _collect_referenced_names(code: str) -> set[str]:
    """AST 收集代码中的字符串字面量与属性名（列引用交集判断的保守超集）。"""
    import ast

    names: set[str] = set()
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return names
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    return names


def _parquet_columns(data_path: str) -> list[str]:
    """只读 schema 拿列名（不加载整表）。"""
    import pyarrow.parquet as pq

    schema = pq.read_schema(data_path)
    return [field.name for field in schema]


async def apply_recipe_to_new_data(
    chart_id: str,
    file_paths: list[str],
    names: list[str] | None = None,
    task_id: str | None = None,
    charts_root: str | Path | None = None,
) -> dict:
    """把既有图表的生成代码应用到新数据上（换数据重出，无 LLM）。

    流程：资产反查 → 读成功代码并剥离旧注入段 → 接入新数据（完整 ingest 链）→
    按原 series 名匹配新系列 → 列引用校验（代码引用的旧列必须都在新表里）→
    用新系列重新注入执行 → 登记新资产版本（``origin_chart_id`` 指向原图）。

    Raises:
        ConfigError: 资产/代码/数据缺失、新数据无同名系列、缺少代码引用的列。
    """
    agent_logs: list[str] = ["📦 图表配方复用：用新数据重新执行既有图表"]

    asset = find_asset_by_chart_id(chart_id, charts_root=charts_root)
    if asset is None:
        raise ConfigError(f"未找到图表资产: {chart_id}（不存在或已清理）")
    code_path = str(asset.get("code_path") or "")
    if not code_path or not Path(code_path).is_file():
        raise ConfigError("原生成代码文件缺失，无法复用配方")
    old_data_path = str(asset.get("data_path") or "")
    if not old_data_path or not Path(old_data_path).is_file():
        raise ConfigError("原 series 数据文件缺失，无法校验列结构")

    saved_code = Path(code_path).read_text(encoding="utf-8", errors="replace")
    body = _strip_injection_header(saved_code)
    if not body.strip():
        raise ConfigError("原生成代码为空")

    old_cols = set(_parquet_columns(old_data_path))
    referenced = _collect_referenced_names(body) & old_cols

    from service.data_ingestion import ingest_files
    from service.pipeline.chart_optimizer import _read_code_from_data_path

    profile = await ingest_files(
        file_paths,
        names=[Path(p).stem for p in file_paths] if not names else names,
    )
    catalog = profile.series_catalog
    if catalog is None or not catalog.series:
        raise ConfigError("新数据没有可用的语义系列")

    plan_file = Path(asset["output_folder"]) / "plans" / f"plan_{asset['plan_id']}.json"
    plan: dict = {}
    if plan_file.is_file():
        try:
            plan = json.loads(plan_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("原 plan 解析失败", error=str(e))

    old_series_id = str(plan_get(plan, "series_id", "") or "")
    suffix = old_series_id.split(".", 1)[1] if "." in old_series_id else old_series_id
    # 匹配新系列：先按同名（表名会变，多数匹配不上），再按列集合相似度
    # （配方复用的本质是“同构数据”，Jaccard 最大且过半才采用）
    target = None
    best = None
    best_score = 0.0
    for s in catalog.series:
        if suffix and (s.series_id == suffix or s.series_id.endswith("." + suffix)):
            target = s
            break
        try:
            cols = set(_parquet_columns(str(s.data_path)))
        except Exception:
            continue
        score = len(cols & old_cols) / max(1, len(cols | old_cols))
        if score > best_score:
            best, best_score = s, score
    if target is None:
        if best is not None and best_score >= 0.5:
            target = best
            agent_logs.append(
                f"🔗 按列结构匹配新系列: {target.series_id}（相似度 {best_score:.0%}）"
            )
        else:
            available = "、".join(s.series_id for s in catalog.series[:6])
            raise ConfigError(
                f"新数据中没有与原系列「{suffix or '(未知)'}」结构相近的系列"
                f"（现有：{available}）"
            )

    new_cols = set(_parquet_columns(target.data_path))
    missing = referenced - new_cols
    if missing:
        raise ConfigError(
            f"新数据缺少代码引用的列：{', '.join(sorted(missing))}"
            "；请检查新表结构是否与原图一致"
        )

    read_code = _read_code_from_data_path(target.data_path)
    if read_code:
        body = read_code + "\n" + body

    output_folder = Path(asset["output_folder"])
    code_folder = output_folder / "code"
    charts_folder = output_folder / "charts"
    for folder in (code_folder, charts_folder):
        folder.mkdir(parents=True, exist_ok=True)

    from service.pipeline.chart_sandbox import execute_chart_code

    version = next_optimize_version(load_assets(output_folder), asset["chart_id"])
    plan_id = f"{asset['plan_id']}_recipe{version}"
    template = str(asset.get("template") or "business")
    agent_logs.append(
        f"🎯 复用目标: {asset.get('plan_name') or asset['chart_id']}"
        f"（{asset.get('chart_type') or '?'}, 新数据 {profile.row_count} 行）"
    )
    result = execute_chart_code(
        body, charts_folder=charts_folder, plan_id=plan_id, template=template,
    )
    if not result.success:
        _save_code(code_folder, plan_id, "failed", body)
        agent_logs.append(f"❌ 配方复用失败: {result.output[:300]}")
        return {
            "successful_charts": [],
            "failed_plans": [{"plan": plan, "error": result.output}],
            "agent_logs": agent_logs,
        }

    code_path_saved = str(_save_code(code_folder, plan_id, "success", body))
    from service.monitoring.tracer import _conversation_id as _ctx_conversation_id

    record_chart(
        output_folder,
        task_id=task_id or "",
        conversation_id=_ctx_conversation_id.get() or "",
        plan={**plan, "plan_id": plan_id},
        chart_path=result.chart_path,
        code_path=code_path_saved,
        data_path=str(target.data_path),
        origin_chart_id=asset["chart_id"],
        version=version,
        extra={"recipe_applied": True, "template": template, "source_files": file_paths},
    )
    agent_logs.append(
        f"✅ 配方复用完成: {Path(result.chart_path).name}（版本 {version}，原图保留）"
    )
    plan_snapshot = {
        **plan, "plan_id": plan_id, "recipe_of": asset["chart_id"],
        "series_id": target.series_id,
    }
    return {
        "successful_charts": [_serialize_result(plan_snapshot, result.chart_path, body)],
        "failed_plans": [],
        "agent_logs": agent_logs,
    }
