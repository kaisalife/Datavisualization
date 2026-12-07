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

import json
from contextvars import ContextVar
from dataclasses import dataclass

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
    """一套完整的图表视觉模板。"""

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
    ),
}

DEFAULT_TEMPLATE = "business"
_ACTIVE_TEMPLATE: ContextVar[str] = ContextVar(
    "dvs_chart_template", default=DEFAULT_TEMPLATE
)


def resolve_template_name(name: str | None = None) -> str:
    """把外部传入的模板名归一成已注册 key；未知/空值回退默认。"""
    key = str(name or "").strip().lower()
    return key if key in CHART_TEMPLATES else DEFAULT_TEMPLATE


def get_template(name: str | None = None) -> ChartTemplate:
    """按名称取模板（未知回退 business）。"""
    return CHART_TEMPLATES[resolve_template_name(name)]


def template_from_config(value: str | None, fallback: str = "business") -> str:
    """从 chart config JSON/字符串里取 template；非法值回退 fallback。"""
    try:
        data = json.loads(value) if value else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return resolve_template_name(fallback)
    if not isinstance(data, dict):
        return resolve_template_name(fallback)
    return resolve_template_name(str(data.get("template") or fallback))


def active_template_name() -> str:
    """当前 polish 上下文使用的模板 key（线程/任务隔离）。"""
    return _ACTIVE_TEMPLATE.get()


def set_active_template(name: str | None = None):
    """设置当前 polish 模板，返回 token 供 reset。"""
    return _ACTIVE_TEMPLATE.set(resolve_template_name(name))


def reset_active_template(token) -> None:
    """恢复 polish 前的模板上下文。"""
    _ACTIVE_TEMPLATE.reset(token)


def palette_for(name: str | None = None) -> tuple[str, ...]:
    """当前/指定模板的调色板；不传 name 时取 polish 上下文模板。"""
    return get_template(name or active_template_name()).palette


def tone_for(dark: bool) -> dict[str, str]:
    """按当前模板与明暗取文字 token（覆盖上方旧版单主题实现）。"""
    template = get_template(active_template_name())
    return template.dark_tones if dark else template.light_tones
