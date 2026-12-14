"""
Flask 应用入口

所有接口路由按模块拆分到 `api/` 目录（蓝图注册见下方），
常用端点：
- POST /api/generate-chart-with-prompt   提交图表任务
- GET  /api/task/<task_id>               查询任务状态（POST .../cancel 取消）
- GET  /api/conversations                历史对话
- POST /api/data-profile                 数据预览 / 多模态抽表
- GET  /api/health  ·  GET /api/ready    部署探针（不鉴权）
- api/common.py                          共享依赖注入（executor/tasks/dirs）与 API Key 校验
"""
import atexit
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify
from flask_cors import CORS
from flask_sock import Sock
from werkzeug.exceptions import HTTPException

from Entity import ErrorResponse
from service.runtime.exceptions import ConfigError, ServiceError
from service.observability.logger import configure_logging, get_logger
from service.runtime.conversation_store import init_db
from service.runtime.constants import get_charts_dir
from api.common import monitor_response


def _force_utf8_stdio() -> None:
    """把 stdout/stderr 切到 UTF-8。

    Windows 下把服务输出重定向到文件/管道时，Python 默认按 GBK 编码；日志或
    异常信息里一旦出现 emoji、生僻字就抛 UnicodeEncodeError，会把任务带崩
    （例如 BaseAgent 里的 print("🚀 ...")）。必须在 configure_logging 之前调用。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_force_utf8_stdio()
# 启动墙钟：从模块体执行开始计时，app.run 前记 startup_listening（持续监控启动回归）
_T0 = time.perf_counter()
load_dotenv()

_PROJECT_ROOT = Path(__file__).resolve().parent
_RUNTIME_DIR = _PROJECT_ROOT / "runtime"
_LOG_PATH = os.getenv("LOG_PATH", str(_RUNTIME_DIR / "logs" / "datavisual.jsonl"))
configure_logging(log_path=_LOG_PATH, level=os.getenv("LOG_LEVEL", "INFO"))
_logger = get_logger("app")

app = Flask(__name__)
CORS(app)
sock = Sock(app)

_DEFAULT_UPLOAD_DIR = _RUNTIME_DIR / "uploads"
app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_CONTENT_LENGTH", str(50 * 1024 * 1024)))

_UPLOAD_DIR = Path(os.getenv("TEMP_UPLOAD_DIR", "")) if os.getenv("TEMP_UPLOAD_DIR", "") else _DEFAULT_UPLOAD_DIR
_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

_CHARTS_DIR = get_charts_dir()
_CHARTS_DIR.mkdir(parents=True, exist_ok=True)

_SERVICE_API_KEY = os.getenv("SERVICE_API_KEY", "")

_executor = ThreadPoolExecutor(max_workers=int(os.getenv("TASK_MAX_WORKERS", "2")))
_tasks = {}
_tasks_lock = threading.Lock()

# 进程退出时不再等待排队任务，避免服务停止被长任务拖住
atexit.register(lambda: _executor.shutdown(wait=False, cancel_futures=True))


# ========== 全局错误处理器 ==========
@app.errorhandler(ConfigError)
@monitor_response("error_handler:ConfigError")
def handle_config_error(e):
    return jsonify(ErrorResponse(detail=str(e)).model_dump()), 500


@app.errorhandler(ServiceError)
@monitor_response("error_handler:ServiceError")
def handle_service_error(e):
    _logger.error("service_error", error=str(e), error_type=type(e).__name__)
    return jsonify(ErrorResponse(detail=str(e)).model_dump()), 500


@app.errorhandler(HTTPException)
@monitor_response("error_handler:HTTPException")
def handle_http_exception(e):
    """404/405 等 HTTP 错误保持原状态码，不要被兜底 500 吞掉。"""
    return jsonify(ErrorResponse(detail=e.description or e.name).model_dump()), e.code


@app.errorhandler(Exception)
@monitor_response("error_handler:Exception")
def handle_unexpected_error(e):
    _logger.error("unexpected_error", error=str(e), error_type=type(e).__name__)
    return jsonify(ErrorResponse(detail=f"内部错误: {type(e).__name__}: {e}").model_dump()), 500


# ========== 注入共享依赖到蓝图 ==========
from api.common import init_app as init_api_deps
init_api_deps(
    app=app,
    executor=_executor,
    tasks=_tasks,
    tasks_lock=_tasks_lock,
    upload_dir=_UPLOAD_DIR,
    charts_dir=_CHARTS_DIR,
    service_api_key=_SERVICE_API_KEY,
    logger=_logger,
)

# ========== 初始化对话日志数据库 ==========
init_db()

# ========== 注册蓝图 ==========
from api import chart_bp, task_bp, code_bp, data_bp, health_bp, skills_bp, metrics_bp, export_bp
from api.conversation_api import bp as conversation_bp
from api.cleanup_api import bp as cleanup_bp
app.register_blueprint(chart_bp)
app.register_blueprint(task_bp)
app.register_blueprint(code_bp)
app.register_blueprint(data_bp)
app.register_blueprint(conversation_bp)
app.register_blueprint(cleanup_bp)
app.register_blueprint(health_bp)
app.register_blueprint(skills_bp)
app.register_blueprint(metrics_bp)
app.register_blueprint(export_bp)

# ========== WebSocket 端点 ==========
from api.common import register_ws_connection, unregister_ws_connection
from service.monitoring.ws_streamer import ws_streamer


@sock.route("/ws/task/<task_id>")
def ws_task(ws, task_id: str):
    """WebSocket 端点：前端连接后等待任务完成通知"""
    register_ws_connection(task_id, ws)
    try:
        while ws.connected:
            time.sleep(0.5)
    finally:
        unregister_ws_connection(task_id, ws)


@sock.route("/ws/trace/<task_id>")
def ws_trace(ws, task_id: str):
    """WebSocket 端点：实时推送 trace / error / token 事件"""
    ws_streamer.register(task_id, ws)
    try:
        while ws.connected:
            time.sleep(0.5)
    finally:
        ws_streamer.unregister(task_id, ws)


if __name__ == "__main__":
    host = os.getenv("FLASK_HOST", "0.0.0.0")
    port = int(os.getenv("FLASK_PORT", "5000"))
    debug = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    # 启动时清理过期上传副本（只删 runtime/uploads 下超过保留期的文件）
    if os.getenv("UPLOAD_CLEANUP_ON_START", "1").strip().lower() not in {"0", "false", "no", "off"}:
        try:
            from service.runtime.runtime_cleanup import prune_uploads

            prune_uploads()
        except Exception:
            pass
    # 后台预热 pipeline/agent 重模块（不阻塞启动）；SERVICE_WARMUP=0 可关闭
    if os.getenv("SERVICE_WARMUP", "1").strip().lower() not in {"0", "false", "no", "off"}:
        from service.runtime.warmup import start_warmup

        start_warmup()
    _logger.info(
        "startup_listening",
        elapsed_s=round(time.perf_counter() - _T0, 2),
        host=host,
        port=port,
    )
    app.run(host=host, port=port, debug=debug)
