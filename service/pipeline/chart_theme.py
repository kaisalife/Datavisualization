"""DVS 视觉主题常量层（chart_polish 的单一来源）。

主题不是"选项类"，而是 options 的一个受控子集：调色板、字体、文字色阶。
把这些常量独立成模块的原因：

- chart_polish 只定"要不要改"，这里定"改成什么"；换品牌配色/字体只动本文件；
- 明暗两套 token 显式成对（标题/副标题/图例/轴标签/轴名/数据标签/tooltip 文字），
  深色模式不再东一处西一处散落十六进制串；
- 常量可单独断言（长度/唯一性/键齐全），主题回归不依赖渲染。

约定：调色板用 Tableau 10（明暗底上都可读）；dark token 只在 polish 显示
"深色需要反转"的场景使用，浅色 token 同理，双方都缺省的字段交给 ECharts 默认。
"""
from __future__ import annotations

import copy
import json
from contextvars import ContextVar
from dataclasses import dataclass, field

# Tableau 10：色相区分度高，浅色/深色背景都能保持可读性
DVS_PALETTE: tuple[str, ...] = (
    "#4E79A7",
    "#F28E2B",
    "#E15759",
    "#76B7B2",
    "#59A14F",
    "#EDC948",
    "#B07AA1",
    "#FF9DA7",
    "#9C755F",
    "#BAB0AC",
)

# 中文无衬线字体栈（Windows/macOS/Linux 依次回退）
DVS_FONT_FAMILY = "Microsoft YaHei, PingFang SC, Hiragino Sans GB, Noto Sans CJK SC, sans-serif"

# 明暗文字色 token（dark 键按 polish_options(dark=True) 使用）
def _tone(
    *,
    title: str,
    subtitle: str,
    legend_text: str,
    axis_label: str,
    axis_name: str,
    data_label: str,
    tooltip_text: str,
    treemap_label: str,
    treemap_label_border: str,
    treemap_label_border_alt: str,
) -> dict[str, str]:
    """构造一套文字颜色 token（字段带默认语义，避免方括号取值写错）。"""
    return {
        "title": title,
        "subtitle": subtitle,
        "legend_text": legend_text,
        "axis_label": axis_label,
        "axis_name": axis_name,
        "data_label": data_label,
        "tooltip_text": tooltip_text,
        "treemap_label": treemap_label,
        # 矩形树图默认深色文字 + 浅色描边（黄/粉/浅蓝块上更清楚）
        "treemap_label_border": treemap_label_border,
        # 用户显式白字时的深色描边
        "treemap_label_border_alt": treemap_label_border_alt,
    }


TONE_LIGHT = _tone(
    title="#1f2937",
    subtitle="#6b7280",
    legend_text="#4b5563",
    axis_label="#4b5563",
    axis_name="#374151",
    data_label="#334155",
    # tooltip 文字色：浅色模式不设置（ECharts 默认深字 + 浅底弹框），
    # 该 token 仅在 polish 的 dark 分支使用，与 TONE_DARK.tooltip_text 相同
    tooltip_text="#f1f5f9",
    treemap_label="#1f2937",
    treemap_label_border="rgba(255, 255, 255, 0.9)",
    treemap_label_border_alt="rgba(15, 23, 42, 0.55)",
)

TONE_DARK = _tone(
    title="#f8fafc",
    subtitle="#cbd5e1",
    legend_text="#cbd5e1",
    axis_label="#cbd5e1",
    axis_name="#e2e8f0",
    data_label="#e2e8f0",
    tooltip_text="#f1f5f9",
    treemap_label="#1f2937",
    treemap_label_border="rgba(255, 255, 255, 0.9)",
    treemap_label_border_alt="rgba(15, 23, 42, 0.55)",
)


@dataclass(frozen=True)
class ChartTemplate:
    """可装配的图表视觉模板。

    palette/background 是通用层；typography/axis/tooltip 是组件层；
    type_options 是图表类型层。preset 只是这些组件的一份预置组合。
    """

    key: str
    label: str
    palette: tuple[str, ...]
    background: str
    light_tones: dict[str, str]
    dark_tones: dict[str, str]
    grid_line: str
    axis_line: str
    tooltip_bg: str
    tooltip_border: str
    title_left: bool = False
    dark: bool = False
    sequential: tuple[str, ...] = ()
    font_family: str = DVS_FONT_FAMILY
    type_options: dict[str, dict] = field(default_factory=dict)


