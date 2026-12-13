"""后台预热重模块，缩短首个任务的等待时间。

`service/__init__.py` 改成惰性导入后，沙箱不再为每张图付 ~30s 的 import 成本；
但进程内**第一个任务**的 worker 线程仍要首次 import pipeline（agent / langchain /
pandas），实测约 10–20 秒。启动时用守护线程分级预热（只 import，不建 retriever、
不连 MCP），服务可立即接受请求，用户真正提交任务时通常已预热完成。

分级（每级独立日志与耗时，便于持续监控启动回归）：
1. **core**：pipeline / agent / data_ingestion（不含 torch）——提交任务最早需要的；
2. **RAG 模块栈**：``import RAG.RAG_main``（torch / chromadb / sentence_transformers），
   只导入模块不建 retriever；默认开启（与旧行为内存对齐——chart_executor 曾在模块级
   导入 RAG），``SERVICE_WARMUP_RAG_STACK=0`` 可关闭（低内存 / 纯图表部署）；
3. **retriever**：加载 embedding 模型（约 2.4GB / 数秒）——默认关闭，
   显式 ``SERVICE_WARMUP_RAG=1`` 才预热。

预热失败只记 warning：真实任务仍会按需导入并暴露原始错误。
"""
from __future__ import annotations

import os
import threading
import time

from service.observability import get_logger

logger = get_logger(__name__)

_lock = threading.Lock()
_warmup_thread: threading.Thread | None = None


def _env_flag(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def _rag_stack_warmup_enabled() -> bool:
    """是否导入 RAG 模块栈（SERVICE_WARMUP_RAG_STACK，默认开启）。"""
    return _env_flag("SERVICE_WARMUP_RAG_STACK", "1")


def _rag_warmup_enabled() -> bool:
    """是否预加载 RAG 检索器（SERVICE_WARMUP_RAG，默认关闭）。"""
    return _env_flag("SERVICE_WARMUP_RAG", "0")


def warm_up() -> None:
    """分级导入核心重模块（幂等，失败只记日志）。"""
    started = time.perf_counter()
    try:
        # core：pipeline / agent —— langchain、mcp 等重依赖的主要来源（不含 torch）
        import service.pipeline.service_main  # noqa: F401
        import service.pipeline.agent_pipeline  # noqa: F401
        import service.pipeline.chart_generator  # noqa: F401
        import agent.basic_agent  # noqa: F401
        import service.data_ingestion  # noqa: F401

        logger.info("core_warmup_done", elapsed_s=round(time.perf_counter() - started, 2))
    except Exception as e:
        # 预热失败不能影响服务启动；真实任务仍会按需导入并暴露原始错误
        logger.warning("core_warmup_failed", error=str(e), error_type=type(e).__name__)
        return

    # stage 2：RAG 模块栈。torch 3.8s / chromadb 3.7s / sentence_transformers 18.2s
    # （热盘），冷盘显著更久。只 import 模块，不建 retriever、不加载 embedding 模型。
    if _rag_stack_warmup_enabled():
        started = time.perf_counter()
        try:
            import RAG.RAG_main  # noqa: F401

            logger.info("rag_stack_warmup_done", elapsed_s=round(time.perf_counter() - started, 2))
        except Exception as e:
            logger.warning("rag_stack_warmup_failed", error=str(e), error_type=type(e).__name__)

    # stage 3：RAG 模型约 2.4GB / 首次加载几秒。默认不预热（避免启动即占内存）；
    # 明确以图表生成为主的部署可设 SERVICE_WARMUP_RAG=1，省掉首个任务的加载等待。
    if _rag_warmup_enabled():
        started = time.perf_counter()
        try:
            from RAG.RAG_main import get_default_retriever

            retriever = get_default_retriever()
            logger.info(
                "rag_warmup_done",
                elapsed_s=round(time.perf_counter() - started, 2),
                ready=retriever is not None,
            )
        except Exception as e:
            logger.warning(
                "rag_warmup_failed",
                error=str(e),
                error_type=type(e).__name__,
            )


def start_warmup() -> threading.Thread:
    """启动（或复用）后台预热线程。"""
    global _warmup_thread
    with _lock:
        if _warmup_thread is not None and _warmup_thread.is_alive():
            return _warmup_thread
        _warmup_thread = threading.Thread(
            target=warm_up,
            name="core-warmup",
            daemon=True,
        )
        _warmup_thread.start()
        return _warmup_thread
