---
name: finance-portfolio
title: 组合收益、回撤与相关性
description: 资产净值/收益率序列 → 收益分布 Histogram + 回撤 Area + 相关性 HeatMap；先算日收益再画图
chart_types: [Histogram, Area, Heatmap]
analysis_tasks: [distribution, trend, relationship]
time_like: true
min_rows: 60
min_series: 1
require_keywords: true
user_keywords: [收益, 收益率, 回撤, 最大回撤, 相关性, 相关系数, 组合,
  风险, 波动, 净值, 夏普, 资产配置, 股票, 基金, 债券, 黄金, 组合净值]
---

# 组合收益、回撤与相关性

## 适用判断

- 用户想从**净值/收益率序列**看组合的风险收益特征：收益分布、最大回撤、资产相关性。
- 数据通常是日频宽表：一行一个日期，多列资产净值/收盘价/收益率。
- 一个提示词可能对应多张图：`Histogram`（收益分布）、`Area`（回撤曲线）、
  `Heatmap`（相关性矩阵）。每张图只回答一个问题，不要把所有东西塞进一张图。
- 只有一个资产时，收益分布和回撤仍可画；相关性矩阵没有意义，应跳过或说明需要至少 2 个资产。

## 数据加工范式

先判断列里是**净值**还是**收益率**：

```python
import pandas as pd

work = df.copy()
time_col = next(
    (c for c in ("日期", "时间", "date", "datetime", "交易日期") if c in work.columns),
    work.columns[0],
)
work[time_col] = pd.to_datetime(work[time_col], errors="coerce")
work = work.dropna(subset=[time_col]).sort_values(time_col).reset_index(drop=True)

numeric_cols = [
    c for c in work.columns
    if c != time_col and pd.api.types.is_numeric_dtype(work[c])
]
# 净值/收盘价通常 > 0.5 且没有负值；收益率列名或负值优先按收益率处理
return_named = any(
    token in str(c).lower()
    for c in numeric_cols
    for token in ("收益", "涨跌", "return", "pct")
)
has_negative = bool((work[numeric_cols] < 0).any().any())
is_nav = (not return_named) and (not has_negative) and (
    any(
        token in str(c).lower()
        for c in numeric_cols
        for token in ("净值", "nav", "收盘", "价格", "price")
    )
    or (
        len(work) > 5
        and work[numeric_cols].median().abs().median() > 0.5
    )
)

if is_nav:
    nav = work.set_index(time_col)[numeric_cols].apply(pd.to_numeric, errors="coerce")
    returns = nav.pct_change().dropna()
else:
    returns = work.set_index(time_col)[numeric_cols].apply(pd.to_numeric, errors="coerce").dropna()
    nav = (1.0 + returns).cumprod()
```

- 相关性和收益分布都必须基于**日收益率**，不要直接对净值水平求相关系数。
- 识别组合列：`等权组合 / 组合 / 组合净值 / portfolio`；有就用它画分布和回撤，
  否则用资产收益的等权平均作为组合收益：
  ```python
  portfolio_col = next((c for c in returns.columns if "组合" in str(c) or "portfolio" in str(c).lower()), None)
  if portfolio_col:
      portfolio_returns = returns[portfolio_col]
      portfolio_nav = nav[portfolio_col]
  else:
      portfolio_returns = returns.mean(axis=1)
      portfolio_nav = (1.0 + portfolio_returns).cumprod()
  ```
- 相关性矩阵只使用**单个资产列**，排除组合列，避免“组合与资产”的重复解读。
- 用户/plan 明确指定单一资产时，分布和回撤用该资产收益，不要硬套组合列。

## 形态一：收益分布 Histogram

```python
import numpy as np
from pyecharts import options as opts
from pyecharts.charts import Bar

values = portfolio_returns.dropna()
bins = min(10, max(4, int(len(values) ** 0.5)))
counts, edges = pd.cut(values, bins=bins, retbins=True)
labels = [f"{edges[i] * 100:.2f}%~{edges[i + 1] * 100:.2f}%" for i in range(len(edges) - 1)]
freq = pd.cut(values, bins=edges).value_counts().sort_index().tolist()

hist = (
    Bar()
    .add_xaxis(labels)
    .add_yaxis("交易日数", freq, bar_max_width=42)
    .set_global_opts(
        title_opts=opts.TitleOpts(title="组合日收益分布"),
        xaxis_opts=opts.AxisOpts(name="日收益率区间"),
        yaxis_opts=opts.AxisOpts(name="交易日数"),
    )
)
hist.render()
```

