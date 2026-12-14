"""数据接入路由器（v4）。

统一入口: 根据数据源类型路由到对应 reader，拆分语义 series 并落盘，
返回 DataProfile（附 series_catalog）。

使用方式:
    from service.data_ingestion import ingest, DataSource

    # 文件
    profile = await ingest(DataSource(kind="file", path="data.csv"))

    # 数据库
    profile = await ingest(DataSource(
        kind="database",
        db_type="postgresql",
        db_config={"host": "localhost", "database": "mydb", ...},
        options={"tables": ["sales", "users"]},
    ))

    # API
    profile = await ingest(DataSource(
        kind="api",
        path="worldbank",
        api_params={"indicator": "NY.GDP.MKTP.CD", "countries": "CHN;USA"},
    ))
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from pathlib import Path

from service.data_ingestion.limits import DataTooLargeError
from service.data_ingestion.models import DataProfile, DataSource, RawTable
from service.data_ingestion.normalize import coerce_numeric_columns
from service.data_ingestion.profiler import build_profile_from_df
from service.data_ingestion.readers.archive_reader import ArchiveReader
from service.data_ingestion.readers.document_reader import DocumentReader
from service.data_ingestion.readers.llm_tabular_reader import LlmTabularReader
from service.data_ingestion.readers.multimodal_reader import MultimodalReader
from service.data_ingestion.readers.office_image_reader import (
    NoEmbeddedImages,
    OfficeImageReader,
)
from service.data_ingestion.readers.excel_reader import ExcelReader
from service.data_ingestion.readers.file_reader import FileReader
from service.data_ingestion.series.splitter import build_series_catalog
from service.data_ingestion.series_manager import allocate_session_dir
from service.monitoring import trace
from service.observability import get_logger

logger = get_logger(__name__)


def _normalize_columns(df):
    """清洗列名：去首尾空白、换行/制表符压成空格、重复列名加后缀。

    手写 CSV / Excel 常见 ``" 城市 "``、``"销售额\\n"`` 或重复表头；不统一会让
    列语义识别失败，也会让 parquet 因重复列名报错。
    """
    if getattr(df.columns, "nlevels", 1) > 1:
        return df  # MultiIndex 列交给 reader，避免破坏层级
    names: list[str] = []
    used: set[str] = set()
    changed = False
    for col in df.columns:
        base = re.sub(r"\s+", " ", str(col).replace("\x00", " ")).strip() or "Unnamed"
        name = base
        suffix = 1
        while name in used:
            name = f"{base}.{suffix}"
            suffix += 1
        used.add(name)
        if name != col:
            changed = True
        names.append(name)
    if not changed:
        return df
    result = df.copy()
    result.columns = names
    return result


def _assemble_profile(
    raw_tables: list[RawTable],
    session_dir: Path,
    save_raw: bool = False,
    clean_rules: dict | None = None,
) -> DataProfile:
    """把 reader 产出的 RawTable 拆分 series、落盘，组装主 DataProfile。

    Args:
        raw_tables: reader 产出的原始表列表（>=1）
        session_dir: 当前会话目录（系列 parquet + manifest.json 落于此）
        save_raw: True 时把归一化后的原始表也落盘到 ``<session>/raw/``，
            供数据预览页导出「抽表结果」；图表任务默认关闭
        clean_rules: 清洗规则（data_cleaning.applier 格式），在数值归一化之后、
            拆 series 之前应用；规则与日志随会话落盘，原始表先于清洗保存，
            导出可对照清洗前后（FR-07/09）

    Returns:
        主 DataProfile（series_catalog 含全部 series，related_tables 含其余表）
    """
    # 先把 "1,200" / "12.5%" / "(1,200)" 这类数值文本转成真正的数值，
    # 否则会被 profiler 当成维度，series 拆分和图表都会退化。
    for rt in raw_tables:
        if getattr(rt, "df", None) is None:
            continue
        rt.df = _normalize_columns(rt.df)
        if not rt.df.empty:
            rt.df = coerce_numeric_columns(rt.df)

    if save_raw:
        _save_raw_tables(raw_tables, session_dir)

    # 数据体检 + 清洗规则（批次 2）：体检总是执行（只读），
    # 清洗仅在提供规则时进行；失败即停，保持原表并记录日志。
    quality_map: dict[str, dict] = {}
    clean_log: dict | None = None
    if clean_rules:
        _persist_clean_meta(session_dir, clean_rules, key="clean_rules.json")
        for rt in raw_tables:
            if getattr(rt, "df", None) is None or rt.df.empty:
                continue
            from service.data_cleaning.applier import apply_rules

            df_clean, log = apply_rules(rt.df, clean_rules)
            if not log.get("ok"):
                clean_log = log
                quality_map[rt.name] = {"error": log.get("error")}
                continue
            if clean_log is None:
                clean_log = log
            rt.df = df_clean
    for rt in raw_tables:
        if getattr(rt, "df", None) is None or rt.df.empty:
            continue
        from service.data_cleaning.quality import profile_quality

        quality_map[rt.name] = profile_quality(rt.df)

    if clean_log:
        _persist_clean_meta(session_dir, clean_log, key="clean_log.json")

    catalog = build_series_catalog(raw_tables, session_dir)

    # 主 profile 用第一个 raw table 的画像
    primary = raw_tables[0]
    profile = build_profile_from_df(
        primary.df, primary.name, primary.source_kind, primary.source_path
    )
    profile.session_dir = str(session_dir)
    profile.series_catalog = catalog
    profile.quality = quality_map.get(primary.name)
    profile.clean_log = clean_log
    # ★ 透传降级信息（任一 raw_table 降级即标记）
    for rt in raw_tables:
        if rt.degraded:
            profile.degraded = True
            profile.degraded_reason = rt.degraded_reason or profile.degraded_reason
            break

    # 其余表作为 related_tables（保持多 sheet / 多文件语义）
    if len(raw_tables) > 1:
        related = []
        for rt in raw_tables[1:]:
            p = build_profile_from_df(rt.df, rt.name, rt.source_kind, rt.source_path)
            p.session_dir = str(session_dir)
            p.series_catalog = catalog
            p.quality = quality_map.get(rt.name)
            p.clean_log = clean_log
            related.append(p)
        profile.related_tables = related

    return profile


def _persist_clean_meta(session_dir: Path, payload: dict, *, key: str) -> None:
    """把清洗规则 / 日志随会话落盘（可复现，弱依赖：失败仅记日志）。"""
    try:
        path = Path(session_dir) / key
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as exc:
        logger.warning("clean_meta_persist_failed", key=key, error=str(exc))


def _save_raw_tables(raw_tables: list[RawTable], session_dir: Path) -> None:
    """把归一化后的原始表写到 ``<session>/raw/``（数据预览导出用）。

    只存 parquet + manifest；导出时再转 CSV。图表任务不调用，避免额外磁盘/耗时。
    """
    raw_dir = Path(session_dir) / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    meta: list[dict] = []
    for index, raw in enumerate(raw_tables):
        if raw.df is None:
            continue
        df = raw.df.reset_index(drop=True)
        try:
            df.to_parquet(raw_dir / f"raw_{index}.parquet", index=False)
        except Exception as exc:
            # 原始表导出是附加能力，不因为它失败而让整个预览/接入失败
            logger.warning(
                "raw_table_save_failed",
                index=index,
                table=raw.name,
                error=str(exc),
            )
            continue
        meta.append(
            {
                "index": index,
                "name": raw.name,
                "rows": int(len(df)),
                "columns": [str(col) for col in df.columns],
            }
        )
    (raw_dir / "manifest.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


@trace(category="ingest")
async def ingest(source: DataSource, clean_rules: dict | None = None) -> DataProfile:
    """统一数据接入入口（v4，无 DuckDB）。

    分配会话目录 -> 路由 reader（返回 list[RawTable]）-> 拆分 series 落盘 -> 组装 DataProfile。
    数据以语义 series（.parquet + manifest.json）存储于会话目录。

    Args:
        source: 数据源描述
        clean_rules: 可选清洗规则（批次 2），在拆 series 前应用

    Returns:
        DataProfile 对象（含 series_catalog）
    """
    t0 = time.perf_counter()
    session_id, session_dir = allocate_session_dir()
    t_path = time.perf_counter()

    try:
        raw_tables = await asyncio.to_thread(_route, session_dir, source)
        t_route = time.perf_counter()
        save_raw = bool((source.options or {}).get("save_raw"))
        profile = await asyncio.to_thread(
            _assemble_profile, raw_tables, session_dir, save_raw, clean_rules
        )
        t_assemble = time.perf_counter()
        logger.info(
            "ingest 完成",
            route_s=t_route - t_path,
            assemble_s=t_assemble - t_route,
            kind=source.kind,
            table=profile.table_name,
            rows=profile.row_count,
            n_series=len(profile.series_catalog.series) if profile.series_catalog else 0,
            session_id=session_id,
        )
        return profile
    except DataTooLargeError as e:
        # 用户数据规模问题：不算服务异常，不打完整堆栈
        logger.warning(
            "ingest data too large",
            after_s=time.perf_counter() - t0,
            kind=source.kind,
            error=str(e),
        )
        shutil.rmtree(session_dir, ignore_errors=True)
        raise
    except Exception:
        t_err = time.perf_counter()
        logger.error(
            "ingest ERROR",
            after_s=t_err - t0,
            kind=source.kind,
            exc_info=True,
        )
        # 失败时不留半成品会话目录（空目录不会被 24h 清理逻辑识别）
        shutil.rmtree(session_dir, ignore_errors=True)
        raise


def _route(_session_dir: Path, source: DataSource) -> list[RawTable]:
    """根据数据源类型路由到对应 reader，返回 list[RawTable]。"""
    kind = source.kind

    if kind == "file":
        return _route_file(source)
    elif kind == "database":
        return _route_database(source)
    elif kind == "api":
        return _route_api(source)
    elif kind == "archive":
        return _route_archive(source)
    elif kind == "document":
        return _route_document(source)
    else:
        raise ValueError(f"未知的数据源类型: {kind}")


def _mark_degraded(tables: list[RawTable], reason: str) -> list[RawTable]:
    """给回退产出的表打降级标记，让上游 agent_logs 能看到。"""
    for table in tables:
        table.degraded = True
        table.degraded_reason = reason
    return tables


def _is_degenerate(tables: list[RawTable]) -> bool:
    """判断解析结果是否退化成纯文本（无真实表格结构）。

    DocumentReader 对无表格的 PDF/图片会返回单列 content 表，
    这种情况应交给多模态视觉模型重试。
    """
    if not tables:
        return True
    return all(
        getattr(t.df, "shape", (0, 0))[1] <= 1 for t in tables if getattr(t, "df", None) is not None
    )


def _route_file(source: DataSource) -> list[RawTable]:
    """路由文件类型。根据扩展名选择 reader。"""
    path = source.path
    if not path:
        raise ValueError("file 类型数据源必须提供 path")

    hint = str(source.options.get("vision_hint", "") or "")
    vision_cfg = source.options.get("vision") or None
    # None = 交给 VISION_MULTI_TABLE 环境变量；True = 本次请求强制多表
    multi_table = bool(source.options.get("vision_multi_table")) or None

    # 优先级: 专用格式 > 多模态 > 文档格式 > 通用格式
    if FileReader.can_handle(path):
        return FileReader.read(path, table_name=source.name)
    elif ExcelReader.can_handle(path):
        try:
            return ExcelReader.read(path, table_name=source.name)
        except DataTooLargeError:
            # 超限是数据规模问题，不是"纯图表工作簿"：直接拒绝，不尝试内嵌图片
            raise
        except Exception as e:
            # 纯图表工作簿（只有粘贴的图、没有数据区）走内嵌图片抽表
            if OfficeImageReader.can_handle(path):
                logger.info("表格解析失败，尝试内嵌图片抽表", path=path, error=str(e))
                try:
                    return OfficeImageReader.read(
                        path,
                        table_name=source.name,
                        hint=hint,
                        vision_cfg=vision_cfg,
                        multi_table=multi_table,
                    )
                except Exception as img_error:
                    logger.warning(
                        "内嵌图片兜底失败，保留原始错误", path=path, error=str(img_error)
                    )
            raise
    elif MultimodalReader.is_image(path):
        # 图片：视觉模型优先，失败回退 Unstructured OCR
        try:
            return MultimodalReader.read(
                path,
                table_name=source.name,
                hint=hint,
                vision_cfg=vision_cfg,
                multi_table=multi_table,
            )
        except Exception as e:
            logger.warning("多模态识别失败，回退 OCR", path=path, error=str(e))
            try:
                tables = DocumentReader.read(path, table_name=source.name)
            except Exception as ocr_error:
                raise ValueError(
                    f"图片解析失败：多模态识别不可用({type(e).__name__}: {e})，"
                    f"OCR 回退同样失败({type(ocr_error).__name__}: {ocr_error})"
                ) from ocr_error
            if _is_degenerate(tables):
                raise ValueError(
                    f"图片解析失败：多模态识别未提取到表格({type(e).__name__}: {e})，"
                    "OCR 回退也只得到纯文本"
                ) from e
            return _mark_degraded(tables, f"multimodal_failed: {e}")
    elif LlmTabularReader.can_handle(path):
        # 文档类文本（HTML/Markdown/TXT/日志）：优先 LLM 表格化，失败回退 DocumentReader
        try:
            return LlmTabularReader.read(path, table_name=source.name)
        except Exception as e:
            logger.warning("LLM 表格化失败，回退 DocumentReader", path=path, error=str(e))
            tables = DocumentReader.read(path, table_name=source.name)
            # ★ 标记降级，让上游 plan_generator / agent_logs 看到
            reason = f"llm_tabular_failed: {e}"
            return _mark_degraded(tables, reason)
    elif DocumentReader.can_handle(path):
        try:
            tables = DocumentReader.read(path, table_name=source.name)
        except Exception as e:
            # Word/PPT 只有图片、文字层没有内容时，直接走内嵌图片抽表
            if OfficeImageReader.can_handle(path):
                logger.info("文档解析失败，尝试内嵌图片抽表", path=path, error=str(e))
                try:
                    return OfficeImageReader.read(
                        path,
                        table_name=source.name,
                        hint=hint,
                        vision_cfg=vision_cfg,
                        multi_table=multi_table,
                    )
                except Exception as img_error:
                    logger.warning(
                        "内嵌图片兜底失败，保留原始错误", path=path, error=str(img_error)
                    )
            raise

        # 文字层解析退化（只剩单列文本）时，用视觉模型兜底：
        # PDF -> 整页渲染；Office 文档 -> 只取内嵌图片
        if _is_degenerate(tables):
            try:
                if MultimodalReader.is_pdf(path):
                    return MultimodalReader.read(
                        path,
                        table_name=source.name,
                        hint=hint,
                        vision_cfg=vision_cfg,
                        multi_table=multi_table,
                    )
                if OfficeImageReader.can_handle(path):
                    return OfficeImageReader.read(
                        path,
                        table_name=source.name,
                        hint=hint,
                        vision_cfg=vision_cfg,
                        multi_table=multi_table,
                    )
            except NoEmbeddedImages:
                # 纯文字文档没有图片：保留文字解析结果，不算降级
                return tables
            except Exception as e:
                logger.warning("视觉兜底失败，保留文本解析结果", path=path, error=str(e))
                return _mark_degraded(tables, f"multimodal_failed: {e}")
        return tables
    elif ArchiveReader.can_handle(path):
        return ArchiveReader.read(path, table_name=source.name)
    else:
        ext = Path(path).suffix.lower()
        raise ValueError(f"不支持的文件格式: {ext}")


def _route_database(source: DataSource) -> list[RawTable]:
    """路由数据库类型。"""
    from service.data_ingestion.readers.database_reader import DatabaseReader

    if not source.db_type:
        raise ValueError("database 类型数据源必须提供 db_type")

    db_config = source.db_config or {}
    options = source.options

    return DatabaseReader.read(
        db_config=db_config,
        db_type=source.db_type,
        table_name=source.name,
        query=options.get("query"),
        tables=options.get("tables"),
    )


def _route_api(source: DataSource) -> list[RawTable]:
    """路由 API 类型。"""
    from service.data_ingestion.readers.api_reader import ApiReader

    api_params = source.api_params or {}
    options = source.options

    api_type = None
    url = None
    if source.path:
        if source.path in ApiReader.BUILTIN_APIS:
            api_type = source.path
        else:
            url = source.path
    elif "api_type" in options:
        api_type = options["api_type"]
    elif "url" in options:
        url = options["url"]

    return ApiReader.read(
        api_type=api_type,
        url=url,
        params=api_params,
        table_name=source.name,
        method=options.get("method", "GET"),
        headers=options.get("headers"),
        body=options.get("body"),
    )


def _route_archive(source: DataSource) -> list[RawTable]:
    """路由压缩包类型。"""
    if not source.path:
        raise ValueError("archive 类型数据源必须提供 path")
    return ArchiveReader.read(source.path, table_name=source.name)


def _route_document(source: DataSource) -> list[RawTable]:
    """路由文档类型 (PDF/DOCX/图片)。"""
    if not source.path:
        raise ValueError("document 类型数据源必须提供 path")
    # 图片 / Office 文档（内嵌图片）走统一的 file 路由，享受多模态兜底
    if MultimodalReader.is_image(source.path) or OfficeImageReader.can_handle(source.path):
        return _route_file(source)
    strategy = source.options.get("strategy", "auto")
    return DocumentReader.read(source.path, table_name=source.name, strategy=strategy)


# ------------------------------------------------------------------
# 便捷函数
# ------------------------------------------------------------------

@trace(category="ingest")
def build_file_options(
    hint: str = "", vision_cfg: dict | None = None, multi_table: bool = False
) -> dict:
    """构造 file 类型 DataSource 的 options（多模态提示 + 模型凭证 + 多表开关）。

    Args:
        hint: 用户分析意图（多模态选主表）
        vision_cfg: 视觉模型凭证
        multi_table: True 时把图片/PDF/Office 内嵌图片里的每张表都抽出来；
            不设置则交给 ``VISION_MULTI_TABLE`` 环境变量决定
    """
    options: dict = {}
    if hint:
        options["vision_hint"] = hint
    if vision_cfg:
        options["vision"] = vision_cfg
    if multi_table:
        options["vision_multi_table"] = True
    return options


async def ingest_files(
    paths: list[str],
    names: list[str] | None = None,
    hint: str = "",
    vision_cfg: dict | None = None,
    multi_table: bool = False,
    save_raw: bool = False,
    clean_rules: dict | None = None,
) -> DataProfile:
    """接入多个文件到同一个会话目录。

    所有文件的 series 汇总到一个会话（共享 manifest.json / 同一 datasets_dir），
    第一个文件的 DataProfile 作为主 profile，其余放入 related_tables。

    Args:
        paths: 文件路径列表
        names: 对应的表名列表 (可选，默认从文件名推导)
        hint: 用户分析意图（透传给多模态 reader，帮助选主表）
        vision_cfg: 视觉模型凭证 {"base_url","api_key"}（透传给多模态 reader）
        multi_table: True 时抽出每张表（一图多表 / PDF 多表 / Office 内嵌图多表）
        save_raw: True 时把原始表额外落盘，供数据预览导出
        clean_rules: 可选清洗规则（批次 2），所有表统一应用

    Returns:
        主 DataProfile (related_tables 包含其余文件)
    """
    if not paths:
        raise ValueError("paths 不能为空")

    if len(paths) == 1:
        name = names[0] if names else None
        options = build_file_options(hint, vision_cfg, multi_table)
        if save_raw:
            options["save_raw"] = True
        return await ingest(
            DataSource(
                kind="file",
                path=paths[0],
                name=name,
                options=options,
            ),
            clean_rules=clean_rules,
        )

    t0 = time.perf_counter()
    logger.info("开始接入 N 个文件", count=len(paths))
    session_id, session_dir = allocate_session_dir()
    logger.info("ingest_files session_dir", session_id=session_id, dir=str(session_dir))

    try:
        all_raw: list[RawTable] = []
        # 多文件（尤其多张图片/PDF）逐个走视觉模型时串行会累加耗时；
        # 受 INGEST_FILE_CONCURRENCY 限制并发读取，结果顺序仍按输入文件。
        from service.runtime.utils import get_env_int

        max_parallel = max(1, min(get_env_int("INGEST_FILE_CONCURRENCY", 3), len(paths)))
        semaphore = asyncio.Semaphore(max_parallel)

        async def _route_one(index: int, path: str):
            async with semaphore:
                name = names[index] if names else None
                source = DataSource(
                    kind="file",
                    path=path,
                    name=name,
                    options=build_file_options(hint, vision_cfg, multi_table),
                )
                started = time.perf_counter()
                raws = await asyncio.to_thread(_route_file, source)
                return index, raws, time.perf_counter() - started

        routed = await asyncio.gather(
            *(_route_one(index, path) for index, path in enumerate(paths))
        )
        for index, raws, elapsed in routed:
            logger.info(
                "ingest_files file",
                index=f"{index + 1}/{len(paths)}",
                name=Path(paths[index]).name,
                n_raw=len(raws),
                time_s=elapsed,
            )
            all_raw.extend(raws)

        profile = await asyncio.to_thread(
            _assemble_profile, all_raw, session_dir, save_raw, clean_rules
        )
        logger.info(
            "ingest_files assemble",
            related=len(profile.related_tables),
            n_series=len(profile.series_catalog.series) if profile.series_catalog else 0,
            total_s=time.perf_counter() - t0,
        )
        return profile
    except DataTooLargeError as e:
        logger.warning(
            "ingest_files data too large",
            after_s=time.perf_counter() - t0,
            n_files=len(paths),
            error=str(e),
        )
        shutil.rmtree(session_dir, ignore_errors=True)
        raise
    except Exception:
        logger.error(
            "ingest_files ERROR",
            after_s=time.perf_counter() - t0,
            n_files=len(paths),
            exc_info=True,
        )
        shutil.rmtree(session_dir, ignore_errors=True)
        raise


async def ingest_file(path: str, name: str | None = None) -> DataProfile:
    """便捷入口: 从文件路径自动检测类型并接入。

    统一走 kind="file"（``_route_file`` 已覆盖图片/PDF/文档/压缩包），
    保证图片与 PDF 也能走到多模态 reader。
    """
    kind = "archive" if ArchiveReader.can_handle(path) else "file"
    return await ingest(DataSource(kind=kind, path=path, name=name))


async def ingest_database(
    db_config: dict,
    db_type: str = "postgresql",
    tables: list[str] | None = None,
    query: str | None = None,
) -> DataProfile:
    """便捷入口: 从数据库接入。"""
    return await ingest(DataSource(
        kind="database",
        db_type=db_type,
        db_config=db_config,
        options={"tables": tables, "query": query},
    ))