BASE_TYPE_OPTIONS: dict[str, dict] = {
    "radar": {"line_width": 2.0, "area_opacity": 0.12, "shape": "polygon", "split_number": 4},
    "gauge": {
        "progress_width": 10,
        "progress_round_cap": True,
        "pointer_width": 5,
        "pointer_length": "62%",
        "detail_size": 26,
    },
    "funnel": {"gap": 2, "min_size": "12%", "max_size": "92%", "label_position": "inside"},
    "sankey": {"node_width": 16, "node_gap": 12, "link_opacity": 0.28},
    "graph": {"line_width": 1.2, "link_opacity": 0.35, "curveness": 0.12},
    "parallel": {"line_width": 1.5, "link_opacity": 0.4},
    "pie": {"border_width": 2, "border_radius": 4, "label_line_length": 12, "label_line_length2": 10},
    "heatmap": {"border_width": 2, "border_radius": 4},
    "sunburst": {"border_width": 2, "border_radius": 4, "label_size": 11},
    "wordcloud": {"shadow_blur": 8},
    "map": {"border_width": 0.8},
    "themeriver": {"item_opacity": 0.75},
}


def _type_options(overrides: dict[str, dict] | None = None) -> dict[str, dict]:
    """复制基础类型参数并合并模板级覆盖，避免模板之间共享 dict。"""
    merged = copy.deepcopy(BASE_TYPE_OPTIONS)
    for key, values in (overrides or {}).items():
        if isinstance(values, dict):
            merged.setdefault(str(key), {}).update(values)
    return merged


EDITORIAL_TONES = _tone(
    title="#1B2A32",
    subtitle="#6B6258",
    legend_text="#5A554E",
    axis_label="#6B6258",
    axis_name="#3F4A4F",
    data_label="#2F3A3F",
    tooltip_text="#1F2937",
    treemap_label="#1F2937",
    treemap_label_border="rgba(255, 255, 255, 0.92)",
    treemap_label_border_alt="rgba(15, 23, 42, 0.55)",
)

VIBRANT_TONES = _tone(
    title="#0F172A",
    subtitle="#64748B",
    legend_text="#475569",
    axis_label="#475569",
    axis_name="#334155",
    data_label="#0F172A",
    tooltip_text="#0F172A",
    treemap_label="#0F172A",
    treemap_label_border="rgba(255, 255, 255, 0.92)",
    treemap_label_border_alt="rgba(15, 23, 42, 0.55)",
)

CONSULTING_TONES = _tone(
    title="#172A46",
    subtitle="#5F6F82",
    legend_text="#42526A",
    axis_label="#5F6F82",
    axis_name="#33445C",
    data_label="#172A46",
    tooltip_text="#172A46",
    treemap_label="#172A46",
    treemap_label_border="rgba(255, 255, 255, 0.92)",
    treemap_label_border_alt="rgba(15, 23, 42, 0.55)",
)

OCEAN_TONES = _tone(
    title="#083B5C",
    subtitle="#4C7A8A",
    legend_text="#356478",
    axis_label="#4C7A8A",
    axis_name="#235066",
    data_label="#083B5C",
    tooltip_text="#083B5C",
    treemap_label="#083B5C",
    treemap_label_border="rgba(255, 255, 255, 0.92)",
    treemap_label_border_alt="rgba(8, 59, 92, 0.55)",
)

FOREST_TONES = _tone(
    title="#2F4A3A",
    subtitle="#6B7A62",
    legend_text="#52634F",
    axis_label="#6B7A62",
    axis_name="#44553F",
    data_label="#2F4A3A",
    tooltip_text="#2F4A3A",
    treemap_label="#2F4A3A",
    treemap_label_border="rgba(255, 255, 255, 0.92)",
    treemap_label_border_alt="rgba(47, 74, 58, 0.55)",
)

