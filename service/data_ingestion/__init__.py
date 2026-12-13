"""数据接入层 -- 基于 pandas + 语义 Series 的统一多源数据读取与归一化（v4）。

替代旧的 service/viz_data/ 模块，并移除了 DuckDB。
所有数据源读取为 DataFrame，拆分成面向可视化的语义 series 落盘。

核心入口:
    from service.data_ingestion import ingest, DataSource

    profile = await ingest(DataSource(kind="file", path="data.csv"))
    # profile.series_catalog.by_id("data.指标A") 取某条语义 series

**不要在包初始化时急切 import router/readers**：api.source_config 只为
`sql_safety` 这一个纯标准库轻量模块就触发本包初始化；曾经在这里急切导入
router → 全部 readers → pandas/openpyxl，让服务启动白付 ~1.7s。
现在用 PEP 562 惰性加载，只有真正访问门面属性时才导入对应模块。
"""

from __future__ import annotations

from typing import Any

_LAZY_ATTRS = {
    "DataProfile": ("service.data_ingestion.models", "DataProfile"),
    "DataSource": ("service.data_ingestion.models", "DataSource"),
    "RawTable": ("service.data_ingestion.models", "RawTable"),
    "build_file_options": ("service.data_ingestion.router", "build_file_options"),
    "ingest": ("service.data_ingestion.router", "ingest"),
    "ingest_files": ("service.data_ingestion.router", "ingest_files"),
    "SemanticSeries": ("service.data_ingestion.series.models", "SemanticSeries"),
    "SeriesCatalog": ("service.data_ingestion.series.models", "SeriesCatalog"),
}


def __getattr__(name: str) -> Any:
    """惰性导入门面属性（PEP 562）；导入失败时抛 ImportError。"""
    if name not in _LAZY_ATTRS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    import importlib

    module_name, attr = _LAZY_ATTRS[name]
    value = getattr(importlib.import_module(module_name), attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_ATTRS))


__all__ = [
    "DataProfile",
    "DataSource",
    "RawTable",
    "SemanticSeries",
    "SeriesCatalog",
    "build_file_options",
    "ingest",
    "ingest_files",
]
