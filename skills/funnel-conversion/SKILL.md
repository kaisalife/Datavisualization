---
name: funnel-conversion
title: 转化漏斗（环节递减）
description: 注册→下单→支付、曝光→点击→成交等有序环节的转化与流失——Funnel 保持业务顺序，按会话去重
chart_types: [Funnel]
analysis_tasks: [composition, comparison, relationship]
min_rows: 3
user_keywords: [漏斗, 转化, 转化率, 环节, 流程, 曝光, 点击, 注册, 激活, 下单, 支付,
  报名, 录取, 离职流程, 留存, 流失, CVR, UV, uv, 成交, 付费]
require_keywords: true
---

# 转化漏斗（funnel-conversion）

## 适用判断

- 用户关心的是**一条有先后顺序的业务流程，以及每一步的相对流失**：
  - 电商/增长：曝光 → 点击 → 访问 → 注册 → 下单 → 支付；
  - SaaS：试用 → 激活 → 付费 → 续费；
  - 招聘/人力：投递 → 面试 → 录用 → 入职，或离职流程各节点；
  - 教育：报名 → 审核 → 缴费 → 录取。
- 典型话术：“注册到支付的转化怎么样”“看看每个环节流失多少”“哪一步掉得最多”
  “做个转化漏斗”。
- **不适用**：无序类目的构成（用 Pie/Treemap）、单指标时间趋势（用 Line）、
  两个指标的关系（用 Scatter）；这些都没有“必须按顺序经过”的语义。
- 漏斗的每个环节应满足“到达后一环节的人必然经过前一环节”。如果数据是
  互斥的行为标签（例如“只浏览”“只下单”），先换算成“到达至少该环节”的人数，
  不要直接把互斥计数画成漏斗。
- 多套渠道/机型要比较时，一张图只放一个整体漏斗；需要分渠道就各画一张，
  或先画各渠道整体转化率 Bar，不要把多个漏斗硬叠在一个 series 里。

## 数据加工范式

注入的 `df` 可能是两种形态，处理口径不同：

### 形态一：已经聚合的「环节 + 到达人数」报表（最常见）

```python
import pandas as pd

stage_col = next((c for c in ("环节", "阶段", "步骤", "转化环节") if c in df.columns), df.columns[0])
value_col = next((c for c in ("到达人数", "人数", "用户数", "转化数", "数量") if c in df.columns), df.columns[1])

stages = df[[stage_col, value_col]].dropna(subset=[stage_col]).copy()
stages[value_col] = pd.to_numeric(stages[value_col], errors="coerce")
stages = stages.dropna(subset=[value_col]).reset_index(drop=True)

# 保持业务顺序：有 环节序号/步骤号 就按序号；否则保留源文件顺序。
order_col = next((c for c in ("环节序号", "步骤号", "序号") if c in df.columns), None)
if order_col:
    stages = df[[stage_col, order_col, value_col]].dropna().sort_values(order_col)

names = stages[stage_col].astype(str).tolist()
values = [float(v) for v in stages[value_col].tolist()]

# 后一环节大于前一环节通常是口径错误：保留业务顺序并警告，不要为了图形好看重排
if any(current > previous for previous, current in zip(values, values[1:])):
    import warnings
    warnings.warn("漏斗出现后一环节大于前一环节，请检查统计口径或跨期数据", RuntimeWarning)
```

### 形态二：会话/用户事件日志「会话ID + 环节 + 时间」

一行 = 一次事件，**不能按行计数**。每个会话只取它到达的最深环节，再反向累计：

```python
import pandas as pd

id_col = next(
    (c for c in ("会话ID", "用户ID", "session_id", "user_id") if c in df.columns),
    None,
)
if id_col and "环节" in df.columns:
    event = (
        df.dropna(subset=[id_col, "环节"])
        .drop_duplicates([id_col, "环节"])
        .copy()
    )
    order = list(dict.fromkeys(event["环节"].astype(str)))  # 源数据中的业务顺序
    rank = {name: index for index, name in enumerate(order)}
    event["_rank"] = event["环节"].astype(str).map(rank)
    event = event.dropna(subset=["_rank"])

    # 每个会话最深到达环节
    deepest = event.groupby(id_col)["_rank"].max()
    # 到达第 i 环节的会话数 = 最深环节 >= i 的会话数
    names = order
    values = [int((deepest >= index).sum()) for index in range(len(order))]
```

