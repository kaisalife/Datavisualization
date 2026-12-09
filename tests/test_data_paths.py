"""数据/缓存根目录相关路径覆盖回归。"""

from __future__ import annotations

from service.monitoring.stage_timer import StageTimer
from service.monitoring.trace_store import TraceStore
from service.runtime.constants import get_traces_dir


def test_trace_store_uses_temp_traces_dir(tmp_path, monkeypatch):
    target = tmp_path / "data-root" / "traces"
    monkeypatch.setenv("TEMP_TRACES_DIR", str(target))

    store = TraceStore()
    store.append("task-1", {"event": "demo"})
    store.flush("task-1")

    assert get_traces_dir() == target
    assert (target / "task-1.json").is_file()


def test_stage_timer_uses_temp_traces_dir(tmp_path, monkeypatch):
    target = tmp_path / "data-root" / "traces"
    monkeypatch.setenv("TEMP_TRACES_DIR", str(target))

    timer = StageTimer()
    with timer.stage("task-2", "ingest", "数据接入"):
        pass
    summary = timer.flush("task-2")

    assert summary["stages"]
    assert (target / "task-2_stages.json").is_file()
