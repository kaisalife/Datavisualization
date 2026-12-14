"""导出能力测试（批次 3）。

覆盖：取图钩子注入（幂等/位置）、DOCX 生成器（结构/媒体/样式）、
POST /api/export/docx（合法/非法 dataURL/空 charts/超量）。
"""
from __future__ import annotations

import base64
import json
import zipfile
from io import BytesIO
from xml.dom import minidom

import pytest

from service.pipeline.chart_asset_inliner import (
    ensure_body_margin,
    ensure_export_hook,
)
from service.export.docx_writer import build_docx, png_size

_PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def _png_bytes(width=1800, height=1000):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 取图钩子
# ---------------------------------------------------------------------------

def test_export_hook_injected_once():
    html = "<html><head><title>x</title></head><body><div id=\"c\"></div></body></html>"
    out = ensure_export_hook(ensure_body_margin(html))
    assert out.count("dvs-export-hook") == 1
    assert "addEventListener('message'" in out
    assert out.index("dvs-body-margin") < out.index("dvs-export-hook")
    # 幂等
    assert ensure_export_hook(out) == out


def test_export_hook_without_body():
    html = "<html><head></head></html>"
    out = ensure_export_hook(html)
    assert out.count("dvs.export") >= 2   # 请求与响应类型都出现在脚本里


# ---------------------------------------------------------------------------
# docx writer
# ---------------------------------------------------------------------------

def test_png_size_reader():
    assert png_size(_PNG_1PX) == (1, 1)
    assert png_size(_png_bytes(1800, 1000)) == (1800, 1000)
    assert png_size(b"not a png") == (900, 500)


def test_build_docx_structure():
    png = _png_bytes(900, 500)
    sections = [
        {"type": "heading", "text": "销售分析报告", "level": 1},
        {"type": "paragraph", "text": "分析需求：按月份展示销售额趋势"},
        {"type": "heading", "text": "月度趋势（Line）", "level": 2},
        {"type": "image", "index": 0},
        {"type": "caption", "text": "口径：按 月份 对 销售额 求和 · 已核对"},
        {"type": "table", "headers": ["月份", "销售额"], "rows": [["1月", "1000"]]},
    ]
    data = build_docx(sections, images=[png])
    assert data[:2] == b"PK"
    zf = zipfile.ZipFile(BytesIO(data))
    names = zf.namelist()
    assert "[Content_Types].xml" in names
    assert "word/document.xml" in names
    assert "word/styles.xml" in names
    assert "word/media/image1.png" in names
    assert zf.read("word/media/image1.png") == png
    # 每个 XML 都可解析
    for name in names:
        if name.endswith(".xml") or name.endswith(".rels"):
            minidom.parseString(zf.read(name))
    doc = zf.read("word/document.xml").decode("utf-8")
    assert "销售分析报告" in doc
    assert "月度趋势" in doc
    assert "按 月份 对 销售额 求和" in doc
    assert 'r:embed="rImg1"' in doc
    # 图片尺寸按纵横比缩到 6 英寸宽
    assert 'cx="5486400"' in doc
    rels = zf.read("word/_rels/document.xml.rels").decode("utf-8")
    assert 'Id="rImg1"' in rels and "media/image1.png" in rels
    # 样式含中文字体
    styles = zf.read("word/styles.xml").decode("utf-8")
    assert "微软雅黑" in styles


def test_build_docx_empty_and_bad_image_index():
    data = build_docx([{"type": "paragraph", "text": "只有文字"}], images=[])
    zf = zipfile.ZipFile(BytesIO(data))
    assert "word/media/image1.png" not in zf.namelist()
    # 越界 image 区块被忽略
    data2 = build_docx([{"type": "image", "index": 5}], images=[_PNG_1PX])
    assert b"rImg1" not in data2


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def _png_data_url():
    return "data:image/png;base64," + base64.b64encode(_png_bytes(600, 400)).decode()


def test_export_docx_endpoint(client):
    resp = client.post(
        "/api/export/docx",
        json={
            "title": "十二月销售分析",
            "prompt": "按月份画销售额趋势",
            "charts": [
                {
                    "title": "月度趋势",
                    "chart_type": "Line",
                    "contract_text": "按月份 对 销售额 求和",
                    "facts": ["整体从 100 升至 1200（+1100.0%）"],
                    "verified": True,
                    "data_url": _png_data_url(),
                },
                {"title": "城市对比", "chart_type": "Bar", "data_url": _png_data_url()},
            ],
        },
    )
    assert resp.status_code == 200, resp.get_json()
    data = resp.data
    assert data[:2] == b"PK"
    zf = zipfile.ZipFile(BytesIO(data))
    doc = zf.read("word/document.xml").decode("utf-8")
    assert "十二月销售分析" in doc
    assert "按月份 对 销售额 求和" in doc
    assert "整体从 100 升至 1200" in doc
    assert zf.namelist().count("word/styles.xml") == 1
    media = [n for n in zf.namelist() if n.startswith("word/media/")]
    assert len(media) == 2
    # Content-Disposition 带 UTF-8 文件名
    assert resp.headers["Content-Disposition"].startswith("attachment")


def test_export_docx_rejects_bad_payload(client):
    # 非 PNG 前缀
    resp = client.post("/api/export/docx", json={"charts": [{"data_url": "data:image/jpeg;base64,xx"}]})
    assert resp.status_code == 400
    # 空 charts
    resp = client.post("/api/export/docx", json={"charts": []})
    assert resp.status_code == 400
    # 超量
    resp = client.post(
        "/api/export/docx",
        json={"charts": [{"data_url": _png_data_url()} for _ in range(21)]},
    )
    assert resp.status_code == 400
    assert "20" in resp.get_json()["detail"]
    # 非 JSON 请求体
    resp = client.post("/api/export/docx", data="not json", content_type="text/plain")
    assert resp.status_code == 400


def test_export_docx_tolerates_corrupt_base64(client):
    resp = client.post(
        "/api/export/docx",
        json={"charts": [{"title": "坏图", "data_url": "data:image/png;base64,!!!!"}]},
    )
    assert resp.status_code == 400
    assert "base64" in resp.get_json()["detail"]
