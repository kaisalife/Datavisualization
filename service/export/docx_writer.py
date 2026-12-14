"""最小 DOCX 生成器（OOXML，仅用标准库 zipfile）。

依赖里没有 python-docx；报告内容是“标题 + 段落 + 图片 + 简单表格”，
手写一份最小 OOXML 即可覆盖，避免为一个导出功能引入 lxml/pptx 全家桶。
生成的文件结构经 Word 兼容的最小部件集：Content_Types / rels /
styles / document，图片以 wp:inline 内联。

XML 与样式只覆盖本模块用到的元素，不追求通用性。
"""
from __future__ import annotations

import io
import struct
import zipfile
from pathlib import Path
from typing import Any

_NS_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NS_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_MAX_IMAGE_EMU_WIDTH = 5_486_400          # 6 英寸
_EMU_PER_PX = 9525                        # 96dpi


def _esc(text: Any) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def png_size(data: bytes) -> tuple[int, int]:
    """读取 PNG IHDR 宽高；非法文件返回 (900, 500)。"""
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        width, height = struct.unpack(">II", data[16:24])
        if 0 < width <= 20000 and 0 < height <= 20000:
            return int(width), int(height)
    return 900, 500


def _run(text: str, *, bold: bool = False, size: int | None = None,
         color: str | None = None) -> str:
    props = []
    if bold:
        props.append("<w:b/>")
    if size:
        props.append(f'<w:sz w:val="{size}"/>')
    if color:
        props.append(f'<w:color w:val="{color}"/>')
    rpr = f"<w:rPr><w:rFonts w:ascii=\"Calibri\" w:eastAsia=\"微软雅黑\" w:hAnsi=\"Calibri\"/>{''.join(props)}</w:rPr>"
    return f"<w:r>{rpr}<w:t xml:space=\"preserve\">{_esc(text)}</w:t></w:r>"


def _paragraph(text: str, *, style: str | None = None, bold: bool = False,
               size: int | None = None, color: str | None = None,
               spacing_after: int = 120) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/><w:spacing w:after="{spacing_after}"/></w:pPr>' if style else \
        f'<w:pPr><w:spacing w:after="{spacing_after}"/></w:pPr>'
    return f"<w:p>{ppr}{_run(text, bold=bold, size=size, color=color)}</w:p>"


def _image_par(rid: int, doc_pr_id: int, data: bytes) -> str:
    width, height = png_size(data)
    cx = min(_MAX_IMAGE_EMU_WIDTH, width * _EMU_PER_PX)
    cy = int(cx * height / max(1, width))
    return (
        "<w:p><w:pPr><w:jc w:val=\"center\"/></w:pPr><w:r><w:drawing>"
        "<wp:inline distT=\"0\" distB=\"0\" distL=\"0\" distR=\"0\" "
        "xmlns:wp=\"http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing\">"
        f"<wp:extent cx=\"{cx}\" cy=\"{cy}\"/>"
        f"<wp:docPr id=\"{doc_pr_id}\" name=\"Picture{doc_pr_id}\"/>"
        "<wp:cNvGraphicFramePr>"
        "<a:graphicFrameLocks xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\" noChangeAspect=\"1\"/>"
        "</wp:cNvGraphicFramePr>"
        "<a:graphic xmlns:a=\"http://schemas.openxmlformats.org/drawingml/2006/main\">"
        "<a:graphicData uri=\"http://schemas.openxmlformats.org/drawingml/2006/picture\">"
        "<pic:pic xmlns:pic=\"http://schemas.openxmlformats.org/drawingml/2006/picture\">"
        f"<pic:nvPicPr><pic:cNvPr id=\"{doc_pr_id}\" name=\"image{doc_pr_id}.png\"/><pic:cNvPicPr/></pic:nvPicPr>"
        f"<pic:blipFill><a:blip r:embed=\"rImg{rid}\"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>"
        "<pic:spPr><a:xfrm><a:off x=\"0\" y=\"0\"/>"
        f"<a:ext cx=\"{cx}\" cy=\"{cy}\"/></a:xfrm>"
        "<a:prstGeom prst=\"rect\"><a:avLst/></a:prstGeom></pic:spPr>"
        "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>"
    )


