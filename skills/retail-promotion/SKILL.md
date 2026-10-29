---
name: retail-promotion
title: 零售促销期分析
description: 日销售趋势 + 促销活动期 markArea 注记；识别促销窗口、对比促销前后，不臆造活动日期
chart_types: [Line, Area]
analysis_tasks: [trend, comparison]
time_like: true
min_rows: 7
min_series: 1
require_keywords: true
user_keywords: [促销, 大促, 活动期, 活动期间, 促销期, 双十一, 双11, 618, 年货节,
  春节, 购物节, 预热, 爆发期, 满减, 折扣, 活动日]
---

# 零售促销期分析

## 适用判断

- 用户明确提到**促销 / 大促 / 活动期 / 双十一 / 618 / 春节 / 预热 / 爆发**等业务语义，
  并希望看销售、订单、GMV、客流在活动窗口内外的变化。
- 数据通常是**日粒度或周粒度**的经营数据，至少有一个时间列和一个数值指标列。
- 目标不是单纯画趋势线，而是回答：
  - 活动期销售有没有明显抬升？
  - 促销窗口具体落在哪几天？
  - 活动前后日均水平差多少？
- 用户只说“销售额趋势”且没有活动语义时，**不要加载本技能**（`require_keywords` 已门控）；
  普通趋势交给通用 Line/Area 规则即可。

## 数据加工范式

接入层给到的 `df` 常见形态是「一行一个日期，多列指标」，例如
`日期 / 销售额 / 订单数 / 促销标记`。先统一日期，再识别连续促销区间：

```python
import pandas as pd

work = df.copy()
date_col = "日期" if "日期" in work.columns else work.columns[0]
work[date_col] = pd.to_datetime(work[date_col], errors="coerce")
work = work.dropna(subset=[date_col]).sort_values(date_col).reset_index(drop=True)
work["日期标签"] = work[date_col].dt.strftime("%Y-%m-%d")

flag_col = next(
    (c for c in ("促销标记", "促销", "活动标记", "is_promo") if c in work.columns),
    None,
)
ranges = []
if flag_col is not None:
    flag = pd.to_numeric(work[flag_col], errors="coerce").fillna(0)
    active_dates = work.loc[flag > 0, date_col].sort_values()
    for day in active_dates:
        if ranges and (day - ranges[-1][1]).days <= 1:
            ranges[-1][1] = day
        else:
            ranges.append([day, day])
```

- 促销标记是文本 `是 / 否` 时，先映射成 `1 / 0`；无法确认含义就不要画区间。
- **活动日期只能来自数据标记或用户明确给出的日期**。不要根据标题、文件名或“618”三个字
  自行推演出 6 月 18 日，也不要把整个 6 月都涂成活动期。
- 两段促销之间隔 1 天以上就断开；如果业务上周末也属于活动期，在 `assumptions` 说明后再合并。
- 区间最多保留 1–3 段。超过 3 段时优先保留销售额贡献最大的几段，其余在 `assumptions` 说明。

## 生成要点

```python
from pyecharts import options as opts
from pyecharts.charts import Line

x = work["日期标签"].tolist()
y = work["销售额"].tolist()
areas = [
    opts.MarkAreaItem(
        name="促销期",
        x=(start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")),
    )
    for start, end in ranges
]

line = (
    Line()
    .add_xaxis(x)
    .add_yaxis(
        "销售额",
        y,
        is_symbol_show=False,
        markarea_opts=opts.MarkAreaOpts(
            data=areas,
            itemstyle_opts=opts.ItemStyleOpts(color="#f5deb3", opacity=0.28),
            label_opts=opts.LabelOpts(position="insideTop", color="#8a6d3b"),
        ),
    )
    .set_global_opts(
        title_opts=opts.TitleOpts(title="618促销期销售额走势"),
        yaxis_opts=opts.AxisOpts(name="销售额（元）"),
        xaxis_opts=opts.AxisOpts(name="日期"),
    )
)
line.render()
```

- `markarea_opts` 挂在**第一个主 series** 的 `add_yaxis` 上；多系列只挂一次，避免同一块
  区域被重复叠加、颜色越描越深。
- `x=(起, 止)` 的字符串必须和 x 轴类目**逐字一致**：x 轴是 `2026-06-01`，区间也用
  `2026-06-01`；x 轴是 `6月1日`，区间也用 `6月1日`。不要混用两种格式，否则区间不显示。
- 促销底色要淡（`opacity` 0.2–0.3），标签 4–8 字；不要用主题色大面积盖住折线。
- 用户要强调体量/累计时可用 `Area`；只想看走势时用 `Line`，不要默认堆面积。
- 想看促销前后对比时，可在同一张图用 `markLine` 标活动开始/结束，或在文案里给出
  “促销期日均 / 非促销期日均 / 提升幅度”；不要在图上堆 4 段以上区间。
- 数据点超过 60 个时 x 轴标签会自动间隔，`markArea` 仍按类目值匹配；不要为了标签显示
  把日期改写成 1、2、3 这样的序号。

## 踩坑点

- 不要把“618”硬编码成 6 月 18 日；活动日期必须来自数据或用户输入。
- `pd.to_datetime` 失败的行要丢弃并在 `assumptions` 说明，不能让 `NaT` 进入 x 轴。
- 促销标记是数值 `0/1` 时，`0` 不是缺失值；不要用 `dropna()` 把非促销日整行删掉。
- 多段促销的标签不要都叫“活动”，至少写成“促销期1 / 促销期2”，或按用户给的阶段名命名。
- 累计占比、同比、环比等派生指标先在 pandas 算好，不要把计算逻辑塞进 `formatter` 字符串。