- 收益单位统一成百分比标签（`x100`），轴名写明“日收益率”。
- 分箱数按样本量 `min(10, max(4, int(len(values) ** 0.5)))`，不要固定 8/10 箱。
- 直方图本质是 Bar；不要 import 不存在的 `Histogram` 类。

## 形态二：回撤 Area

```python
drawdown = (portfolio_nav / portfolio_nav.cummax() - 1.0) * 100

area = (
    Line()
    .add_xaxis([d.strftime("%Y-%m-%d") for d in portfolio_nav.index])
    .add_yaxis(
        "组合回撤",
        [round(float(v), 2) for v in drawdown],
        is_symbol_show=False,
        areastyle_opts=opts.AreaStyleOpts(opacity=0.25),
        markpoint_opts=opts.MarkPointOpts(
            data=[opts.MarkPointItem(type_="min", name="最大回撤")]
        ),
    )
    .set_global_opts(
        title_opts=opts.TitleOpts(title="组合回撤曲线"),
        xaxis_opts=opts.AxisOpts(name="日期"),
        yaxis_opts=opts.AxisOpts(name="回撤（%）", is_scale=True),
    )
)
area.render()
```

- 回撤 = `净值 / 历史最高净值 - 1`，结果**小于等于 0**；不要把累计收益叫回撤。
- `Area` 用 `Line` + `areastyle_opts` 实现，不要 import 不存在的 `Area` 类。
- `markpoint type_="min"` 标最大回撤点；横轴类目是日期字符串，与净值索引对齐。
- 多资产时不建议把多条回撤面积叠在一起；优先组合回撤，或让用户指定资产。

## 形态三：相关性 Heatmap

```python
asset_cols = [c for c in returns.columns if c != portfolio_col]
corr = returns[asset_cols].corr().round(2)
data = [
    [i, j, float(corr.iloc[i, j])]
    for i in range(len(asset_cols))
    for j in range(len(asset_cols))
]

heat = (
    HeatMap()
    .add_xaxis(asset_cols)
    .add_yaxis("相关系数", asset_cols, data, label_opts=opts.LabelOpts(is_show=True, formatter="{c}"))
    .set_global_opts(
        title_opts=opts.TitleOpts(title="资产日收益相关性"),
        xaxis_opts=opts.AxisOpts(type_="category", name="资产"),
        yaxis_opts=opts.AxisOpts(type_="category", name="资产"),
        visualmap_opts=opts.VisualMapOpts(
            min_=-1, max_=1, is_calculable=True, orient="horizontal", pos_bottom="2%"
        ),
    )
)
heat.render()
```

- 类名是 `HeatMap`（大写 M），不是 `Heatmap`；import 错会直接 ImportError。
- `data` 必须是 `[x_index, y_index, value]`，不是 `[资产名, 资产名, value]`。
- `visualMap` 固定 `min_=-1, max_=1`，否则相关系数 0.8 和 0.1 的颜色不可比。
- 资产数 2–6 时标签清晰；超过 8 个资产考虑只选重点资产，避免标签拥挤。

## 踩坑点

- 先算收益再算相关性/分布；对净值水平求相关会得到虚高且无意义的系数。
- 不要把累计收益率当回撤；回撤必须有“从历史高点回落”的口径。
- 收益率小数（0.012）和百分数（1.2）不能混用；本技能统一用百分比展示时，计算仍保留小数。
- 不要硬编码资产名称；资产列从数据里取，组合列按名称识别。
- 直方图不要画满 0 频数区间；分箱数按样本量。
- 只有一个资产时跳过 Heatmap，并在 `assumptions` 说明“相关性需要至少两个资产”。
- 不要为了凑三张图重复画同一指标；用户只要收益分布时就只画 Histogram。
