---
name: hr-compensation
title: 薪酬分布与异常值
description: 按部门/职级看月薪分布：分组箱线图 + 观测散点；必须直接使用原始员工明细，不要 run_view 预聚合
chart_types: [Boxplot]
analysis_tasks: [distribution, comparison]
time_like: false
min_rows: 20
min_series: 1
require_keywords: true
user_keywords: [薪酬, 薪资, 工资, 月薪, 年薪, 奖金, 薪酬分布, 薪资分布,
  工资分布, 部门薪酬, 职级薪酬, 人力成本, 调薪, 薪酬异常, 工资异常]
---

# 薪酬分布与异常值

## 适用判断

- 用户想比较**不同部门 / 职级 / 岗位 / 团队**的薪酬水平、离散程度和异常值，而不是只看一个总数。
- 数据是员工明细粒度：一行一名员工，至少有一个分组列（部门/职级）和一个薪酬列（月薪/年薪）。
- 箱线图需要**原始观测值**。如果用户只想要“各部门平均工资排名”，普通 Bar 更合适；
  如果用户明确要“分布、波动、异常值、中位数”，优先 Boxplot。
- 单个部门只有 1–3 人时箱线图统计不稳定，应该提示样本量不足，或只画散点。
- **硬性要求**：直接用原始员工明细 series（行=员工，含分组列+薪酬列）；不要先用
  `run_view` 把五数概括/均值物化成新 series，否则生成阶段拿不到员工观测值，无法叠加散点。

## 数据加工范式

接入层通常给到 `df`：行=员工，列=部门/职级/月薪/年度奖金/司龄。先确定分组列和薪酬列：

```python
import pandas as pd
from pyecharts import options as opts
from pyecharts.charts import Boxplot, Grid, Scatter

group_col = next(
    (c for c in ("部门", "职级", "岗位", "团队", "区域") if c in df.columns),
    None,
)
salary_col = next(
    (c for c in ("月薪", "薪资", "工资", "基本工资", "年薪") if c in df.columns),
    None,
)
if group_col is None or salary_col is None:
    raise ValueError("缺少分组列或薪酬列")

work = df[[group_col, salary_col]].copy()
work[salary_col] = pd.to_numeric(work[salary_col], errors="coerce")
work = work.dropna(subset=[group_col, salary_col])
work = work[work[salary_col] > 0]
```

按分组计算箱线图五数概括，并默认按中位数降序（用户有明确部门顺序时按用户顺序）：

```python
groups = work.groupby(group_col)[salary_col]
summary = pd.DataFrame({
    "min": groups.min(),
    "q1": groups.quantile(0.25),
    "median": groups.median(),
    "q3": groups.quantile(0.75),
    "max": groups.max(),
})
order = summary["median"].sort_values(ascending=False).index.tolist()
box_values = [
    summary.loc[name, ["min", "q1", "median", "q3", "max"]].tolist()
    for name in order
]
```

## 生成要点

箱线图 + 原始观测散点叠加在同一坐标系：

```python
box = (
    Boxplot()
    .add_xaxis(order)
    .add_yaxis(
        salary_col,
        Boxplot.prepare_data(box_values),
        label_opts=opts.LabelOpts(is_show=False),
    )
    .set_global_opts(
        title_opts=opts.TitleOpts(title="各部门月薪分布"),
        yaxis_opts=opts.AxisOpts(name="月薪（元）", is_scale=True),
        xaxis_opts=opts.AxisOpts(name="部门"),
    )
)

scatter_data = []
for name in order:
    values = work.loc[work[group_col] == name, salary_col].tolist()
    scatter_data.extend([[name, value] for value in values])

# 关键：add_xaxis 非空时 pyecharts 会把 x 轴与数据对自动 zip，
# 120 个观测会被截成 4 个。这里先留空，再手工写入与箱线图一致的类目。
scatter = (
    Scatter()
    .add_xaxis([])
    .add_yaxis(
        "员工月薪",
        scatter_data,
        symbol_size=6,
        label_opts=opts.LabelOpts(is_show=False),
    )
)
scatter.options["xAxis"][0]["data"] = order

grid_opts = opts.GridOpts(
    pos_top="12%", pos_bottom="16%", pos_left="8%", pos_right="5%"
)
chart = Grid().add(box, grid_opts=grid_opts).add(scatter, grid_opts=grid_opts)
chart.render()
```

- `Boxplot.prepare_data(...)` 接收的是**每组五数概括**，不是原始薪酬数组；直接把原始值传进去会画出错误的箱体。
- 散点的 `x` 轴类目要与箱线图**逐字相同、同顺序**；每个员工用 `[部门, 月薪]` 数据对，
  不要给 `Scatter.add_xaxis` 传重复 120 次的部门名——pyecharts 会把 x 轴和数据对
  自动 `zip`，观测点会被截断成 4 个（真机踩过）。
- 两张图用**完全相同的 `grid_opts`** 叠加，`chart_polish` 会合并重复坐标轴；不要用上下分屏的 Grid。
- 薪酬远离 0 时给 y 轴 `is_scale=True`，让箱体差异看得清；如果包含 0 或负值，先检查数据口径。
- 观测点超过 800 个时，箱线图仍用全量数据算五数概括，散点只抽样展示（例如每 N 行取 1 个），
  避免画上万个点拖慢页面；抽样规则写进 `assumptions`。
- 用户明确要异常值清单时，按 1.5×IQR 计算并在文字里列出；图上散点已经能显示离群位置，
  不要再用 `markPoint` 重复标注一大堆点。

## 踩坑点

- **不要先 groupby 求均值再画箱线图**；均值只是单个数值，箱线图必须基于员工明细。
- 不要把 `年度奖金`、`社保`、`公积金` 混进 `月薪`；月薪和年薪也不能放同一数值轴。
- 不要硬编码部门名称或顺序；部门顺序来自数据或用户明确要求。
- 某个部门样本量 <5 时，箱线图五数概括不稳定；在 `assumptions` 说明，必要时只画散点或合并小部门。
- 不要用 `add_xaxis([salary_col] * n)` 画散点；必须重复分组列的值，否则点会落到同一类别上。
- 月薪是文本（如 `"18,000"`）时，接入层通常已归一化；不要重新 `str.replace` 猜测口径，保持 `df` 类型即可。
