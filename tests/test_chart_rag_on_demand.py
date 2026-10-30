"""按需 RAG（CHART_RAG_MODE）模式分支与 debug 注入点的免 LLM 回归。

消融实验（docs/消融实验报告_2026-10-30.md §4.2）显示：强先验模型首轮生成
不依赖 RAG 参考文档，但 debug/修错是它有边际价值的场景。据此实现
``CHART_RAG_MODE=on_demand``——首轮不检索（省 prompt token），进入 debug
轮次才检索注入。本文件锁定该行为分支与模板兼容性。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from service.pipeline.chart_debugger import _build_debug_message
from service.pipeline.chart_generator import _reference_docs_for_attempt


class _FakeRetriever:
    """最小检索器桩：任意 query 返回一篇示例文档（无 source，走回退不过滤）。"""

    def __init__(self, content: str = "Bar 双轴示例代码"):
        self._content = content
        self.calls: list[str] = []

    def retrieve(self, query: str) -> list:
        self.calls.append(query)
        return [SimpleNamespace(page_content=self._content, metadata={})]


@pytest.fixture
def plan() -> dict:
    return {"plan_id": "1", "chart_type": "Bar", "plan_name": "排行"}


def test_retriever_none_returns_empty_in_any_mode(plan, monkeypatch):
    monkeypatch.setenv("CHART_RAG_MODE", "on_demand")
    assert _reference_docs_for_attempt(None, plan, attempt=0) == ""
    assert _reference_docs_for_attempt(None, plan, attempt=1) == ""


def test_default_mode_is_on_demand(plan, monkeypatch):
    """2026-10-31 起默认 on_demand（12 场景行业 e2e 复验后切换）。"""
    monkeypatch.delenv("CHART_RAG_MODE", raising=False)
    assert _reference_docs_for_attempt(_FakeRetriever(), plan, attempt=0) == ""


def test_always_mode_retrieves_on_first_attempt(plan, monkeypatch):
    monkeypatch.setenv("CHART_RAG_MODE", "always")  # 5.0 之前的历史行为，逃生口保留
    retriever = _FakeRetriever()
    docs = _reference_docs_for_attempt(retriever, plan, attempt=0)
    assert "Bar 双轴示例代码" in docs
    assert retriever.calls, "always 模式首轮必须检索"


def test_on_demand_skips_first_attempt_retrieval(plan, monkeypatch):
    monkeypatch.setenv("CHART_RAG_MODE", "on_demand")
    retriever = _FakeRetriever()
    assert _reference_docs_for_attempt(retriever, plan, attempt=0) == ""
    assert retriever.calls == [], "on_demand 首轮不得发起检索"


def test_on_demand_retrieves_on_debug_attempts(plan, monkeypatch):
    monkeypatch.setenv("CHART_RAG_MODE", "on_demand")
    retriever = _FakeRetriever()
    docs = _reference_docs_for_attempt(retriever, plan, attempt=1)
    assert "Bar 双轴示例代码" in docs
    assert _reference_docs_for_attempt(retriever, plan, attempt=2)
    assert len(retriever.calls) == 1  # 同 plan 同 query 命中 chart_rag 进程内缓存


def test_mode_is_case_insensitive(plan, monkeypatch):
    monkeypatch.setenv("CHART_RAG_MODE", "ON_DEMAND")
    assert _reference_docs_for_attempt(_FakeRetriever(), plan, attempt=0) == ""


def test_debug_message_injects_reference_docs():
    message = _build_debug_message(
        plan_details="{}", failed_code="pass", error="KeyError: x",
        dataset_summary="{}", read_recipe_hint="(无)",
        reference_docs="Bar 双轴示例代码",
    )
    assert "pyecharts 参考示例" in message
    assert "Bar 双轴示例代码" in message


def test_debug_message_without_docs_has_no_empty_section():
    message = _build_debug_message(
        plan_details="{}", failed_code="pass", error="KeyError: x",
        dataset_summary="{}", read_recipe_hint="(无)",
        reference_docs="",
    )
    assert "pyecharts 参考示例" not in message


def test_debug_prompt_template_keeps_reference_docs_slot_with_default():
    """debug prompt 模板有 reference_docs 槽位，旧调用不传时以 (无) 兜底。"""
    from prompts.chart_gen_prompt import get_agent_debug_chart_prompt

    prompt = get_agent_debug_chart_prompt().invoke({
        "plan_details": "{}",
        "failed_code": "pass",
        "error_message": "KeyError",
        "data_preview": "",
    })
    text = "\n".join(str(m.content) for m in prompt.to_messages())
    assert "pyecharts 参考示例" in text
    assert "(无)" in text

    prompt2 = get_agent_debug_chart_prompt().invoke({
        "plan_details": "{}",
        "failed_code": "pass",
        "error_message": "KeyError",
        "data_preview": "",
        "reference_docs": "Line 多系列示例",
    })
    text2 = "\n".join(str(m.content) for m in prompt2.to_messages())
    assert "Line 多系列示例" in text2
