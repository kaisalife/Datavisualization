---
name: hierarchy-sunburst
title: 层级构成旭日图（父级×子级）
description: 部门×费用科目、产品线×品类、组织×预算等两级构成——宽表建嵌套树画 Sunburst，负值剔除不臆造
chart_types: [Sunburst, Treemap]
analysis_tasks: [composition]
min_rows: 3
user_keywords: [旭日图, sunburst, 层级, 构成树, 层级构成, 父子, 组织架构, 部门构成,
  产品线构成, 预算树, 费用构成, 二级构成, 树状构成, 嵌套]
require_keywords: true
---

# 层级构成旭日图（hierarchy-sunburst）

## 适用判断

- 用户关心的是**两级构成的内部结构**："各部门的费用构成""每个产品线下哪些品类
  卖得多""预算树里各部门的钱花在哪"。内圈是父级（部门/产品线），外圈是子级
  （科目/品类），扇区大小是数值。
- **数据形态是宽表**：行标签 = 父级（如 `部门`），多个数值列 = 子级
  （如 `人力` / `设备` / `差旅`）。注入的 `df` 正是这种形态
  （`df.columns = [父级列, 数值列1, 数值列2, ...]`）。
- **不适用**：
  - 无层级关系的单层构成（用 Pie/Treemap）；
  - **两级长表**（`大类` / `子类` / `数值` 各占一列）：接入层只保留第一个维度列，
    子类列不在注入的 `df` 里，画不了两级树——改用 Treemap（按子类聚合）或
    按 `大类` 出构成 Pie，并在 `chart_reason` 里说明原因；
  - 含负值的口径（如盈亏）——Sunburst 不支持负值，用 Bar。
- 一个指标口径一棵树；多指标（如 `人力` 和 `差旅` 之外还有 `人数`）时只取
  用户点名的那一个口径，不要把不同量纲混进一棵树。

## 数据加工范式

注入的 `df`：`[父级列, 数值列1, 数值列2, ...]`（宽表）。把每行展开成父子树：

```python
import pandas as pd

label_col = df.columns[0]                     # 父级列（部门/产品线…）
value_cols = [c for c in df.columns[1:]]      # 子级列（科目/品类…）

tree = []
for _, row in df.iterrows():
    parent = str(row[label_col]).strip()
    if not parent:
        continue
    children = [
        {"name": col, "value": float(row[col])}
        for col in value_cols
        if pd.notna(row[col]) and float(row[col]) > 0
    ]
    if children:                              # 整行子级被剔空时父级一并剔除
        tree.append({"name": parent, "children": children})
```

- **负值 / 0 必须剔除**：Sunburst 不支持负值，0 会画出零宽度扇区；剔除后
  空的父级不再出现在树里，不要造一个 `value: 0` 的占位节点。
- 同名父级多行（分月的各部门费用）先 `groupby(label_col).sum()` 聚合成一行，
  一棵树只表达一个指标口径（比如"2024 年度"），不要把多期数据叠进同一棵树。
- 子级列名就是外圈标签——列名要可读（`人力` 而不是 `cost_labor`）；
  数值列很多（>12）时扇区密不透风，改用 Top-N Bar。
- 想先看父级总量时，内圈数值就是 children 的和（ECharts 自动汇总），**不要**
  手工给父级塞 `value`——同时给父级 value 和 children 会导致比例错乱。

## 生成要点

```python
from pyecharts import options as opts
from pyecharts.charts import Sunburst

chart = (
    Sunburst(init_opts=opts.InitOpts(width="920px", height="600px"))
    .add(
        "",
        tree,                              # 上一步的嵌套树
        radius=["12%", "88%"],             # 中心留空，两级读得清
        label_opts=opts.LabelOpts(formatter="{b}"),
    )
    .set_global_opts(
        title_opts=opts.TitleOpts(title="各部门费用构成"),
        legend_opts=opts.LegendOpts(is_show=False),
        tooltip_opts=opts.TooltipOpts(trigger="item", formatter="{b}: {c}"),
    )
)
chart.render()
```

- **`radius=["12%", "88%"]` 必须显式设置**：默认实心圆会把两级挤在一起，
  中心留空才能看清父级分环。
- 标签用 `formatter="{b}"`（只显示名称）；扇区很小时 ECharts 会自动隐藏标签，
  不要强行 `rotate` 或缩小字号到不可读。
- 图例关闭：树的外圈就是标签，再加图例会重复且占空间。
- tooltip 用 `formatter="{b}: {c}"`；父级节点的 `{c}` 是子级之和，写分析文字时
  注意区分父级合计与子级明细。

## 踩坑点

- 数据不是宽表（两级长表）时**画不了**本图——子级列不在注入的 `df` 里，
  不要在生成代码里写 `df["子类"]`（KeyError）；回退 Treemap/Pie 并说明原因。
- 父级同时给 `value` 和 `children` 是常见错法：ECharts 会以 value 为准画内圈，
  外圈比例与内圈对不上；父级节点只给 `name` + `children`。
- 空 children 列表会导致该节点渲染成不可点击的空环——整行剔空时连父级一起剔除。
- 用户说"构成"但没提层级词时（如"各产品销售额占比"）优先 Pie/Treemap；
  本技能只在明确"层级/父子/构成树/旭日"语义下使用。