CHART_TEMPLATES: dict[str, ChartTemplate] = {
    "business": ChartTemplate(
        key="business",
        label="商务蓝",
        palette=DVS_PALETTE,
        background="#FFFFFF",
        light_tones=TONE_LIGHT,
        dark_tones=TONE_DARK,
        grid_line="#EEF2F7",
        axis_line="#CBD5E1",
        tooltip_bg="#FFFFFF",
        tooltip_border="#E2E8F0",
        sequential=("#EFF6FF", "#BFDBFE", "#60A5FA", "#2563EB", "#1E3A8A"),
        type_options=_type_options(),
    ),
    "editorial": ChartTemplate(
        key="editorial",
        label="雅致报告",
        palette=(
            "#1F4E5F",
            "#C26D4B",
            "#7A9A7E",
            "#C9A227",
            "#546A7B",
            "#B58B8B",
            "#8A9A5B",
            "#C8B6A6",
            "#3B3B3B",
            "#9A8C7A",
        ),
        background="#FAF8F4",
        light_tones=EDITORIAL_TONES,
        dark_tones=TONE_DARK,
        grid_line="#E8E1D7",
        axis_line="#B8AFA2",
        tooltip_bg="#FFFFFF",
        tooltip_border="#E5E0D8",
        title_left=True,
        sequential=("#F7F1E3", "#E8D5B7", "#C9A227", "#B86B3D", "#5A2D2D"),
        type_options=_type_options({
            "radar": {"line_width": 2.2, "area_opacity": 0.14},
            "gauge": {"progress_width": 11},
            "wordcloud": {"shadow_blur": 10},
        }),
    ),
    "vibrant": ChartTemplate(
        key="vibrant",
        label="鲜明活力",
        palette=(
            "#2563EB",
            "#F97316",
            "#14B8A6",
            "#8B5CF6",
            "#EF4444",
            "#EAB308",
            "#06B6D4",
            "#EC4899",
            "#22C55E",
            "#64748B",
        ),
        background="#FFFFFF",
        light_tones=VIBRANT_TONES,
        dark_tones=TONE_DARK,
        grid_line="#E2E8F0",
        axis_line="#CBD5E1",
        tooltip_bg="#FFFFFF",
        tooltip_border="#E2E8F0",
        sequential=("#FEF3C7", "#FDE68A", "#F59E0B", "#EF4444", "#8B5CF6"),
        type_options=_type_options({
            "radar": {"area_opacity": 0.16},
            "gauge": {"progress_width": 12},
            "graph": {"link_opacity": 0.4},
        }),
    ),
    "dark": ChartTemplate(
        key="dark",
        label="深色科技",
        palette=(
            "#60A5FA",
            "#F59E0B",
            "#34D399",
            "#F472B6",
            "#A78BFA",
            "#22D3EE",
            "#FB7185",
            "#FACC15",
            "#4ADE80",
            "#94A3B8",
        ),
        background="#0B1220",
        light_tones=TONE_DARK,
        dark_tones=TONE_DARK,
        grid_line="#1E293B",
        axis_line="#334155",
        tooltip_bg="#1E293B",
        tooltip_border="#334155",
        dark=True,
        sequential=("#0B1220", "#1E3A5F", "#2563EB", "#60A5FA", "#BFDBFE"),
        type_options=_type_options({
            "radar": {"area_opacity": 0.18},
            "gauge": {"progress_width": 12},
            "sankey": {"link_opacity": 0.35},
        }),
    ),
    "consulting": ChartTemplate(
        key="consulting",
        label="咨询极简",
        palette=(
            "#172A46",
            "#2E5C8A",
            "#7F9AB5",
            "#A6A6A6",
            "#C9A227",
            "#5B7DB1",
            "#8FA9C9",
            "#B7C9D8",
            "#4B4B4B",
            "#D9DDE3",
        ),
        background="#F7F8FA",
        light_tones=CONSULTING_TONES,
        dark_tones=TONE_DARK,
        grid_line="#E6E9EF",
        axis_line="#C9CED8",
        tooltip_bg="#FFFFFF",
        tooltip_border="#DDE2EA",
        title_left=True,
        sequential=("#F4F6F9", "#C9D3E0", "#7F9AB5", "#2E5C8A", "#172A46"),
        type_options=_type_options({
            "radar": {"line_width": 1.8, "area_opacity": 0.08},
            "gauge": {"progress_width": 8},
        }),
    ),
    "ocean": ChartTemplate(
        key="ocean",
        label="海雾青",
        palette=(
            "#083B5C",
            "#0B7FA8",
            "#3EC6E0",
            "#20BF55",
            "#F7A072",
            "#5C6B73",
            "#3A86FF",
            "#8338EC",
            "#FFBE0B",
            "#A8E6F0",
        ),
        background="#F3FAFC",
        light_tones=OCEAN_TONES,
        dark_tones=TONE_DARK,
        grid_line="#D8EEF4",
        axis_line="#B5D8E2",
        tooltip_bg="#FFFFFF",
        tooltip_border="#CCE6ED",
        sequential=("#E6F7FB", "#A8E6F0", "#3EC6E0", "#0B7FA8", "#083B5C"),
        type_options=_type_options({
            "radar": {"area_opacity": 0.14},
            "sankey": {"link_opacity": 0.32},
        }),
    ),
    "forest": ChartTemplate(
        key="forest",
        label="森野绿",
        palette=(
            "#2F5D50",
            "#7A9A7E",
            "#C9A227",
            "#A97142",
            "#4F6D7A",
            "#9DB4A0",
            "#D9C7A7",
            "#6B705C",
            "#B5838D",
            "#8A9A5B",
        ),
        background="#F7F5EC",
        light_tones=FOREST_TONES,
        dark_tones=TONE_DARK,
        grid_line="#E4E0D0",
        axis_line="#C8C2B0",
        tooltip_bg="#FFFFFF",
        tooltip_border="#DDD6C4",
        title_left=True,
        sequential=("#F2F5EA", "#D7E3C0", "#9DBB7A", "#4F7A5B", "#2F4A3A"),
        type_options=_type_options({
            "radar": {"line_width": 2.2, "area_opacity": 0.15},
            "gauge": {"progress_width": 11},
        }),
    ),
}

