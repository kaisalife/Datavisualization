"""自建 LLM 链路 token 上报（AC-14 口径补全）。

QueryEngine 之外的三条 ChatOpenAI 链路（多模态表格化 / LLM 表格化 / 技能润色）
统一经 ``service.monitoring.llm_usage.track_llm_usage`` 上报，任务上下文内
累加进 trace_store 并广播 ws（与 query_engine 同口径）。本文件覆盖：

- ``extract_usage_pair`` 三种来源（usage_metadata / response_metadata.token_usage / dict）；
- 任务上下文内外两种行为（无上下文只记日志，不进统计）；
- usage 缺失时的 tiktoken 估算回退（monkeypatch 计数器避免真实下载）；
- query_engine._track_usage 委托后与独立实现结果一致。
"""

import pytest
from langchain_core.messages import AIMessage

from service.monitoring.llm_usage import (
    extract_usage_pair,
    llm_model_name,
    track_llm_usage,
)
from service.monitoring.trace_store import trace_store
from service.monitoring.tracer import TraceContext


class _FakeLLM:
    """带模型名的假 LLM（chat 对象仅需响应 model_name 属性）。"""

    model_name = "glm-4.6"


class _FakeWS:
    """记录 send() 载荷的假 WebSocket。"""

    def __init__(self):
        self.sent = []

    def send(self, data):
        self.sent.append(data)


@pytest.fixture()
def _fake_ws():
    from service.monitoring.ws_streamer import ws_streamer

    ws = _FakeWS()
    ws_streamer.register("t-usage-ws", ws)
    yield ws
    ws_streamer.unregister("t-usage-ws", ws)


# ── extract_usage_pair ────────────────────────────────────────


def test_extract_from_usage_metadata():
    msg = AIMessage(content="ok", usage_metadata={"input_tokens": 11, "output_tokens": 7, "total_tokens": 18})
    assert extract_usage_pair(msg) == (11, 7)


def test_extract_from_response_metadata_token_usage():
    msg = AIMessage(content="ok")
    msg.response_metadata = {"token_usage": {"prompt_tokens": 5, "completion_tokens": 3}}
    assert extract_usage_pair(msg) == (5, 3)


def test_extract_from_dict_and_missing():
    assert extract_usage_pair({"usage": {"prompt_tokens": 4, "completion_tokens": 2}}) == (4, 2)
    assert extract_usage_pair({"content": "no usage here"}) == (0, 0)
    assert extract_usage_pair(AIMessage(content="bare")) == (0, 0)


def test_llm_model_name():
    assert llm_model_name(_FakeLLM()) == "glm-4.6"
    assert llm_model_name(object()) == ""


# ── track_llm_usage：任务上下文内外 ───────────────────────────


def test_track_without_task_context_only_logs():
    resp = AIMessage(content="ok", usage_metadata={"input_tokens": 9, "output_tokens": 4, "total_tokens": 13})
    pair = track_llm_usage(resp, llm=_FakeLLM(), func_name="llm_tabular")
    assert pair == (9, 4)


def test_track_with_task_context_accumulates():
    task_id = "t-usage-acc"
    with TraceContext(task_id=task_id):
        track_llm_usage(
            AIMessage(content="a", usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}),
            llm=_FakeLLM(),
            func_name="multimodal_tabularize",
        )
        track_llm_usage(
            AIMessage(content="b", usage_metadata={"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}),
            llm=_FakeLLM(),
            func_name="multimodal_tabularize_repair",
        )

    totals = trace_store.get_tokens(task_id)
    assert totals["total_prompt_tokens"] == 13
    assert totals["total_completion_tokens"] == 7
    assert totals["total_tokens"] == 20
    assert totals["call_count"] == 2
    assert {c["func_name"] for c in totals["calls"]} == {
        "multimodal_tabularize",
        "multimodal_tabularize_repair",
    }


def test_track_broadcasts_ws_event(_fake_ws):
    task_id = "t-usage-ws"
    with TraceContext(task_id=task_id):
        track_llm_usage(
            AIMessage(content="a", usage_metadata={"input_tokens": 100, "output_tokens": 40, "total_tokens": 140}),
            llm=_FakeLLM(),
            func_name="llm_tabular",
        )

    assert len(_fake_ws.sent) == 1
    event = __import__("json").loads(_fake_ws.sent[0])
    assert event["type"] == "token"
    assert event["task_id"] == task_id
    assert event["model_name"] == "glm-4.6"
    assert event["cumulative_total"] == 140
    assert event["call_index"] == 0
    assert event["cost_rmb"] >= 0


# ── 估算回退 ──────────────────────────────────────────────────


def test_estimate_fallback_when_usage_missing(monkeypatch):
    import service.runtime.budget.token_budget as token_budget

    monkeypatch.setattr(
        token_budget, "count_tokens",
        lambda text, model="gpt-4o": max(1, len(str(text)) // 4),
    )

    class _BareResp:
        content = "hello world"  # 无 usage_metadata / response_metadata

    pair = track_llm_usage(_BareResp(), prompt="x" * 40, llm=_FakeLLM(),
                           func_name="skill_polish")
    assert pair[0] > 0 and pair[1] > 0


# ── query_engine 委托一致性 ───────────────────────────────────


def test_query_engine_track_usage_delegates():
    from service.runtime.query_engine import QueryEngine

    msg = AIMessage(content="ok", usage_metadata={"input_tokens": 6, "output_tokens": 1, "total_tokens": 7})
    assert QueryEngine._track_usage(object(), msg) == extract_usage_pair(msg)
