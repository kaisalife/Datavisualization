"""
图表生成 API

POST /api/generate-chart-with-prompt   提交生成任务
GET  /api/chart/<chart_id>             获取图表 HTML
GET  /api/chart-data/<chart_id>        下载图表 series 明细 CSV
GET  /api/chart-bundle/<chart_id>      下载图表 HTML + 明细 CSV 的 ZIP
"""
import io
import json
import re
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from flask import Blueprint, request, jsonify, Response, send_file, current_app
from Entity import GenerateChartWithPromptRequest, ErrorResponse, OptimizeChartRequest
from api.common import (
    check_api_key, ensure_queue_capacity, get_upload_dir, get_tasks, get_tasks_lock,
    get_executor, prune_tasks, _run_service_main_in_executor, _run_optimize_in_executor,
    _run_rerun_in_executor,
    monitor_response,
)
from api.source_config import parse_json_object, validate_source_configs
from service.observability import get_logger
from service.runtime.conversation_store import create_conversation


logger = get_logger(__name__)

chart_bp = Blueprint("chart", __name__, url_prefix="/api")


@chart_bp.route("/generate-chart-with-prompt", methods=["POST"])
@monitor_response("chart_api:generate")
def generate_chart_with_prompt():
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    # 顺手回收过期的终态任务（防任务表无限增长）
    try:
        prune_tasks()
    except Exception as e:
        logger.warning("task_prune_failed", error=str(e), error_type=type(e).__name__)

    try:
        # --- 文件上传 ---
        files = request.files.getlist("files")
        saved_paths = []
        for f in files:
            if not f or not f.filename:
                continue
            original_name = Path(f.filename).name
            if not original_name:
                continue
            save_path = get_upload_dir() / f"{uuid.uuid4().hex}_{original_name}"
            f.save(str(save_path))
            saved_paths.append(str(save_path))

        # --- 表单参数 ---
        user_prompt = request.form.get("user_prompt", "")
        config = request.form.get("config")
        model_url = request.form.get("model_url")
        model_type = request.form.get("model_type")
        model_api_key = request.form.get("model_api_key")
        mcp_prompt = request.form.get("mcp_prompt", "")
        skill_prompt = request.form.get("skill_prompt", "")
        viz_mode = request.form.get("viz_mode", "auto")
        # 一图多表：把图片 / PDF / Office 内嵌图片里的每张表都抽出来
        multi_table = (request.form.get("multi_table") or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        # 清洗规则（批次 2）：JSON 字符串，校验失败直接 400
        clean_rules = None
        raw_rules = (request.form.get("clean_rules") or "").strip()
        if raw_rules:
            try:
                from service.data_cleaning.rules import CleaningRules

                clean_rules = parse_json_object(raw_rules, "clean_rules")
                CleaningRules.model_validate(clean_rules)
            except ValueError as e:
                return jsonify(ErrorResponse(detail=str(e)).model_dump()), 400
            except Exception as e:
                return jsonify(
                    ErrorResponse(detail=f"clean_rules 非法：{e}").model_dump()
                ), 400

        # --- 数据库源 / API 源（JSON string，共用早失败校验）---
        try:
            db_config = parse_json_object(request.form.get("db_config"), "db_config")
            api_config = parse_json_object(request.form.get("api_config"), "api_config")
            validate_source_configs(db_config, api_config)
        except ValueError as e:
            return jsonify(ErrorResponse(detail=str(e)).model_dump()), 400

        # 必须至少提供一种数据源
        if not saved_paths and not db_config and not api_config:
            return jsonify(ErrorResponse(detail="必须提供 files 或 db_config 或 api_config 其中之一").model_dump()), 400

        request_model = GenerateChartWithPromptRequest(
            file_paths=saved_paths if saved_paths else None,
            db_config=db_config,
            api_config=api_config,
            user_prompt=user_prompt,
            config=config,
            model_url=model_url,
            model_type=model_type,
            model_api_key=model_api_key,
            mcp_prompt=mcp_prompt,
            skill_prompt=skill_prompt,
            viz_mode=viz_mode,
            multi_table=multi_table,
            clean_rules=clean_rules,
        )

        # --- 提交任务 ---
        capacity_error = ensure_queue_capacity()
        if capacity_error:
            return capacity_error
        task_id = uuid.uuid4().hex
        # 创建对话记录
        file_paths_str = [f.filename for f in files] if files else []
        db_config_json = json.dumps(db_config, ensure_ascii=False) if db_config else None
        conversation_id = create_conversation(
            user_prompt=user_prompt,
            file_paths=file_paths_str,
            viz_mode=viz_mode,
            db_config=db_config_json,
            task_id=task_id,
        )
        with get_tasks_lock():
            get_tasks()[task_id] = {"status": "pending", "result": None, "error": None,
                                    "raw": None, "created_at": datetime.now().isoformat()}

        # 线程池中没有 Flask 应用上下文，需传入 app 并在函数内手动推入
        app = current_app._get_current_object()
        get_executor().submit(_run_service_main_in_executor, app, task_id, request_model, conversation_id)

        return jsonify({"task_id": task_id, "status": "pending", "conversation_id": conversation_id}), 202

    except Exception as e:
        return jsonify(ErrorResponse(detail=f"{type(e).__name__}: {e}").model_dump()), 500


@chart_bp.route("/optimize-chart", methods=["POST"])
@monitor_response("chart_api:optimize")
def optimize_chart():
    """单图二次优化：基于已生成的图表资产，只跑优化 agent（不重跑 pipeline）。

    表单字段：
    - chart_id: 被优化的 HTML 文件名（前端资产卡提供）
    - user_prompt: 优化指令（改标题/配色/只显示 Top5…）
    - model_url / model_type / model_api_key: 同生成接口
    """
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    try:
        prune_tasks()
    except Exception as e:
        logger.warning("task_prune_failed", error=str(e), error_type=type(e).__name__)

    try:
        chart_id = (request.form.get("chart_id") or "").strip()
        user_prompt = (request.form.get("user_prompt") or "").strip()

        # chart_id 只允许是文件名（与 /api/chart/<chart_id> 同样的穿越校验）
        if not chart_id or "/" in chart_id or "\\" in chart_id or ".." in chart_id:
            return jsonify(ErrorResponse(detail="Invalid chart ID").model_dump()), 400
        if not user_prompt:
            return jsonify(ErrorResponse(detail="user_prompt 不能为空").model_dump()), 400

        # 资产必须真实存在（早失败：缺 plan/series/代码时还没建任务就报错）
        from service.runtime.chart_assets import find_asset_by_chart_id

        asset = find_asset_by_chart_id(chart_id)
        if asset is None:
            return jsonify(ErrorResponse(detail=f"未找到可优化的图表: {chart_id}").model_dump()), 404

        request_model = OptimizeChartRequest(
            chart_id=chart_id,
            user_prompt=user_prompt,
            config=request.form.get("config"),
            model_url=request.form.get("model_url"),
            model_type=request.form.get("model_type"),
            model_api_key=request.form.get("model_api_key"),
        )

        # --- 提交任务 ---
        capacity_error = ensure_queue_capacity()
        if capacity_error:
            return capacity_error
        task_id = uuid.uuid4().hex
        conversation_id = create_conversation(
            user_prompt=f"[优化 {chart_id}] {user_prompt}",
            viz_mode="optimize",
            task_id=task_id,
        )
        with get_tasks_lock():
            get_tasks()[task_id] = {
                "status": "pending", "result": None, "error": None,
                "raw": None, "created_at": datetime.now().isoformat(),
            }

        app = current_app._get_current_object()
        get_executor().submit(_run_optimize_in_executor, app, task_id, request_model, conversation_id)

        return jsonify({"task_id": task_id, "status": "pending", "conversation_id": conversation_id}), 202

    except Exception as e:
        return jsonify(ErrorResponse(detail=f"{type(e).__name__}: {e}").model_dump()), 500


@chart_bp.route("/rerun-chart-code", methods=["POST"])
@monitor_response("chart_api:rerun_code")
def rerun_chart_code():
    """编辑代码重渲染：按用户修改后的生成代码重新执行（FR-61，无 LLM）。

    表单字段：
    - chart_id: 被重渲染的 HTML 文件名
    - code: 编辑后的完整代码（查看器代码面板的自包含版本）
    """
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    try:
        prune_tasks()
    except Exception as e:
        logger.warning("task_prune_failed", error=str(e), error_type=type(e).__name__)

    try:
        chart_id = (request.form.get("chart_id") or "").strip()
        code = request.form.get("code") or ""

        # chart_id 只允许是文件名（与 /api/chart/<chart_id> 同样的穿越校验）
        if not chart_id or "/" in chart_id or "\\" in chart_id or ".." in chart_id:
            return jsonify(ErrorResponse(detail="Invalid chart ID").model_dump()), 400
        if not code.strip():
            return jsonify(ErrorResponse(detail="code 不能为空").model_dump()), 400

        # 资产必须真实存在（早失败：没建任务就报错）
        from service.runtime.chart_assets import find_asset_by_chart_id

        asset = find_asset_by_chart_id(chart_id)
        if asset is None:
            return jsonify(ErrorResponse(detail=f"未找到图表资产: {chart_id}").model_dump()), 404

        # --- 提交任务（重渲染无模型，不校验模型配置）---
        capacity_error = ensure_queue_capacity()
        if capacity_error:
            return capacity_error
        task_id = uuid.uuid4().hex
        conversation_id = create_conversation(
            user_prompt=f"[重渲染 {chart_id}] 用户编辑代码后重新执行",
            viz_mode="rerun",
            task_id=task_id,
        )
        with get_tasks_lock():
            get_tasks()[task_id] = {
                "status": "pending", "result": None, "error": None,
                "raw": None, "created_at": datetime.now().isoformat(),
            }

        app = current_app._get_current_object()
        get_executor().submit(_run_rerun_in_executor, app, task_id, chart_id, code, conversation_id)

        return jsonify({"task_id": task_id, "status": "pending", "conversation_id": conversation_id}), 202

    except Exception as e:
        return jsonify(ErrorResponse(detail=f"{type(e).__name__}: {e}").model_dump()), 500


@chart_bp.route("/recipes/apply", methods=["POST"])
@monitor_response("chart_api:apply_recipe")
def apply_recipe():
    """图表配方复用（批次 5-H）：用新数据重出既有图表（无 LLM）。

    表单字段：
    - chart_id: 被复用的图表 HTML 文件名（资产登记记录）
    - files: 一个或多个新数据文件（与原图相同结构的表）

    新数据走完整接入链（含清洗/拆分），按原 series 名匹配后做列引用校验，
    缺列直接 400 并列出缺失列名；通过后沙箱重执行并登记为新版本。
    """
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    try:
        prune_tasks()
    except Exception as e:
        logger.warning("task_prune_failed", error=str(e), error_type=type(e).__name__)

    try:
        chart_id = (request.form.get("chart_id") or "").strip()
        if not chart_id or "/" in chart_id or "\\" in chart_id or ".." in chart_id:
            return jsonify(ErrorResponse(detail="Invalid chart ID").model_dump()), 400

        saved_paths = []
        for f in request.files.getlist("files"):
            if not f or not f.filename:
                continue
            original_name = Path(f.filename).name
            if not original_name:
                continue
            save_path = get_upload_dir() / f"{uuid.uuid4().hex}_{original_name}"
            f.save(str(save_path))
            saved_paths.append(str(save_path))
        if not saved_paths:
            return jsonify(ErrorResponse(detail="必须提供新数据文件（files）").model_dump()), 400

        from service.runtime.chart_assets import find_asset_by_chart_id

        asset = find_asset_by_chart_id(chart_id)
        if asset is None:
            return jsonify(ErrorResponse(detail=f"未找到图表资产: {chart_id}").model_dump()), 404
        if not asset.get("code_path") or not asset.get("data_path"):
            return jsonify(ErrorResponse(detail="该图表缺少生成代码或数据副本，无法复用配方").model_dump()), 400

        capacity_error = ensure_queue_capacity()
        if capacity_error:
            return capacity_error
        task_id = uuid.uuid4().hex
        conversation_id = create_conversation(
            user_prompt=f"[配方复用 {chart_id}] 用新数据重新生成该图表",
            viz_mode="recipe",
            task_id=task_id,
        )
        with get_tasks_lock():
            get_tasks()[task_id] = {
                "status": "pending", "result": None, "error": None,
                "raw": None, "created_at": datetime.now().isoformat(),
            }

        app = current_app._get_current_object()
        get_executor().submit(
            _run_apply_recipe_in_executor, app, task_id, chart_id, saved_paths, conversation_id
        )

        return jsonify({"task_id": task_id, "status": "pending", "conversation_id": conversation_id}), 202

    except Exception as e:
        return jsonify(ErrorResponse(detail=f"{type(e).__name__}: {e}").model_dump()), 500


@chart_bp.route("/task-assets/<task_id>", methods=["GET"])
@monitor_response("chart_api:task_assets")
def task_assets(task_id):
    """任务资产清单：该任务产出的图表卡片（供前端资产管理与二次优化选图）。

    数据从 assets.json 按 task_id 过滤；旧任务（登记机制之前的）从任务 raw
    结果现场合成兜底。任意时刻可只读调用。
    """
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    if not task_id:
        return jsonify(ErrorResponse(detail="Invalid task ID").model_dump()), 400

    with get_tasks_lock():
        task = get_tasks().get(task_id)
    if task is None:
        return jsonify(ErrorResponse(detail=f"Task not found: {task_id}").model_dump()), 404

    from service.runtime.chart_assets import asset_card, find_task_assets

    cards = find_task_assets(task_id)
    if not cards:
        # 兜底：登记机制之前的任务，从 raw 结果合成
        raw = task.get("raw") or {}
        for item in raw.get("successful_charts", []):
            plan = item.get("plan") or {}
            chart_name = Path(item.get("chart_path") or "").name
            if not chart_name:
                continue
            cards.append(asset_card({
                "chart_id": chart_name,
                "plan_id": plan.get("plan_id", ""),
                "plan_name": plan.get("plan_name", ""),
                "chart_title": plan.get("chart_title", ""),
                "chart_type": plan.get("chart_type", ""),
                "version": 0,
            }))

    return jsonify({"task_id": task_id, "assets": cards})


@chart_bp.route("/conversation-assets/<conversation_id>", methods=["GET"])
@monitor_response("chart_api:conversation_assets")
def conversation_assets(conversation_id):
    """当前对话的图表资产清单（含同一张图的优化版本链）。

    前端“资产”面板按对话加载：本对话/本任务的图表，以及它们经
    ``origin_chart_id`` 关联到的所有优化版本。优化任务虽然会新建对话，
    旧对话仍能看到后续版本。
    """
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    conversation_id = str(conversation_id or "").strip()
    if not conversation_id or "/" in conversation_id or "\\" in conversation_id or ".." in conversation_id:
        return jsonify(ErrorResponse(detail="Invalid conversation ID").model_dump()), 400

    from service.runtime.chart_assets import asset_card, find_conversation_assets
    from service.runtime.conversation_store import get_conversation

    conv = get_conversation(conversation_id)
    if conv is None:
        return jsonify(ErrorResponse(detail="对话不存在").model_dump()), 404

    task_id = str(conv.get("task_id") or "")
    cards = find_conversation_assets(conversation_id, task_id=task_id)
    if not cards:
        # 兜底：资产登记机制之前的历史对话，从会话结果合成
        html_paths = conv.get("html_file_paths") or []
        chart_types = conv.get("charts") or []
        for i, html_path in enumerate(html_paths):
            chart_name = Path(str(html_path)).name
            if not chart_name:
                continue
            cards.append(asset_card({
                "chart_id": chart_name,
                "chart_title": chart_name,
                "chart_type": chart_types[i] if i < len(chart_types) else "",
                "version": 0,
            }))

    return jsonify({
        "conversation_id": conversation_id,
        "task_id": task_id,
        "assets": cards,
    })


@chart_bp.route("/chart-data/<chart_id>", methods=["GET"])
@monitor_response("chart_api:chart_data")
def get_chart_data(chart_id):
    """下载图表对应的 series 明细 CSV（图表资产登记的数据副本）。

    数据源优先级由资产记录的 ``data_path`` 决定；新图表会由
    ``chart_assets.record_chart`` 把 parquet 持久化到
    ``runtime/charts/<数据集>/data/``，因此接入会话目录被清理后仍可导出。
    """
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    if not chart_id or "/" in chart_id or "\\" in chart_id or ".." in chart_id:
        return jsonify(ErrorResponse(detail="Invalid chart ID").model_dump()), 400

    from service.runtime.chart_assets import find_asset_by_chart_id

    asset = find_asset_by_chart_id(chart_id)
    if asset is None:
        return jsonify(
            ErrorResponse(detail=f"未找到图表资产: {chart_id}").model_dump()
        ), 404

    resolved, error_status, data_error = _asset_data_path(asset)
    if resolved is None:
        return jsonify(ErrorResponse(detail=data_error).model_dump()), error_status

    try:
        import pandas as pd

        df = pd.read_parquet(resolved)
    except Exception as e:
        logger.warning("chart_data_read_failed", chart_id=chart_id, error=str(e))
        return jsonify(
            ErrorResponse(detail=f"读取图表数据失败: {e}").model_dump()
        ), 500

    csv_bytes = df.to_csv(index=False).encode("utf-8-sig")
    filename = _chart_data_filename(
        str(asset.get("series_id") or ""), resolved.stem
    )
    return send_file(
        io.BytesIO(csv_bytes),
        mimetype="text/csv",
        as_attachment=True,
        download_name=filename,
    )


@chart_bp.route("/chart-bundle/<chart_id>", methods=["GET"])
@monitor_response("chart_api:chart_bundle")
def get_chart_bundle(chart_id):
    """下载图表 HTML + 明细 CSV 的 ZIP 包。

    明细数据缺失（自备读取模式/会话已清理）时仍返回 HTML，并在包内写入
    ``data_missing.txt`` 说明原因，不阻断图表本身的分发。
    """
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    if not chart_id or "/" in chart_id or "\\" in chart_id or ".." in chart_id:
        return jsonify(ErrorResponse(detail="Invalid chart ID").model_dump()), 400

    from service.runtime.chart_assets import find_asset_by_chart_id

    asset = find_asset_by_chart_id(chart_id)
    if asset is None:
        return jsonify(
            ErrorResponse(detail=f"未找到图表资产: {chart_id}").model_dump()
        ), 404

    chart_path = _asset_chart_path(asset)
    if chart_path is None:
        return jsonify(
            ErrorResponse(detail="图表 HTML 不存在或路径不合法").model_dump()
        ), 404

    data_path, _, data_error = _asset_data_path(asset)
    title = str(
        asset.get("chart_title") or asset.get("plan_name") or chart_path.stem
    )
    readme = (
        f"图表: {title}\n"
        f"类型: {asset.get('chart_type') or '-'}\n"
        f"版本: {asset.get('version') or 0}\n"
        f"series: {asset.get('series_id') or '-'}\n"
        f"生成时间: {asset.get('created_at') or '-'}\n\n"
        "chart.html 可直接双击打开（echarts 已内联）；\n"
        "data.csv 是该图表使用的 series 明细（UTF-8 BOM，Excel 可直接打开）。\n"
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("chart.html", chart_path.read_bytes())
        archive.writestr("README.txt", readme.encode("utf-8"))
        if data_path is not None:
            try:
                import pandas as pd

                df = pd.read_parquet(data_path)
                archive.writestr(
                    "data.csv", df.to_csv(index=False).encode("utf-8-sig")
                )
            except Exception as e:
                logger.warning(
                    "chart_bundle_data_failed", chart_id=chart_id, error=str(e)
                )
                archive.writestr(
                    "data_error.txt",
                    f"读取图表明细失败: {e}\n".encode("utf-8"),
                )
        else:
            archive.writestr(
                "data_missing.txt",
                (data_error + "\n").encode("utf-8"),
            )

    buffer.seek(0)
    filename = _safe_download_stem(title, "chart_bundle") + ".zip"
    return send_file(
        buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name=filename,
    )


def _is_relative_to(path: Path, root: Path) -> bool:
    """Python 3.8 兼容的 Path.is_relative_to（防路径穿越）。"""
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _asset_chart_path(asset: dict) -> Path | None:
    """资产里的图表 HTML 路径必须存在且位于 charts 根目录下。"""
    raw = str(asset.get("chart_path") or "").strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_file():
        return None
    from service.runtime.constants import get_charts_dir

    resolved = path.resolve()
    if not _is_relative_to(resolved, get_charts_dir().resolve()):
        return None
    return resolved


def _asset_data_path(asset: dict) -> tuple[Path | None, int, str]:
    """解析资产 data_path，并限制在 datasets 会话目录/图表 data 副本内。

    Returns:
        (resolved_path, error_status, error_detail)；成功时 path 非空、status=200。
    """
    data_path = str(asset.get("data_path") or "").strip()
    if not data_path:
        return None, 404, "该图表没有可导出的明细数据（自备读取模式）"
    path = Path(data_path)
    if not path.is_file():
        return None, 404, "图表明细数据已不存在，请重新生成图表"

    from service.data_ingestion.series_manager import get_datasets_root
    from service.runtime.constants import get_charts_dir

    allowed_roots = [get_datasets_root()]
    output_folder = str(asset.get("output_folder") or "").strip()
    if output_folder:
        charts_root = get_charts_dir().resolve()
        output_root = Path(output_folder).resolve()
        # assets.json 的 output_folder 只信任 charts 根目录下的真实目录
        if _is_relative_to(output_root, charts_root):
            allowed_roots.append(output_root / "data")
    resolved = path.resolve()
    if not any(
        _is_relative_to(resolved, Path(root).resolve())
        for root in allowed_roots
        if str(root)
    ):
        return None, 400, "图表数据路径不可用"
    return resolved, 200, ""


def _safe_download_stem(value: str, fallback: str) -> str:
    """下载文件名主体：保留中文，去掉 Windows 非法字符/路径分隔符。"""
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", str(value or ""))
    base = re.sub(r"\s+", "_", base).strip(" ._")
    for suffix in (".zip", ".csv"):
        if base.lower().endswith(suffix):
            base = base[: -len(suffix)].rstrip(" ._")
    return base[:80] or fallback


def _chart_data_filename(series_id: str, fallback: str) -> str:
    """生成 Excel 友好的 CSV 下载名（保留中文，去掉 Windows 非法字符）。"""
    return _safe_download_stem(series_id or fallback, "chart_data") + ".csv"


@chart_bp.route("/chart/<chart_id>", methods=["GET"])
@monitor_response("chart_api:get_chart")
def get_chart(chart_id):
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    # 安全校验：防止路径穿越
    if not chart_id or "/" in chart_id or "\\" in chart_id or ".." in chart_id:
        return jsonify(ErrorResponse(detail="Invalid chart ID").model_dump()), 400

    charts_dir = get_charts_dir()
    if not charts_dir.exists():
        return jsonify(ErrorResponse(detail="Charts directory not found").model_dump()), 404

    candidate = charts_dir / chart_id
    if not candidate.exists():
        # fallback：在 charts 目录下递归找（兼容旧路径结构：charts/文件名/charts/*.html）
        for p in charts_dir.rglob(chart_id):
            candidate = p
            break
        else:
            return jsonify(ErrorResponse(detail="Chart not found").model_dump()), 404

    try:
        # 旧产物没有 body{margin:0} / 导出钩子时兜底注入（新产物落盘时已带，标记幂等）；
        # 否则 900×500 容器带 UA 默认 8px 外边距，前端 iframe 里会出现滚动条。
        from service.pipeline.chart_asset_inliner import (
            ensure_body_margin,
            ensure_export_hook,
        )

        content = ensure_body_margin(candidate.read_text(encoding="utf-8", errors="replace"))
        content = ensure_export_hook(content)
        return Response(content, mimetype="text/html")
    except Exception as e:
        return jsonify(ErrorResponse(detail=f"{type(e).__name__}: {e}").model_dump()), 500


def get_charts_dir() -> Path:
    from api.common import get_charts_dir as _get
    return _get()
