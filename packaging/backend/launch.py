"""Portable backend entry point for the packaged Windows app.

The installer copies a standalone Python runtime, the local site-packages and
the project source into `backend/`.  This file wires those three pieces together
before running the regular Flask entry point, so the target machine does not
need Python installed.
"""

from __future__ import annotations

import os
import runpy
import shutil
import sys
from pathlib import Path


BASE = Path(__file__).resolve().parent
APP_DIR = BASE / "app"
SITE_DIR = BASE / "site-packages"

if not APP_DIR.is_dir():
    raise SystemExit(f"backend/app not found: {APP_DIR}")
if not SITE_DIR.is_dir():
    raise SystemExit(f"backend/site-packages not found: {SITE_DIR}")


def _configure_data_root() -> Path:
    """把上传、图表、缓存、会话库统一放到安装时选择的数据目录。

    环境变量优先（launch.ps1 会注入），其次读取安装目录下的 data-root.txt；
    两者都没有时使用 backend/data，方便便携目录直接运行。
    """
    raw = os.environ.get("DATAVISUAL_DATA_ROOT", "").strip()
    if not raw:
        root_file = BASE.parent / "data-root.txt"
        if root_file.is_file():
            try:
                raw = root_file.read_text(encoding="utf-8-sig").strip()
            except (OSError, UnicodeError):
                try:
                    raw = root_file.read_text(encoding="mbcs").strip()
                except (OSError, UnicodeError):
                    raw = ""
    if not raw:
        raw = str(BASE / "data")

    data_root = Path(raw).expanduser()
    if not data_root.is_absolute():
        data_root = (BASE / data_root).resolve()
    data_root.mkdir(parents=True, exist_ok=True)
    os.environ["DATAVISUAL_DATA_ROOT"] = str(data_root)
    # 桌面版只服务本机，绑定 loopback 可避免 Windows 防火墙首次启动弹窗。
    os.environ.setdefault("FLASK_HOST", "127.0.0.1")

    # 预置 echarts 资产，避免用户第一次出图还依赖 CDN。
    asset_src = APP_DIR / "runtime" / "assets" / "echarts"
    asset_dst = data_root / "assets" / "echarts"
    if asset_src.is_dir() and not asset_dst.exists():
        try:
            shutil.copytree(asset_src, asset_dst)
        except OSError:
            pass

    paths = {
        "TEMP_UPLOAD_DIR": data_root / "uploads",
        "TEMP_DATASETS_DIR": data_root / "datasets",
        "TEMP_TRACES_DIR": data_root / "traces",
        "CHARTS_DIR": data_root / "charts",
        "VISION_CACHE_DIR": data_root / "cache" / "vision",
        "LLM_TEXT_CACHE_DIR": data_root / "cache" / "llm_text",
        "CHART_ASSETS_DIR": data_root / "assets" / "echarts",
        "CHROMA_DB_PATH": data_root / "chroma",
        "CONVERSATION_DB_PATH": data_root / "logs" / "conversations.db",
        "TASK_METRICS_PATH": data_root / "logs" / "task_metrics.jsonl",
        "LOG_PATH": data_root / "logs" / "datavisual.jsonl",
    }
    for key, value in paths.items():
        value.parent.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault(key, str(value))
    return data_root


# Subprocesses (sandbox / MCP) inherit this, so they use the same packages.
python_path = [str(APP_DIR), str(SITE_DIR)]
if os.environ.get("PYTHONPATH"):
    python_path.append(os.environ["PYTHONPATH"])
os.environ["PYTHONPATH"] = os.pathsep.join(python_path)
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
_configure_data_root()

sys.path.insert(0, str(SITE_DIR))
sys.path.insert(0, str(APP_DIR))
os.chdir(APP_DIR)

runpy.run_path(str(APP_DIR / "app.py"), run_name="__main__")
