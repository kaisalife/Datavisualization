"""QueryEngine 之外的自建 LLM 调用点统一 token 上报。

背景：多模态表格化 / LLM 表格化 / 技能润色等链路自建 ``ChatOpenAI``，
token 用量原先不进任何统计，"单任务 token ≤ 0.3M"（AC-14）口径漏计这三条链路。
本模块提供与 ``query_engine.run_prompt`` 同一口径的上报：

- 有任务上下文（``TraceContext`` 设置的 ``_task_id``）→ ``trace_store.add_tokens``
  累加 + ``ws_streamer`` 广播（字段与 query_engine 的 token 事件兼容）；
- 无任务上下文（数据预览接口、技能润色等）→ 仅记结构化日志，不影响主流程。

所有上报失败都静默吞掉：监控永远不能拖垮数据接入主链路。
"""

from __future__ import annotations


def llm_model_name(llm) -> str:
    """从 LangChain 模型对象取模型名（测试注入的假对象返回空串）。"""
    for attr in ("model_name", "model"):
        value = getattr(llm, attr, None)
        if value:
            return str(value)
    return ""


def _usage_pair(usage: dict) -> tuple[int, int]:
    """把 input/output 或 prompt/completion 命名的用量统一成二元组。"""
    prompt = usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0
    completion = usage.get("output_tokens", usage.get("completion_tokens", 0)) or 0
    return int(prompt), int(completion)


def extract_usage_pair(response) -> tuple[int, int]:
    """从响应提取**本次调用**的 (input_tokens, output_tokens)。

    兼容三种来源（与 ``QueryEngine._track_usage`` 同一逻辑，单一实现）：
    - LangChain AIMessage：``usage_metadata`` 或 ``response_metadata.token_usage``
    - BaseAgent 返回的 dict：``usage_metadata`` / ``usage``
    - 都没有：返回 (0, 0)，由调用方用 tiktoken 估算
    """
    if isinstance(response, dict):
        usage = response.get("usage_metadata") or response.get("usage") or {}
        return _usage_pair(usage)

    meta = getattr(response, "usage_metadata", None) or {}
    if not meta:
        meta = getattr(response, "response_metadata", None) or {}
        meta = meta.get("token_usage") or meta.get("usage") or {}
    return _usage_pair(meta)


def _estimate_pair(prompt, response, model_name: str) -> tuple[int, int]:
    """usage 缺失时用 tiktoken 估算（与 query_engine 同一计数器）。"""
    input_tokens = output_tokens = 0
    try:
        from service.runtime.budget.token_budget import count_tokens

        content = getattr(response, "content", None)
        if isinstance(response, dict):
            content = response.get("content")
        if content:
            output_tokens = count_tokens(str(content), model_name or "gpt-4o")
        if prompt is not None:
            input_tokens = count_tokens(str(prompt), model_name or "gpt-4o")
    except Exception:
        pass
    return input_tokens, output_tokens


def _task_cost_rmb(task_id: str) -> float:
    """按 trace_store 里累计的调用明细重算任务总成本（含外部调用）。"""
    try:
        from service.monitoring.trace_store import trace_store
        from service.runtime.cost.cost_tracker import calculate_cost

        calls = trace_store.get_tokens(task_id).get("calls") or []
        return round(sum(
            calculate_cost(
                str(call.get("model_name") or ""),
                int(call.get("prompt_tokens") or 0),
                int(call.get("completion_tokens") or 0),
            )
            for call in calls
        ), 6)
    except Exception:
        return 0.0


def track_llm_usage(
    response,
    prompt=None,
    *,
    llm=None,
    model_name: str = "",
    func_name: str = "",
) -> tuple[int, int]:
    """上报一次自建 LLM 调用的 token 用量，返回 (input_tokens, output_tokens)。

    Args:
        response: ``llm.invoke(...)`` 的返回（AIMessage / dict 均可）。
        prompt: 喂给模型的 prompt（ChatPromptValue / messages / 字符串），
            仅在响应缺 usage 时用于 tiktoken 估算。
        llm: 模型对象，用于取模型名；也可直接传 ``model_name``。
        model_name: 显式模型名，优先于 ``llm`` 推断。
        func_name: 调用方标识（如 ``multimodal_tabularize``），进日志与 ws 事件。
    """
    input_tokens, output_tokens = extract_usage_pair(response)
    if input_tokens == 0 and output_tokens == 0:
        input_tokens, output_tokens = _estimate_pair(prompt, response, model_name)
    model_name = model_name or llm_model_name(llm)

    try:
        from service.monitoring.tracer import _task_id

        task_id = _task_id.get("")
    except Exception:
        task_id = ""

    try:
        from service.observability import get_logger

        get_logger(__name__).info(
            "llm_usage_external",
            task_id=task_id,
            func_name=func_name,
            model_name=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
    except Exception:
        pass

    if not task_id or (input_tokens == 0 and output_tokens == 0):
        return input_tokens, output_tokens

    usage = {
        "prompt_tokens": input_tokens,
        "completion_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "model_name": model_name,
        "func_name": func_name or "external_llm",
    }
    try:
        from service.monitoring.trace_store import trace_store

        trace_store.add_tokens(task_id, usage)
        totals = trace_store.get_tokens(task_id)
        call_count = int(totals.get("call_count") or 0)
    except Exception:
        return input_tokens, output_tokens

    try:
        from service.monitoring.ws_streamer import ws_streamer

        ws_streamer.broadcast(task_id, {
            "type": "token",
            "task_id": task_id,
            "model_name": model_name,
            "func_name": usage["func_name"],
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "cumulative_total": int(totals.get("total_tokens") or 0),
            "call_index": call_count - 1,
            "cost_rmb": _task_cost_rmb(task_id),
        })
    except Exception:
        pass

    return input_tokens, output_tokens
