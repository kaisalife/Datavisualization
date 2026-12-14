"""图表沙箱执行层（从 chart_generator.py 拆出）。

职责：
- _RENDER_HEADER: monkey-patch pyecharts render 路径 + DuckDB 连接注入（环境变量驱动）
- execute_chart_code: 沙箱执行 + 环境变量 + 产物重命名兜底

读取代码（read_code）由 chart_generator 从方法库物化后拼在代码正文前，
本层只负责执行与产物校验，不感知 recipe。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

from agent_tools.sandbox import run_python_safely
from service.observability import get_logger
from service.pipeline.chart_data_check import STATS_PREFIX
from service.runtime.utils import get_env_int

try:
    from pydantic import BaseModel, ConfigDict
except ImportError:
    BaseModel = None  # type: ignore
    ConfigDict = None  # type: ignore

logger = get_logger(__name__)

# 项目根（沙箱进程 extra_pythonpath，保证能 import 项目包）
PROJECT_ROOT = Path(__file__).parent.parent.parent

# 通过 header 注入 monkey-patch pyecharts 渲染路径，
# LLM 生成代码中 chart.render(...) 的 path 会被强制重定向到
# 环境变量 CHART_OUTPUT_DIR / CHART_OUTPUT_NAME 指定的位置。
_RENDER_HEADER = '''# --- auto-injected by chart_sandbox (unified render path) ---
import json as _json
import os as _os
from pathlib import Path as _Path

_CHART_OUTPUT_DIR = _os.environ.get("CHART_OUTPUT_DIR", ".")
_CHART_OUTPUT_NAME = _os.environ.get("CHART_OUTPUT_NAME", "render.html")
_os.makedirs(_CHART_OUTPUT_DIR, exist_ok=True)

try:
    from pyecharts.charts.base import Base as _PyBase

    try:
        from service.pipeline.chart_polish import polish_chart as _polish_chart
    except Exception as _pe:
        _polish_chart = None
        print(f"[chart_sandbox header] chart polish skipped: {_pe}")

    try:
        from service.pipeline.chart_data_check import (
            STATS_PREFIX as _STATS_PREFIX,
            summarize_chart_options as _summarize_chart_options,
        )
    except Exception as _de:
        _STATS_PREFIX = ""
        _summarize_chart_options = None
        print(f"[chart_sandbox header] chart data check skipped: {_de}")

    try:
        from service.pipeline.chart_reconcile import (
            reconcile_chart_options as _reconcile_chart_options,
        )
        from service.pipeline.chart_insight import insight_facts as _insight_facts
    except Exception as _re:
        _reconcile_chart_options = None
        _insight_facts = None
        print(f"[chart_sandbox header] reconcile/insight skipped: {_re}")

    _orig_render = _PyBase.render

    def _patched_render(self, *args, **kwargs):
        # 落盘前统一润色（配色/标签/千分位/边距/tooltip），不覆盖显式配置
        if _polish_chart is not None:
            try:
                _polish_chart(self, template=_os.environ.get("CHART_TEMPLATE", "business"))
            except Exception as _e:
                print(f"[chart_sandbox header] chart polish failed: {_e}")
        _stats = None
        if _summarize_chart_options is not None:
            try:
                _stats = _summarize_chart_options(getattr(self, "options", {}))
            except Exception as _e:
                print(f"[chart_sandbox header] chart data summary failed: {_e}")
        if _stats is not None and _reconcile_chart_options is not None:
            # 数值核对 + 事实洞察：只用注入的 df 与渲染结果，无 LLM 调用
            try:
                _df = globals().get("df")
                if _df is not None:
                    _opts = getattr(self, "options", {})
                    _rec = _reconcile_chart_options(_opts, _df)
                    if _rec:
                        _stats["reconcile"] = _rec
                    if _insight_facts is not None:
                        _ins = _insight_facts(_opts, _df, _rec)
                        if _ins:
                            _stats["insight"] = _ins
            except Exception as _e:
                print(f"[chart_sandbox header] reconcile failed: {_e}")
        if _stats is not None:
            print(_STATS_PREFIX + _json.dumps(_stats, ensure_ascii=False))
        target = _Path(_CHART_OUTPUT_DIR) / _CHART_OUTPUT_NAME
        # 丢弃 path 参数，统一改写为目标路径
        if args:
            args = (str(target),) + args[1:]
        else:
            kwargs["path"] = str(target)
        path = _orig_render(self, *args, **kwargs)
        # 渲染后就地内联 echarts 资产（失败保留 CDN 链接，不阻断出图）
        try:
            from service.pipeline.chart_asset_inliner import inline_rendered_html as _inline

            _inline_n, _kept = _inline(str(path))
            if _inline_n:
                print(f"[chart_sandbox header] inlined {_inline_n} asset(s), cdn left {_kept}")
        except Exception as _e:
            print(f"[chart_sandbox header] asset inline skipped: {_e}")
        return path

    _PyBase.render = _patched_render
except Exception as _e:
    print(f"[chart_sandbox header] pyecharts patch skipped: {_e}")

# --- end header ---

'''


if BaseModel is not None:
    class SandboxResult(BaseModel):
        """一次沙箱执行的 outcome（统一用 Pydantic 模型）。

        支持位置参数向后兼容（继承方显式实现 __init__）。
        """
        model_config = ConfigDict(arbitrary_types_allowed=True)

        success: bool
        output: str
        chart_path: str
        chart_filename: str
        parse_seconds: float = 0.0
        data_stats: dict | None = None

        def __init__(
            self,
            success: bool,
            output: str,
            chart_path: str,
            chart_filename: str,
            parse_seconds: float = 0.0,
            data_stats: dict | None = None,
        ) -> None:
            super().__init__(
                success=success,
                output=output,
                chart_path=chart_path,
                chart_filename=chart_filename,
                parse_seconds=parse_seconds,
                data_stats=data_stats,
            )
else:
    class SandboxResult:  # type: ignore[no-redef]
        """Pydantic 不可用时的回退实现（不推荐，结构不一致）。"""
        def __init__(
            self, success, output, chart_path, chart_filename,
            parse_seconds=0.0, data_stats=None,
        ):
            self.success = success
            self.output = output
            self.chart_path = chart_path
            self.chart_filename = chart_filename
            self.parse_seconds = parse_seconds
            self.data_stats = data_stats or {}


def _consume_stdout(stdout: str) -> tuple[str, dict | None]:
    """从沙箱 stdout 中剥离数据统计标记，返回可见输出和统计摘要。"""
    visible: list[str] = []
    stats: dict | None = None
    for line in str(stdout or "").splitlines():
        if line.startswith(STATS_PREFIX):
            try:
                parsed = json.loads(line[len(STATS_PREFIX):])
                if isinstance(parsed, dict):
                    stats = parsed
            except (TypeError, ValueError):
                visible.append(line)
            continue
        visible.append(line)
    return "\n".join(visible), stats


def execute_chart_code(
    code_body: str,
    *,
    charts_folder: Path,
    plan_id: str,
    timeout: int | None = None,
    template: str | dict | None = "business",
) -> SandboxResult:
    """沙箱执行图表代码并做产物校验/重命名兜底。

    Args:
        code_body: 已完成 series 注入的代码正文（不含 _RENDER_HEADER）
        charts_folder: HTML 输出目录
        plan_id: 计划ID（产物命名）
        timeout: 沙箱超时秒数；None 时读 ``SANDBOX_TIMEOUT``（默认 90）
        template: 视觉模板 business/editorial/vibrant/dark
            大数据聚合/渲染偶尔超过一分钟，固定 60 会把正常图判失败

    Returns:
        SandboxResult（success 含产物存在且非空校验）
    """
    if timeout is None:
        timeout = get_env_int("SANDBOX_TIMEOUT", 90)
    attempt_start_ts = time.time()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    chart_filename = f"chart_{plan_id}_{timestamp}.html"
    # 绝对路径，避免 subprocess cwd 与相对 CHART_OUTPUT_DIR 叠加导致嵌套目录
    charts_folder_abs = str(Path(charts_folder).resolve())

    modified_code = _RENDER_HEADER + code_body
    run_env = dict(os.environ)
    run_env["CHART_OUTPUT_DIR"] = charts_folder_abs
    run_env["CHART_OUTPUT_NAME"] = chart_filename
    if isinstance(template, (dict, list)):
        run_env["CHART_TEMPLATE"] = json.dumps(template, ensure_ascii=False)
    else:
        run_env["CHART_TEMPLATE"] = str(template or "business")

    try:
        proc = run_python_safely(
            modified_code,
            cwd=str(charts_folder),
            timeout=timeout,
            env=run_env,
            extra_pythonpath=str(PROJECT_ROOT),
        )
        if proc.success:
            output, data_stats = _consume_stdout(proc.stdout)
            logger.info("沙箱执行成功", output=output)
        else:
            output = f"Error: {proc.error}" if proc.error else f"Error:\nStderr: {proc.stderr}\nStdout: {proc.stdout}"
            logger.warning("沙箱执行失败", output=output)
            return SandboxResult(False, output, "", chart_filename)
    except Exception as e:
        import traceback
        output = f"Exception: {traceback.format_exc()}"
        logger.warning("沙箱执行异常", output=output)
        return SandboxResult(False, output, "", chart_filename)

    chart_path = str(charts_folder / chart_filename)
    if not Path(chart_path).exists():
        # 兜底：LLM 未走 patched render 时，取本轮新增的第一个 html 重命名
        new_files = [
            p for p in charts_folder.glob("*.html")
            if p.stat().st_mtime >= attempt_start_ts and p.name != chart_filename
        ]
        if new_files:
            fallback = sorted(new_files, key=lambda p: p.stat().st_mtime)[-1]
            try:
                fallback.rename(charts_folder / chart_filename)
                logger.info("兜底重命名", fallback=fallback.name, target=chart_filename)
            except OSError as move_err:
                chart_path = str(fallback)
                logger.warning("兜底重命名失败，使用原路径", chart_path=chart_path, error=str(move_err))

    # 最终校验：HTML 必须真实存在且非空
    if not Path(chart_path).exists() or Path(chart_path).stat().st_size == 0:
        return SandboxResult(
            False, f"{output}\nHTML 未生成或为空（{chart_path}，代码可能未调用 render）",
            chart_path, chart_filename, data_stats=data_stats,
        )
    return SandboxResult(
        True, output, chart_path, chart_filename, data_stats=data_stats
    )