def _table(headers: list[str], rows: list[list[Any]]) -> str:
    def _cell(text: Any, bold: bool = False) -> str:
        return (
            "<w:tc><w:tcPr><w:tcW w:w=\"0\" w:type=\"auto\"/>"
            "<w:tcBorders>"
            "<w:top w:val=\"single\" w:sz=\"4\" w:color=\"BFBFBF\"/>"
            "<w:left w:val=\"single\" w:sz=\"4\" w:color=\"BFBFBF\"/>"
            "<w:bottom w:val=\"single\" w:sz=\"4\" w:color=\"BFBFBF\"/>"
            "<w:right w:val=\"single\" w:sz=\"4\" w:color=\"BFBFBF\"/>"
            "</w:tcBorders></w:tcPr>"
            f"<w:p>{_run(str(text), bold=bold)}</w:p></w:tc>"
        )

    head = "<w:tr>" + "".join(_cell(h, bold=True) for h in headers) + "</w:tr>"
    body = "".join("<w:tr>" + "".join(_cell(c) for c in row) + "</w:tr>" for row in rows)
    return (
        "<w:tbl><w:tblPr><w:tblW w:w=\"0\" w:type=\"auto\"/>"
        "<w:tblBorders>"
        "<w:top w:val=\"single\" w:sz=\"4\" w:color=\"BFBFBF\"/>"
        "<w:left w:val=\"single\" w:sz=\"4\" w:color=\"BFBFBF\"/>"
        "<w:bottom w:val=\"single\" w:sz=\"4\" w:color=\"BFBFBF\"/>"
        "<w:right w:val=\"single\" w:sz=\"4\" w:color=\"BFBFBF\"/>"
        "<w:insideH w:val=\"single\" w:sz=\"4\" w:color=\"BFBFBF\"/>"
        "<w:insideV w:val=\"single\" w:sz=\"4\" w:color=\"BFBFBF\"/>"
        "</w:tblBorders></w:tblPr>"
        + head + body + "</w:tbl>"
    )


_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:docDefaults><w:rPrDefault><w:rPr>
<w:rFonts w:ascii="Calibri" w:eastAsia="微软雅黑" w:hAnsi="Calibri"/>
<w:sz w:val="21"/></w:rPr></w:rPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal">
<w:name w:val="Normal"/><w:qFormat/></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/>
<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:outlineLvl w:val="0"/><w:spacing w:before="240" w:after="120"/></w:pPr>
<w:rPr><w:b/><w:sz w:val="36"/><w:color w:val="1F3864"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>
<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:outlineLvl w:val="1"/><w:spacing w:before="200" w:after="100"/></w:pPr>
<w:rPr><w:b/><w:sz w:val="28"/><w:color w:val="2E5AA8"/></w:rPr></w:style>
</w:styles>"""


def build_docx(
    sections: list[dict[str, Any]],
    *,
    images: list[bytes] | None = None,
) -> bytes:
    """把区块列表组装成 DOCX 字节流。

    Args:
        sections: 区块列表，支持类型——
            ``heading``（text, level: 1|2）、``paragraph``（text）、
            ``image``（index: images 下标）、``caption``（text）、
            ``table``（headers, rows）
        images: 与 ``image`` 区块配套的 PNG 字节列表

    Returns:
        DOCX 文件字节（ZIP 容器）。
    """
    images = images or []
    body_parts: list[str] = []
    image_rids: list[int] = []
    doc_pr = 1
    for section in sections:
        kind = str(section.get("type") or "")
        if kind == "heading":
            level = 2 if int(section.get("level") or 1) >= 2 else 1
            body_parts.append(_paragraph(
                str(section.get("text") or ""), style=f"Heading{level}", bold=True,
            ))
        elif kind == "paragraph":
            body_parts.append(_paragraph(str(section.get("text") or "")))
        elif kind == "caption":
            body_parts.append(_paragraph(
                str(section.get("text") or ""), size=18, color="595959", spacing_after=160,
            ))
        elif kind == "image":
            index = int(section.get("index") or 0)
            if 0 <= index < len(images):
                rid = len(image_rids) + 1
                image_rids.append(rid)
                body_parts.append(_image_par(rid, doc_pr, images[index]))
                doc_pr += 1
        elif kind == "table":
            headers = [str(h) for h in (section.get("headers") or [])]
            rows = [[c for c in row] for row in (section.get("rows") or [])]
            if headers and rows:
                body_parts.append(_table(headers, rows))

    rels = [
        '<Relationship Id="rStyle" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    ]
    rels.extend(
        f'<Relationship Id="rImg{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
        f'Target="media/image{rid}.png"/>'
        for rid in image_rids
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_NS_W}" xmlns:r="{_NS_R}">'
        "<w:body>" + "".join(body_parts) +
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134"/></w:sectPr>'
        "</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rels) + "</Relationships>"
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/document.xml", document)
        zf.writestr("word/styles.xml", _STYLES)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        for rid, data in enumerate(image_rids, start=1):
            zf.writestr(f"word/media/image{rid}.png", images[rid - 1])
    return buffer.getvalue()