- 若日志里同一会话在同一环节重复出现，先 `drop_duplicates(["会话ID", "环节"])`，
  否则会重复计数；不要用事件行数当人数。
- 若数据里是「是否注册/是否下单/是否支付」这类宽表标记，按标记求和得到各环节
  累计人数；不要把它们当成互斥类别。
- 聚合报表如果给的是“本环节新增人数”而不是“到达人数”，先做累计和再画；
  漏斗的每一段必须是“至少到达该环节”的累计口径。
- 若某一步人数**大于**前一步，保留业务顺序并输出 warning，不要为了让图形好看
  而重排或静默修正数据；这通常意味着口径错误或跨期数据混用。

## 生成要点

```python
from pyecharts import options as opts
from pyecharts.charts import Funnel
from pyecharts.globals import ThemeType

# names / values 来自上一步（业务顺序）
overall = (values[-1] / values[0] * 100) if values and values[0] > 0 else 0.0
data_pair = [[name, value] for name, value in zip(names, values)]

# 原始计数要显式给 max_；默认 100 会把几万人的漏斗压扁。
# 百分比口径 max 本来就是 100；0-1 比例口径才把满量程补到 1。
top = max(values) if values else 1
if top <= 1:
    top = 1

chart = (
    Funnel(init_opts=opts.InitOpts(width="900px", height="500px", theme=ThemeType.LIGHT))
    .add(
        "",
        data_pair,
        sort_="none",                 # 保持注册→下单→支付的业务顺序
        min_=0,
        max_=top,
        gap=2,
        label_opts=opts.LabelOpts(
            position="inside",
            formatter="{b} {c}",
            color="#ffffff",
        ),
        itemstyle_opts=opts.ItemStyleOpts(border_color="#ffffff", border_width=1),
    )
    .set_global_opts(
        title_opts=opts.TitleOpts(
            title="注册到支付的转化漏斗",
            subtitle=f"整体转化率 {overall:.1f}%",
        ),
        legend_opts=opts.LegendOpts(is_show=False),
        tooltip_opts=opts.TooltipOpts(trigger="item", formatter="{b}: {c}"),
    )
)
chart.render()
```

- **`sort_` 必须是 `"none"`**：pyecharts 默认 `"descending"`，在数据不严格递减时
  会按值重排，用户看到“支付”跑到“注册”上面；保持业务顺序是漏斗的首要语义。
- **`max_` 按数据量级设置**：原始人数是几万/几十万时必须 `max_=max(values)`；
  百分比口径（0–100）才用 100。否则所有环节会被挤成接近满宽，看不出流失。
- 第一步放最上面（Funnel 默认垂直方向即可）；不要 `reversal_axis()` 把顺序倒过来。
- 标签默认 `position="inside"` 显示“环节 + 人数”；环节名很长时缩小字号或
  改用 `position="right"`，不要让文字压到旁边的漏斗。
- 标题/副标题写清流程和整体转化率；各步转化率可写在分析文字或 tooltip 里，
  不要把百分比当成人数的值。
- 图例默认关闭：每个环节已在漏斗内标注，再加图例会和标题/标签抢空间。

## 踩坑点

- **事件行不是用户数**：按 `会话ID`/`用户ID` 去重，并取最深环节反向累计；
  直接 `len(df)` 会把一次访问的多次点击重复算成多个人。
- **不要按值排序**：`sort_="descending"` 会把业务顺序打乱；即使当前数据刚好递减，
  也应该显式写 `sort_="none"`，避免数据更新后悄悄变顺序。
- **不要用 `max_=100` 画原始计数**：几万人的值会被压到同一宽度；先判断是计数
  还是百分比，再决定量程。
- 环节为 0 也要保留在序列里（显示为 0），不要 drop；否则用户看不出“完全流失”。
- 不要把“流失人数”插在流程中间当新环节；漏斗的环节必须来自真实业务流程。
- 不要用 Pie/Bar 替代漏斗：Pie 丢失顺序，Bar 丢失“逐级累计”的语义。
- 多渠道数据不要混成一个漏斗；先确认用户要整体还是分渠道，分渠道时分别生成。
- 数据里同时有“访问人数”和“访问率”时，只选人数作为 Funnel value；
  百分比留到副标题/分析里，不要混用两种量纲。