DEFAULT_TEMPLATE = "business"
_ACTIVE_TEMPLATE: ContextVar[ChartTemplate] = ContextVar(
    "dvs_chart_template", default=CHART_TEMPLATES[DEFAULT_TEMPLATE]
)


def resolve_template_name(value=None) -> str:
    """把字符串/dict/模板对象归一成模板 key。"""
    if isinstance(value, ChartTemplate):
        return value.key
    if isinstance(value, dict):
        return "custom"
    key = str(value or "").strip().lower()
    return key if key in CHART_TEMPLATES else DEFAULT_TEMPLATE


def _valid_palette(value, fallback: tuple[str, ...]) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        colors = tuple(str(item).strip() for item in value if str(item or "").strip())
        if len(colors) >= 2:
            return colors
    return fallback


def build_template(spec: dict | None = None, base: str | None = None) -> ChartTemplate:
    """用组件 dict 装配自定义模板。

    支持两种写法：
    - {"base": "editorial", "background": {"color": "#..."}, "palette": {"colors": [...]}}
    - {"base": "editorial", "components": {"background": ..., "typography": ...}}
    """
    base_name = str((spec or {}).get("base") or base or DEFAULT_TEMPLATE)
    base_template = CHART_TEMPLATES.get(resolve_template_name(base_name), CHART_TEMPLATES[DEFAULT_TEMPLATE])
    if not isinstance(spec, dict):
        return base_template

    components = spec.get("components")
    if not isinstance(components, dict):
        components = spec

    background_raw = components.get("background", base_template.background)
    background_dark = None
    if isinstance(background_raw, dict):
        background_dark = background_raw.get("dark")
        background_raw = background_raw.get("color")
    background = str(background_raw or base_template.background)

    palette_raw = components.get("palette")
    if isinstance(palette_raw, dict):
        colors = _valid_palette(palette_raw.get("colors"), base_template.palette)
        sequential = _valid_palette(
            palette_raw.get("sequential"), base_template.sequential or base_template.palette
        )
    else:
        colors = _valid_palette(palette_raw, base_template.palette)
        sequential = _valid_palette(
            components.get("sequential"), base_template.sequential or base_template.palette
        )

    tones_raw = components.get("tones") or {}
    light_tones = dict(base_template.light_tones)
    dark_tones = dict(base_template.dark_tones)
    if isinstance(tones_raw, dict):
        light_tones.update(
            {str(k): str(v) for k, v in (tones_raw.get("light") or {}).items()}
        )
        dark_tones.update(
            {str(k): str(v) for k, v in (tones_raw.get("dark") or {}).items()}
        )

    typography = components.get("typography") or {}
    axis = components.get("axis") or {}
    tooltip = components.get("tooltip") or {}
    if not isinstance(typography, dict):
        typography = {}
    if not isinstance(axis, dict):
        axis = {}
    if not isinstance(tooltip, dict):
        tooltip = {}

    type_options = copy.deepcopy(base_template.type_options)
    raw_type_options = components.get("type_options") or {}
    if isinstance(raw_type_options, dict):
        for key, values in raw_type_options.items():
            if isinstance(values, dict):
                type_options.setdefault(str(key), {}).update(values)

    title_align = str(
        typography.get("title_align")
        or ("left" if base_template.title_left else "center")
    ).lower()
    dark = bool(
        spec.get("dark")
        or components.get("dark")
        or background_dark
        or base_template.dark
    )
    return ChartTemplate(
        key=str(spec.get("key") or spec.get("name") or "custom"),
        label=str(spec.get("label") or "自定义模板"),
        palette=colors,
        background=background,
        light_tones=light_tones,
        dark_tones=dark_tones,
        grid_line=str(axis.get("grid_line") or base_template.grid_line),
        axis_line=str(axis.get("axis_line") or base_template.axis_line),
        tooltip_bg=str(tooltip.get("background") or base_template.tooltip_bg),
        tooltip_border=str(tooltip.get("border") or base_template.tooltip_border),
        title_left=title_align == "left",
        dark=dark,
        sequential=sequential,
        font_family=str(typography.get("font_family") or base_template.font_family),
        type_options=type_options,
    )


