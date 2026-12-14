"""
数据分析 API

POST /api/data-profile  上传文件并返回数据预览 + 特征画像
GET  /api/data-profile/export  按会话/系列导出 CSV（或打包 ZIP）
POST /api/data-source/db-tables  测试数据库连接并列出表

独立于图表生成流程，前端可单独调用以预览数据与提取特征，无需启动 LLM agent。
支持 CSV/Excel/JSON/Parquet/文档，以及图片与 PDF（走多模态视觉模型抽表，
此时会调用 LLM）。对应计划文档中的"文件处理接口（预览数据）"与"数据分析接口（数据特征提取）"。
"""
import asyncio
import io
import json
import re
import uuid
import zipfile
from pathlib import Path
from urllib.parse import quote

from flask import Blueprint, Response, jsonify, request
from Entity import ErrorResponse
from api.common import check_api_key, get_upload_dir, monitor_response
from api.source_config import parse_json_object, validate_source_configs

data_bp = Blueprint("data", __name__, url_prefix="/api")

_SESSION_ID_RE = re.compile(r"^ds_[0-9a-f]{12}$")
_UNSAFE_NAME_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


@data_bp.route("/data-profile", methods=["POST"])
@monitor_response("data_api:profile")
def data_profile():
    """上传数据文件，返回数据预览与特征画像。

    接入 reader 生成 DataProfile，返回 schema、前 10 行预览、列统计、
    列语义角色（time/measure/dimension/agent）、推荐图表模式。
    图片 / PDF 会经视觉模型抽表（这一步会调用 LLM）。

    请求: multipart files（一个或多个数据文件，CSV/Excel/JSON/Parquet/图片/PDF）
          或 db_config / api_config（JSON 字符串，二选一；与 files 同时存在时优先 files）
          hint（可选）：用户分析意图，帮助多模态抽表选主表
          multi_table（可选）：1/true 时抽出图片、PDF 页面、Office 内嵌图片里的所有表
          model_url / model_api_key（可选）：多模态抽表用的模型凭证
    响应: {"profile": {...}, "file_count": N}
    """
    from service.data_ingestion.limits import DataTooLargeError

    auth_error = check_api_key()
    if auth_error:
        return auth_error

    try:
        db_config = parse_json_object(request.form.get("db_config"), "db_config")
        api_config = parse_json_object(request.form.get("api_config"), "api_config")
        db_type = validate_source_configs(db_config, api_config)
    except ValueError as e:
        return jsonify(ErrorResponse(detail=str(e)).model_dump()), 400

    hint = (request.form.get("hint") or "").strip()
    multi_table = (request.form.get("multi_table") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    clean_rules = None
    raw_rules = (request.form.get("clean_rules") or "").strip()
    if raw_rules:
        try:
            from service.data_cleaning.rules import CleaningRules

            parsed = parse_json_object(raw_rules, "clean_rules")
            CleaningRules.model_validate(parsed)
            clean_rules = parsed
        except ValueError as e:
            return jsonify(ErrorResponse(detail=str(e)).model_dump()), 400
        except Exception as e:  # pydantic ValidationError 等
            return jsonify(
                ErrorResponse(detail=f"clean_rules 非法：{e}").model_dump()
            ), 400
    vision_cfg = {
        "base_url": (request.form.get("model_url") or "").strip(),
        "api_key": (request.form.get("model_api_key") or "").strip(),
        # 请求级模型名必须透传：前端设置里启用的模型可能不是 glm-4.5v
        "model": (request.form.get("model_type") or "").strip(),
    }
    if not any(vision_cfg.values()):
        vision_cfg = None
    files = request.files.getlist("files")
    saved_paths = []
    saved_names = []
    for f in files:
        if not f or not f.filename:
            continue
        # 只取 basename，防止客户端传 "../x.csv" 把文件写到上传目录之外
        original_name = Path(f.filename).name
        if not original_name:
            continue
        save_path = get_upload_dir() / f"{uuid.uuid4().hex}_{original_name}"
        f.save(str(save_path))
        saved_paths.append(str(save_path))
        saved_names.append(Path(original_name).stem)

    if not saved_paths and db_config is None and api_config is None:
        return jsonify(
            ErrorResponse(detail="必须提供 files、db_config 或 api_config").model_dump()
        ), 400

    profile = None
    try:
        from service.data_ingestion import DataSource, build_file_options, ingest, ingest_files

        async def _run():
            if saved_paths:
                if len(saved_paths) > 1:
                    return await ingest_files(
                        saved_paths,
                        names=saved_names,
                        hint=hint,
                        vision_cfg=vision_cfg,
                        multi_table=multi_table,
                        save_raw=True,
                        clean_rules=clean_rules,
                    )
                options = build_file_options(hint, vision_cfg, multi_table)
                options["save_raw"] = True
                return await ingest(
                    DataSource(
                        kind="file",
                        path=saved_paths[0],
                        name=saved_names[0],
                        options=options,
                    ),
                    clean_rules=clean_rules,
                )

            if db_config is not None:
                return await ingest(
                    DataSource(
                        kind="database",
                        db_type=db_type,
                        db_config=db_config,
                        name=db_config.get("name") or None,
                        options={
                            "tables": db_config.get("tables"),
                            "query": db_config.get("query"),
                            "save_raw": True,
                        },
                    ),
                    clean_rules=clean_rules,
                )

            return await ingest(
                DataSource(
                    kind="api",
                    path=api_config.get("url") or api_config.get("api_type"),
                    name=api_config.get("name"),
                    api_params=api_config.get("params"),
                    options={
                        "method": api_config.get("method", "GET"),
                        "headers": api_config.get("headers"),
                        "body": api_config.get("body"),
                        "api_type": api_config.get("api_type"),
                        "save_raw": True,
                    },
                ),
                clean_rules=clean_rules,
            )

        profile = asyncio.run(_run())
        result = profile.to_prompt_dict()
        session_id = Path(profile.session_dir).name if profile.session_dir else ""
        result["session_id"] = session_id
        result["exports"] = _build_exports(profile, session_id)
        result["raw_tables"] = _build_raw_exports(session_id)
        result["views"] = _build_views_list(session_id)
        result["quality"] = profile.quality
        result["clean_log"] = profile.clean_log
        return jsonify({"profile": result, "file_count": len(saved_paths)}), 200
    except DataTooLargeError as e:
        # 数据接入内存护栏：明确告诉用户超限原因与处理方式，而不是 500
        return jsonify(ErrorResponse(detail=str(e)).model_dump()), 400
    except Exception as e:
        return jsonify(ErrorResponse(detail=f"{type(e).__name__}: {e}").model_dump()), 500


@data_bp.route("/data-clean/suggest", methods=["POST"])
@monitor_response("data_api:clean_suggest")
def data_clean_suggest():
    """数据体检 + 清洗建议（确定性规则，不调用 LLM）。

    请求与 /api/data-profile 相同（files / db_config / api_config 三选一）。
    返回 {"quality", "auto", "confirm", "session_id"}：auto 为零风险自动项，
    confirm 为需用户勾选的改动项；选定后把规则放回 /api/data-profile 的
    ``clean_rules`` 字段即可应用。
    """
    from service.data_ingestion.limits import DataTooLargeError

    auth_error = check_api_key()
    if auth_error:
        return auth_error

    try:
        db_config = parse_json_object(request.form.get("db_config"), "db_config")
        api_config = parse_json_object(request.form.get("api_config"), "api_config")
        db_type = validate_source_configs(db_config, api_config)
    except ValueError as e:
        return jsonify(ErrorResponse(detail=str(e)).model_dump()), 400

    hint = (request.form.get("hint") or "").strip()
    multi_table = (request.form.get("multi_table") or "").strip().lower() in {
        "1", "true", "yes", "on",
    }
    vision_cfg = {
        "base_url": (request.form.get("model_url") or "").strip(),
        "api_key": (request.form.get("model_api_key") or "").strip(),
        "model": (request.form.get("model_type") or "").strip(),
    }
    if not any(vision_cfg.values()):
        vision_cfg = None

    files = request.files.getlist("files")
    saved_paths = []
    saved_names = []
    for f in files:
        if not f or not f.filename:
            continue
        original_name = Path(f.filename).name
        if not original_name:
            continue
        save_path = get_upload_dir() / f"{uuid.uuid4().hex}_{original_name}"
        f.save(str(save_path))
        saved_paths.append(str(save_path))
        saved_names.append(Path(original_name).stem)

    if not saved_paths and db_config is None and api_config is None:
        return jsonify(
            ErrorResponse(detail="必须提供 files、db_config 或 api_config").model_dump()
        ), 400

    try:
        from service.data_ingestion import DataSource, build_file_options, ingest, ingest_files

        async def _run():
            if saved_paths:
                if len(saved_paths) > 1:
                    return await ingest_files(
                        saved_paths, names=saved_names, hint=hint,
                        vision_cfg=vision_cfg, multi_table=multi_table, save_raw=True,
                    )
                options = build_file_options(hint, vision_cfg, multi_table)
                options["save_raw"] = True
                return await ingest(
                    DataSource(kind="file", path=saved_paths[0],
                               name=saved_names[0], options=options)
                )
            if db_config is not None:
                return await ingest(
                    DataSource(kind="database", db_type=db_type, db_config=db_config,
                               name=db_config.get("name") or None,
                               options={"tables": db_config.get("tables"),
                                        "query": db_config.get("query"), "save_raw": True})
                )
            return await ingest(
                DataSource(kind="api", path=api_config.get("url") or api_config.get("api_type"),
                           name=api_config.get("name"), api_params=api_config.get("params"),
                           options={"method": api_config.get("method", "GET"),
                                    "headers": api_config.get("headers"),
                                    "body": api_config.get("body"),
                                    "api_type": api_config.get("api_type"), "save_raw": True})
            )

        profile = asyncio.run(_run())
        session_id = Path(profile.session_dir).name if profile.session_dir else ""
        from service.data_cleaning.proposer import suggest_rules

        df = None
        try:
            df = _raw_frame(Path(profile.session_dir), 0)
        except Exception:
            df = None
        if df is None or len(df) == 0:
            return jsonify({
                "session_id": session_id,
                "quality": profile.quality,
                "auto": [],
                "confirm": [],
                "file_count": len(saved_paths),
            }), 200
        suggestions = suggest_rules(df)
        return jsonify({
            "session_id": session_id,
            "quality": suggestions.get("quality") or profile.quality,
            "auto": suggestions.get("auto", []),
            "confirm": suggestions.get("confirm", []),
            "file_count": len(saved_paths),
        }), 200
    except DataTooLargeError as e:
        return jsonify(ErrorResponse(detail=str(e)).model_dump()), 400
    except Exception as e:
        return jsonify(ErrorResponse(detail=f"{type(e).__name__}: {e}").model_dump()), 500


@data_bp.route("/data-source/db-tables", methods=["POST"])
@monitor_response("data_api:db_tables")
def db_tables():
    """测试数据库连接并列出可读取的表。

    设置面板里的「测试连接」按钮使用：用户填完主机/账号后无需先保存，
    就能确认连接是否可用，并把表名填进「表名」输入框。

    请求:
        ``db_config``（JSON 字符串，multipart 表单或 JSON body 均可）：
        ``{"type": "MySQL", "host": "...", "port": "3306", "user": "...",
        "password": "...", "database": "..."}``

    响应:
        ``{"db_type": "mysql", "count": 3, "tables": ["a", "b", "c"]}``

    错误:
        400 配置非法（类型不支持 / sqlite 文件不存在 / JSON 格式错误）
        502 连接失败（网络不通、账号密码错误等，detail 带原始异常）
    """
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    try:
        db_config = _db_config_from_request()
        if db_config is None:
            raise ValueError("必须提供 db_config")
        db_type = validate_source_configs(db_config, None)
    except ValueError as e:
        return jsonify(ErrorResponse(detail=str(e)).model_dump()), 400

    from service.data_ingestion.readers.database_reader import DatabaseReader

    try:
        tables = DatabaseReader.list_tables(db_config, db_type or "postgresql")
    except ValueError as e:
        return jsonify(ErrorResponse(detail=str(e)).model_dump()), 400
    except ImportError as e:
        # 驱动缺失属于部署问题，把安装命令原样回传，避免前端只看到 500
        return jsonify(ErrorResponse(detail=str(e)).model_dump()), 400
    except Exception as e:
        return jsonify(
            ErrorResponse(detail=f"连接失败: {type(e).__name__}: {e}").model_dump()
        ), 502

    return jsonify(
        {"db_type": db_type, "count": len(tables), "tables": tables}
    ), 200


def _db_config_from_request() -> dict | None:
    """读取 db_config：优先 multipart 表单，其次 JSON body。"""
    raw = request.form.get("db_config")
    if raw:
        return parse_json_object(raw, "db_config")
    payload = request.get_json(silent=True)
    if isinstance(payload, dict):
        candidate = payload.get("db_config", payload)
        if isinstance(candidate, dict):
            return candidate or None
        if isinstance(candidate, str):
            return parse_json_object(candidate, "db_config")
    return None


def _build_exports(profile, session_id: str) -> list[dict]:
    """为每个 series 生成可直接下载的 CSV 链接（保留会话目录，24 小时内有效）。"""
    if not session_id or profile.series_catalog is None:
        return []
    exports = []
    for series in profile.series_catalog.series:
        exports.append(
            {
                "series_id": series.series_id,
                "name": series.name,
                "axis_kind": series.axis_kind,
                "csv_url": (
                    "/api/data-profile/export"
                    f"?session_id={quote(session_id, safe='')}"
                    f"&series_id={quote(series.series_id, safe='')}"
                ),
            }
        )
    return exports


def _build_views_list(session_id: str) -> list[dict]:
    """列出会话里已物化的派生 view（spec 摘要 + 行数，供前端/复核核对）。"""
    if not session_id:
        return []
    session_dir = _resolve_session(session_id)
    if session_dir is None:
        return []
    try:
        from service.data_view.cache import list_views

        return list_views(session_dir)
    except Exception:
        return []


def _build_raw_exports(session_id: str) -> list[dict]:
    """列出可下载的原始表（抽表结果，归一化后、拆分 series 前）。"""
    if not session_id:
        return []
    session_dir = _resolve_session(session_id)
    if session_dir is None:
        return []
    exports = []
    for item in _raw_manifest(session_dir):
        index = item.get("index")
        if not isinstance(index, int):
            continue
        exports.append(
            {
                "index": index,
                "name": item.get("name") or f"raw_{index}",
                "rows": item.get("rows", 0),
                "columns": item.get("columns", []),
                "csv_url": (
                    "/api/data-profile/export"
                    f"?session_id={quote(session_id, safe='')}&raw={index}"
                ),
            }
        )
    return exports


def _raw_manifest(session_dir: Path) -> list[dict]:
    """读取 ``<session>/raw/manifest.json``（不存在或损坏时返回空列表）。"""
    path = session_dir / "raw" / "manifest.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def _raw_frame(session_dir: Path, index: int):
    """读取原始表 parquet；文件必须位于会话的 raw 目录内。

    pandas 导入放在函数内：启动期不要为导出路径白付 ~1.1s。
    """
    import pandas as pd

    raw_dir = (session_dir / "raw").resolve()
    path = (raw_dir / f"raw_{index}.parquet").resolve()
    if path.parent != raw_dir or not path.is_file():
        return None
    return pd.read_parquet(path)


def _export_raw(session_dir: Path, raw: str):
    """导出原始表：``raw=<index>`` 单表，``raw=all`` / 空值打包 ZIP。"""
    manifest = _raw_manifest(session_dir)
    if not manifest:
        return jsonify(ErrorResponse(detail="会话中没有原始表").model_dump()), 404

    if raw.strip().lower() in {"", "all"}:
        buffer = io.BytesIO()
        used: set[str] = set()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for item in manifest:
                index = item.get("index")
                if not isinstance(index, int):
                    continue
                df = _raw_frame(session_dir, index)
                if df is None:
                    continue
                base = _UNSAFE_NAME_RE.sub(
                    "_", str(item.get("name") or f"raw_{index}")
                ) or f"raw_{index}"
                name = base
                suffix = 1
                while name in used:
                    name = f"{base}_{suffix}"
                    suffix += 1
                used.add(name)
                archive.writestr(f"{name}.csv", _csv_bytes(df))
        if not used:
            return jsonify(ErrorResponse(detail="原始表数据文件不存在").model_dump()), 404
        return Response(
            buffer.getvalue(),
            mimetype="application/zip",
            headers=_attachment_headers("raw_tables_export.zip", "raw_tables_export.zip"),
        )

    try:
        index = int(raw)
    except (TypeError, ValueError):
        return jsonify(
            ErrorResponse(detail="raw 必须是非负整数或 all").model_dump()
        ), 400
    item = next(
        (entry for entry in manifest if entry.get("index") == index), None
    )
    if index < 0 or item is None:
        return jsonify(ErrorResponse(detail="原始表不存在").model_dump()), 404
    df = _raw_frame(session_dir, index)
    if df is None:
        return jsonify(ErrorResponse(detail="原始表数据文件不存在").model_dump()), 404
    base = _UNSAFE_NAME_RE.sub("_", str(item.get("name") or f"raw_{index}")) or f"raw_{index}"
    return Response(
        _csv_bytes(df),
        mimetype="text/csv",
        headers=_attachment_headers(f"{base}.csv", f"raw_{index}.csv"),
    )


@data_bp.route("/data-profile/export", methods=["GET"])
@monitor_response("data_api:export")
def export_series():
    """导出数据预览产生的 series。

    请求:
        session_id（必填）：``/api/data-profile`` 返回的会话 id
        series_id（可选）：只导出指定系列；不传则打包全部系列为 ZIP
        raw（可选）：只导出原始表（抽表结果）；传序号导出单表，
            传 ``all``（或空值）打包全部原始表为 ZIP

    响应:
        ``text/csv``（单系列 / 单表）或 ``application/zip``（全部）。
        CSV 使用 UTF-8 BOM，Excel 直接打开不乱码。
    """
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    session_id = (request.args.get("session_id") or "").strip()
    series_id = (request.args.get("series_id") or "").strip()
    if not session_id:
        return jsonify(ErrorResponse(detail="必须提供 session_id").model_dump()), 400
    if not _SESSION_ID_RE.fullmatch(session_id):
        return jsonify(ErrorResponse(detail="session_id 格式不正确").model_dump()), 400

    session_dir = _resolve_session(session_id)
    if session_dir is None:
        return jsonify(ErrorResponse(detail="会话不存在或已过期").model_dump()), 404

    raw = request.args.get("raw")
    if raw is not None:
        if series_id:
            return jsonify(
                ErrorResponse(detail="raw 与 series_id 不能同时使用").model_dump()
            ), 400
        return _export_raw(session_dir, raw)

    from service.data_ingestion.series.models import SeriesCatalog

    catalog = SeriesCatalog.from_manifest(str(session_dir))
    if series_id:
        series = catalog.by_id(series_id)
        if series is None:
            return jsonify(ErrorResponse(detail="系列不存在").model_dump()), 404
        df = _series_frame(series, session_dir)
        if df is None:
            return jsonify(ErrorResponse(detail="系列数据文件不存在").model_dump()), 404
        filename = f"{_UNSAFE_NAME_RE.sub('_', series_id) or 'series'}.csv"
        return Response(
            _csv_bytes(df),
            mimetype="text/csv",
            headers=_attachment_headers(filename),
        )

    if not catalog.series:
        return jsonify(ErrorResponse(detail="会话中没有可导出的系列").model_dump()), 404

    buffer = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for series in catalog.series:
            df = _series_frame(series, session_dir)
            if df is None:
                continue
            base = _UNSAFE_NAME_RE.sub("_", series.series_id) or "series"
            name = base
            suffix = 1
            while name in used:
                name = f"{base}_{suffix}"
                suffix += 1
            used.add(name)
            archive.writestr(f"{name}.csv", _csv_bytes(df))

    if not used:
        return jsonify(ErrorResponse(detail="系列数据文件不存在").model_dump()), 404
    return Response(
        buffer.getvalue(),
        mimetype="application/zip",
        headers=_attachment_headers("series_export.zip", "series_export.zip"),
    )


def _resolve_session(session_id: str) -> Path | None:
    """校验 session_id 并返回会话目录（防止路径穿越）。"""
    from service.data_ingestion.series_manager import get_datasets_root

    if not _SESSION_ID_RE.fullmatch(session_id):
        return None
    root = get_datasets_root().resolve()
    session_dir = (root / session_id).resolve()
    if session_dir.parent != root or not session_dir.is_dir():
        return None
    return session_dir


def _series_frame(series, session_dir: Path):
    """读取 series parquet；路径必须落在会话目录内。

    pandas 导入放在函数内：启动期不要为导出路径白付 ~1.1s。
    """
    import pandas as pd

    path = Path(series.data_path).resolve()
    if session_dir != path.parent and session_dir not in path.parents:
        return None
    if not path.is_file():
        return None
    return pd.read_parquet(path)


def _csv_bytes(df) -> bytes:
    """DataFrame -> CSV 字节（带 BOM，Excel 打开中文不乱码）。"""
    return df.to_csv(index=False).encode("utf-8-sig")


def _attachment_headers(filename: str, fallback: str = "export.csv") -> dict[str, str]:
    """下载头：ASCII 兜底 + RFC 5987 UTF-8 文件名。"""
    return {
        "Content-Disposition": (
            f"attachment; filename=\"{fallback}\"; "
            f"filename*=UTF-8''{quote(filename, safe='')}"
        )
    }


@data_bp.route("/charts-dir", methods=["GET"])
@monitor_response("data_api:charts_dir")
def charts_dir():
    """返回后端固定图表目录的绝对路径，供前端"打开图表文件夹"使用。"""
    auth_error = check_api_key()
    if auth_error:
        return auth_error
    from service.runtime.constants import get_charts_dir
    return jsonify({"dir": str(get_charts_dir().resolve())}), 200
