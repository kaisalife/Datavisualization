"""保底出图（批次 4-F）。

LLM 生成失败（debug 回路耗尽 / 模型不可用 / 代码不可修复）时，按 plan 的
x/y 字段用确定性模板直接画一张基础图，让用户拿到可用的产物；失败代码仍在
日志与 failed 代码文件里可查。只覆盖最通用的五种类型，其余类型保持失败并
给出原因。

模板代码与 LLM 生成代码走同一沙箱执行链（注入读取 + polish + 数值核对），
产物带警告 ``CHART_FALLBACK_TEMPLATE`` 标识，不会冒充智能生成结果。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from service.observability import get_logger

try:
    from Entity.plan_models import plan_get
except ImportError:  # pragma: no cover - 包内相对导入
    from ..plan_models import plan_get

logger = get_logger(__name__)

_FALLBACK_TYPES = {"Line", "Bar", "Area", "Scatter", "Pie"}

_TEMPLATE_BODY = '''
from pyecharts.charts import Line, Bar, Pie, Scatter
from pyecharts import options as _fo

_x_col = {x_col!r}
_y_cols = {y_cols!r}
_chart_type = {chart_type!r}
_title = {title!r}

_df = df
if _x_col not in _df.columns:
    _df = _df.reset_index()
if _x_col not in _df.columns or not _y_cols:
    raise ValueError("计划字段不在数据中，无法绘制基础图")

_xv = _df[_x_col].astype(str).tolist()
_chart = None
if _chart_type in ("Line", "Bar", "Area"):
    # pyecharts 没有 Area 类：面积图用 Line 渲染（polish 统一处理填充样式）
    _cls = {{"Line": Line, "Bar": Bar, "Area": Line}}[_chart_type]
    _chart = _cls()
    _chart.add_xaxis(_xv)
    _plotted = 0
    for _y in _y_cols:
        if _y not in _df.columns:
            continue
        _vals = _pd.to_numeric(_df[_y], errors="coerce").round(4).fillna(0).tolist()
        _chart.add_yaxis(str(_y), _vals)
        _plotted += 1
    if not _plotted:
        raise ValueError("数值列不在数据中，无法绘制基础图")
elif _chart_type == "Pie":
    _y = _y_cols[0]
    if _y not in _df.columns:
        raise ValueError("数值列不在数据中，无法绘制基础图")
    _vals = _pd.to_numeric(_df[_y], errors="coerce")
    _data = [[_xv[i], float(_vals.iloc[i]) if _vals.notna().iloc[i] else 0.0]
             for i in range(len(_df))]
    _chart = Pie()
    _chart.add("", _data)
else:  # Scatter
    _y = _y_cols[0]
    if _y not in _df.columns:
        raise ValueError("数值列不在数据中，无法绘制基础图")
    _data = []
    for i in range(len(_df)):
        try:
            _data.append([float(_df[_x_col].iloc[i]), float(_df[_y].iloc[i])])
        except (TypeError, ValueError):
            continue
    if not _data:
        raise ValueError("没有可绘制的数值点")
    _chart = Scatter()
    _chart.add_xaxis([p[0] for p in _data])
    _chart.add_yaxis(str(_y), [p[1] for p in _data])

_chart.set_global_opts(
    title_opts=_fo.TitleOpts(title=_title),
    xaxis_opts=_fo.AxisOpts(name=_x_col),
    yaxis_opts=_fo.AxisOpts(name=" / ".join(_y_cols[:2])),
)
_chart.render()
'''


def can_fallback(plan: dict) -> bool:
    """plan 类型是否支持保底模板，且 x/y 字段齐备。"""
    chart_type = str(plan_get(plan, "chart_type", ""))
    if chart_type not in _FALLBACK_TYPES:
        return False
    y_axis = plan_get(plan, "y_axis", None)
    if not y_axis:
        return False
    return bool(str(plan_get(plan, "x_axis", "") or "").strip())


def fallback_warning(plan: dict) -> dict:
    """保底产物的校验警告项（进 validation.warnings，不阻断）。"""
    return {
        "code": "CHART_FALLBACK_TEMPLATE",
        "message": "智能生成未成功，已按计划自动绘制基础图（数值经同一校验链核对）",
        "chart_type": str(plan_get(plan, "chart_type", "")),
    }


def render_fallback_chart(
    plan: dict,
    read_code: str,
    *,
    charts_folder: Path,
    plan_id: str,
    template: Any = "business",
) -> tuple[bool, str, str, str]:
    """生成并执行保底模板代码。

    Args:
        plan: 图表计划（chart_type/x_axis/y_axis/chart_title）
        read_code: series 注入读取段（与 LLM 生成路径同一物化产物）
        charts_folder: HTML 输出目录
        plan_id: 产物命名
        template: 视觉模板（与主链路一致）

    Returns:
        (ok, chart_path, code, error, data_stats)
    """
    from service.pipeline.chart_sandbox import execute_chart_code

    x_col = str(plan_get(plan, "x_axis", "") or "")
    y_axis = plan_get(plan, "y_axis", None)
    y_cols = [str(y) for y in (y_axis if isinstance(y_axis, list) else [y_axis]) if str(y).strip()]
    title = str(plan_get(plan, "chart_title", "") or plan_get(plan, "plan_name", "") or "图表")

    body = _TEMPLATE_BODY.format(
        x_col=x_col, y_cols=y_cols,
        chart_type=str(plan_get(plan, "chart_type", "")),
        title=title,
    )
    code = (read_code + "\n" + body) if read_code else body
    result = execute_chart_code(
        code, charts_folder=charts_folder, plan_id=plan_id, template=template,
    )
    if result.success and result.chart_path:
        logger.info("保底出图成功", plan_id=plan_id, chart_path=result.chart_path)
        return True, result.chart_path, code, "", result.data_stats
    error = result.output or "保底模板执行失败"
    logger.warning("保底出图失败", plan_id=plan_id, error=error[:200])
    return False, "", code, error, None
