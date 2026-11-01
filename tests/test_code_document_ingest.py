"""代码/配置类文档接入的免 LLM 回归（开题“代码文档”要求）。

代码文件不按表格解析，而是走 LLM 表格化：先当纯文本读入，再由模型抽取其中的
常量表、清单或日志片段；抽取失败时回退 DocumentReader 并标记降级。
"""
from __future__ import annotations

import pandas as pd
import pytest

from service.data_ingestion.models import DataSource, RawTable
from service.data_ingestion.readers import document_reader, llm_tabular_reader
from service.data_ingestion.readers.llm_tabular_reader import LlmTabularReader
from service.data_ingestion.router import _route_file


@pytest.mark.parametrize(
    "filename",
    ["etl.py", "app.js", "Config.java", "query.sql", "deploy.sh", "params.yaml", "pom.xml"],
)
def test_code_and_config_files_are_tabularizable(filename):
    assert LlmTabularReader.can_handle(filename) is True


@pytest.mark.parametrize("filename", ["data.xlsx", "report.docx", "image.png", "noext"])
def test_non_text_files_are_not_tabularized(filename):
    assert LlmTabularReader.can_handle(filename) is False


def test_router_prefers_llm_tabular_for_code_file(tmp_path, monkeypatch):
    """代码文件应走 LLM 表格化，而不是直接落到 DocumentReader。"""
    code = tmp_path / "metrics.py"
    code.write_text('METRICS = [{"name": "p95", "value": 320}]\n', encoding="utf-8")

    calls: list[str] = []

    def fake_llm_read(path, **kwargs):
        calls.append("llm")
        return [RawTable(name="metrics", df=pd.DataFrame({"name": ["p95"], "value": [320]}),
                         source_kind="file", source_path=str(path))]

    def fail_doc_read(path, **kwargs):  # pragma: no cover - 不应被调用
        calls.append("doc")
        raise AssertionError("代码文件不应直接走 DocumentReader")

    monkeypatch.setattr(llm_tabular_reader.LlmTabularReader, "read", staticmethod(fake_llm_read))
    monkeypatch.setattr(document_reader.DocumentReader, "read", staticmethod(fail_doc_read))

    tables = _route_file(DataSource(kind="file", path=str(code), name="metrics"))

    assert calls == ["llm"]
    assert tables[0].df.to_dict("list") == {"name": ["p95"], "value": [320]}


def test_router_falls_back_to_document_reader_with_degraded_flag(tmp_path, monkeypatch):
    """LLM 表格化失败时回退 DocumentReader，并把降级原因透传给上游。"""
    code = tmp_path / "broken.py"
    code.write_text("x = 1\n", encoding="utf-8")

    def fail_llm_read(path, **kwargs):
        raise RuntimeError("模型不可用")

    def fake_doc_read(path, **kwargs):
        return [RawTable(name="broken", df=pd.DataFrame({"content": ["x = 1"]}),
                         source_kind="file", source_path=str(path))]

    monkeypatch.setattr(llm_tabular_reader.LlmTabularReader, "read", staticmethod(fail_llm_read))
    monkeypatch.setattr(document_reader.DocumentReader, "read", staticmethod(fake_doc_read))

    tables = _route_file(DataSource(kind="file", path=str(code), name="broken"))

    assert tables[0].degraded is True
    assert "llm_tabular_failed" in tables[0].degraded_reason