def resolve_template(value=None) -> ChartTemplate:
    """字符串预设 / JSON 字符串 / dict / ChartTemplate -> ChartTemplate。"""
    if isinstance(value, ChartTemplate):
        return value
    if isinstance(value, dict):
        return build_template(value)
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError, json.JSONDecodeError):
                return CHART_TEMPLATES[DEFAULT_TEMPLATE]
            return build_template(parsed) if isinstance(parsed, dict) else CHART_TEMPLATES[DEFAULT_TEMPLATE]
        return CHART_TEMPLATES.get(text.lower(), CHART_TEMPLATES[DEFAULT_TEMPLATE])
    return CHART_TEMPLATES[DEFAULT_TEMPLATE]


def get_template(value=None) -> ChartTemplate:
    """按名称/组件 dict 取模板（未知回退 business）。"""
    return resolve_template(value)


def template_from_config(value, fallback="business"):
    """从 chart config JSON 里取 template 预设名或组件 dict。"""
    if isinstance(value, dict):
        data = value
    else:
        try:
            data = json.loads(value) if value else {}
        except (TypeError, ValueError, json.JSONDecodeError):
            return fallback
    if not isinstance(data, dict):
        return fallback
    template = data.get("template")
    if isinstance(template, dict):
        return template
    if isinstance(template, str):
        text = template.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError, json.JSONDecodeError):
                return resolve_template_name(fallback)
            return parsed if isinstance(parsed, dict) else resolve_template_name(fallback)
        return resolve_template_name(text)
    return fallback


def active_template() -> ChartTemplate:
    """当前 polish 上下文模板（线程/任务隔离）。"""
    return _ACTIVE_TEMPLATE.get()


def active_template_name() -> str:
    """当前 polish 上下文模板 key。"""
    return active_template().key


def set_active_template(value=None):
    """设置当前 polish 模板对象，返回 token 供 reset。"""
    return _ACTIVE_TEMPLATE.set(resolve_template(value))


def reset_active_template(token) -> None:
    """恢复 polish 前的模板上下文。"""
    _ACTIVE_TEMPLATE.reset(token)


def palette_for(value=None) -> tuple[str, ...]:
    """指定模板/当前上下文的调色板。"""
    return (resolve_template(value) if value is not None else active_template()).palette


def sequential_for() -> tuple[str, ...]:
    """当前模板的连续色阶（heatmap/map visualMap 用）。"""
    return active_template().sequential


def font_family_for() -> str:
    """当前模板的字体栈。"""
    return active_template().font_family


def type_options_for() -> dict[str, dict]:
    """当前模板的图表类型专属参数。"""
    return active_template().type_options


def tone_for(dark: bool) -> dict[str, str]:
    """按当前模板与明暗取文字 token。"""
    template = active_template()
    return template.dark_tones if dark else template.light_tones
