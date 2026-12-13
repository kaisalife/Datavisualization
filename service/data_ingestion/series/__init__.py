"""series 包（v4）：语义化、面向可视化的数据切片。

- models:   SemanticSeries / SeriesCatalog 数据结构（含 manifest 序列化）
- splitter: 一张表 -> 多条语义 series 的确定性启发式拆分 + 落盘
- runner:   load_series_df（从 .parquet 加载）
- snippet:  series_snippet（注入仅 df 的读取片段）
- writer:   write_manifest（落盘 manifest.json）

**不要在包初始化时急切 import runner/shape/splitter**：它们连带 pandas，
而 ``api.data_api`` 等启动路径只需要 models；PEP 562 惰性加载保持调用方写法不变。
"""

from __future__ import annotations

from typing import Any

_LAZY_ATTRS = {
    "SemanticSeries": ("service.data_ingestion.series.models", "SemanticSeries"),
    "SeriesCatalog": ("service.data_ingestion.series.models", "SeriesCatalog"),
    "load_series_df": ("service.data_ingestion.series.runner", "load_series_df"),
    "series_snippet": ("service.data_ingestion.series.snippet", "series_snippet"),
    "compute_series_shape": ("service.data_ingestion.series.shape", "compute_series_shape"),
    "format_shape_summary": ("service.data_ingestion.series.shape", "format_shape_summary"),
    "suggest_chart_types": ("service.data_ingestion.series.shape", "suggest_chart_types"),
    "build_series_catalog": ("service.data_ingestion.series.splitter", "build_series_catalog"),
    "split_raw_table": ("service.data_ingestion.series.splitter", "split_raw_table"),
    "write_manifest": ("service.data_ingestion.series.splitter", "write_manifest"),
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
    "SemanticSeries",
    "SeriesCatalog",
    "build_series_catalog",
    "split_raw_table",
    "write_manifest",
    "load_series_df",
    "series_snippet",
    "compute_series_shape",
    "format_shape_summary",
    "suggest_chart_types",
]
