"""导出接口（批次 3）：图表报告 DOCX。

前端把图表截图（ECharts getDataURL 的 PNG dataURL）与元数据发到本接口，
后端组装成一份可直接进入论文/汇报的报告 DOCX（标题、需求、每张图的
图片 + 口径 + 解读要点）。图片由前端生成，后端不引入无头浏览器。
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, jsonify, request

try:
    from api.common import check_api_key
    from Entity.ApiModels import ErrorResponse
except ImportError:  # pragma: no cover - 包内相对导入
    from .common import check_api_key
    from ..Entity.ApiModels import ErrorResponse

export_bp = Blueprint("export", __name__, url_prefix="/api")

# 取图结果中转（token -> (时间, payload)）；token 即凭证，TTL 内一次性取走
_COLLECTED: dict = {}
_COLLECT_TTL = 120.0

_MAX_CHARTS = 20
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_PREFIX = "data:image/png;base64,"


def _decode_png(data_url: str) -> bytes:
    """校验并解码前端传来的 PNG dataURL。"""
    value = str(data_url or "").strip()
    if not value.startswith(_PNG_PREFIX):
        raise ValueError("data_url 必须是 data:image/png;base64, 前缀的 PNG")
    try:
        raw = base64.b64decode(value[len(_PNG_PREFIX):], validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError(f"data_url base64 解码失败：{e}") from e
    if not raw.startswith(_PNG_MAGIC):
        raise ValueError("data_url 内容不是 PNG 图片")
    return raw


@export_bp.route("/export/collect", methods=["POST", "GET"])
def export_collect():
    """取图结果中转（批次 3）。

    POST：图表页钩子（同源 fetch）回传 {token, payload:{images|error}}；
    GET：前端按 token 轮询取回，**读后即删**。token 是 64 位随机串即凭证，
    内存缓存 TTL 2 分钟、上限 20 条，因此本端点不挂 API 鉴权
    （SERVICE_API_KEY 开启时前端轮询也无法携带图表页不可知的 key）。
    """
    import re
    import time as _time

    if request.method == "POST":
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(ErrorResponse(detail="请求体必须是 JSON 对象").model_dump()), 400
        token = str(body.get("token") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", token):
            return jsonify(ErrorResponse(detail="token 非法").model_dump()), 400
        payload = body.get("payload")
        if not isinstance(payload, dict):
            return jsonify(ErrorResponse(detail="payload 必须是对象").model_dump()), 400
        payload_size = len(str(payload.get("images") or ""))
        if payload_size > 40_000_000:  # 与 50MB body 上限拉开余量
            return jsonify(ErrorResponse(detail="图片数据过大").model_dump()), 400
        now = _time.time()
        stale = [k for k, (ts, _p) in _COLLECTED.items() if now - ts > _COLLECT_TTL]
        for k in stale:
            _COLLECTED.pop(k, None)
        while len(_COLLECTED) >= 20:
            oldest = min(_COLLECTED.items(), key=lambda kv: kv[1][0])[0]
            _COLLECTED.pop(oldest, None)
        _COLLECTED[token] = (now, payload)
        from service.observability import get_logger as _get_logger

        _get_logger(__name__).info(
            "export_collect_post", token=token[:8], images=len(payload.get("images") or []),
            error=bool(payload.get("error")), bytes=payload_size,
        )
        return jsonify({"ok": True})

    token = str(request.args.get("token") or "")
    entry = _COLLECTED.pop(token, None)
    if entry is None:
        return jsonify(ErrorResponse(detail="尚未收到取图结果（token 已过期或不存在）").model_dump()), 404
    return jsonify(entry[1]), 200
@export_bp.route("/export/docx", methods=["POST"])
def export_docx():
    """把前端收集的图表图片组装成 DOCX 报告并返回文件流。"""
    auth_error = check_api_key()
    if auth_error:
        return auth_error

    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(ErrorResponse(detail="请求体必须是 JSON 对象").model_dump()), 400

    title = str(body.get("title") or "数据图表报告").strip()[:80] or "数据图表报告"
    prompt = str(body.get("prompt") or "").strip()[:500]
    raw_charts = body.get("charts")
    if not isinstance(raw_charts, list) or not raw_charts:
        return jsonify(ErrorResponse(detail="charts 不能为空").model_dump()), 400
    if len(raw_charts) > _MAX_CHARTS:
        return jsonify(ErrorResponse(
            detail=f"一次最多导出 {_MAX_CHARTS} 张图表"
        ).model_dump()), 400

    from service.export.docx_writer import build_docx

    sections: list[dict] = [
        {"type": "heading", "text": title, "level": 1},
    ]
    meta_bits = [f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"]
    if prompt:
        meta_bits.append(f"分析需求：{prompt}")
    sections.append({"type": "paragraph", "text": "  |  ".join(meta_bits)})

    images: list[bytes] = []
    for i, chart in enumerate(raw_charts):
        if not isinstance(chart, dict):
            return jsonify(ErrorResponse(detail=f"charts[{i}] 必须是对象").model_dump()), 400
        try:
            png = _decode_png(chart.get("data_url"))
        except ValueError as e:
            return jsonify(ErrorResponse(detail=f"charts[{i}]: {e}").model_dump()), 400
        chart_title = str(chart.get("title") or f"图表 {i + 1}").strip()[:120]
        chart_type = str(chart.get("chart_type") or "").strip()
        ctext = str(chart.get("contract_text") or "").strip()
        facts = [str(f) for f in (chart.get("facts") or []) if str(f).strip()][:5]

        heading = chart_title if not chart_type else f"{chart_title}（{chart_type}）"
        sections.append({"type": "heading", "text": heading, "level": 2})
        images.append(png)
        sections.append({"type": "image", "index": len(images) - 1})
        caption_bits = []
        if ctext:
            caption_bits.append(f"口径：{ctext}")
        if facts:
            caption_bits.append("要点：" + "；".join(facts))
        caption_bits.append("数值经过口径核对" if chart.get("verified") else "口径仅供参考")
        sections.append({"type": "caption", "text": "  ·  ".join(caption_bits)})

    filename = "".join(
        c for c in title if c.isalnum() or c in "（）()·-_" 
    ).strip() or "DataVisual报告"
    docx = build_docx(sections, images=images)
    return Response(
        docx,
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": (
                "attachment; filename=\"report.docx\"; "
                f"filename*=UTF-8''{Path(filename + '.docx').name.replace(' ', '%20')}"
            )
        },
    )
