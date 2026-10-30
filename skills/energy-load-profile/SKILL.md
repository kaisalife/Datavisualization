---
name: energy-load-profile
title: 日负荷曲线与峰谷时段
description: 多日小时负荷按 0-23 时对齐成多条日曲线；高峰/低谷时段用 markArea 标注，缺失小时保留为空
chart_types: [Line, Area]
analysis_tasks: [trend, comparison]
time_like: true
min_rows: 48
min_series: 1
require_keywords: true
user_keywords: [负荷, 用电, 电力, 峰谷, 峰段, 谷段, 日负荷, 负荷曲线,
  变压器, 能耗, 用电量, 电流, 功率, 峰谷时段, 负荷率]
---

# 日负荷曲线与峰谷时段

## 适用判断

- 用户想看**多天的小时负荷曲线**：每天一条线，横轴对齐到 0–23 时，比较日间形态、
  高峰/低谷出现的时间。
- 数据通常是小时采集明细：一行一个时刻，至少有时间列和负荷列；常见列名
  `采集时间 / 有功负荷 / 温度`、`时间 / 用电量 / 设备`。
- 如果用户只是要“总用电量排行”或“月度趋势”，不要用本技能：前者是 Bar，后者是普通 Line。
- 设备很多时先按设备聚合或选一台；不要把几十台设备的负荷叠在一张图上。

## 数据加工范式

先解析时间，再按「小时 × 日期」透视为宽表：

```python
import pandas as pd

work = df.copy()
time_col = next(
    (c for c in ("采集时间", "时间", "datetime", "timestamp", "日期时间") if c in work.columns),
    work.columns[0],
)
load_col = next(
    (c for c in ("有功负荷", "负荷", "用电量", "功率", "电流") if c in work.columns),
    None,
)
if load_col is None:
    raise ValueError("缺少负荷列")

work[time_col] = pd.to_datetime(work[time_col], errors="coerce")
work[load_col] = pd.to_numeric(work[load_col], errors="coerce")
work = work.dropna(subset=[time_col, load_col])
work["日期"] = work[time_col].dt.strftime("%Y-%m-%d")
work["小时"] = work[time_col].dt.hour

# 默认展示最近 7 天；用户指定日期范围时按用户范围过滤
days = sorted(work["日期"].unique())[-7:]
work = work[work["日期"].isin(days)]

wide = (
    work.pivot_table(
        index="小时", columns="日期", values=load_col, aggfunc="mean"
    )
    .reindex(range(24))
)
```

- `reindex(range(24))` 后缺失小时保留 `NaN`，**不要 `fillna(0)`**；0 是真实读数，空缺不是 0。
- 如果有多个设备，先按设备筛选或分组；不要在一条 series 里把设备负荷相加后当单台曲线。
- 负荷单位在列名里（kW / MW / kWh）要原样保留到轴名，不要跨单位混画。

## 峰谷时段

优先使用用户明确给出的峰/谷时间；没有给定时，用日均曲线滚动 3 小时窗口推导：

```python
from pyecharts import options as opts

avg = wide.mean(axis=1, skipna=True)
roll = avg.rolling(3).mean()
areas = []
if avg.notna().sum() >= 6 and (avg.max() - avg.min()) > 0.05 * abs(avg.mean()):
    peak_end = int(roll.idxmax())
    valley_end = int(roll.idxmin())
    peak_start = max(0, peak_end - 2)
    valley_start = max(0, valley_end - 2)
    if not (peak_start <= valley_end and valley_start <= peak_end):
        areas = [
            opts.MarkAreaItem(
                name="高峰时段",
                x=(f"{peak_start}时", f"{peak_end}时"),
            ),
            opts.MarkAreaItem(
                name="低谷时段",
                x=(f"{valley_start}时", f"{valley_end}时"),
            ),
        ]
```

- `rolling(3)` 的值落在窗口末尾，所以起点要 `end - 2`。
- 高峰/低谷窗口重叠、或曲线几乎平直（max-min ≤ 5% 均值）时，不画峰谷区间，在
  `assumptions` 说明“负荷较平稳，未强行标注峰谷”。
- 用户明确说“峰段 8–11 点、谷段 0–6 点”时直接用用户时段，不要用数据推导覆盖用户口径。

## 生成要点

```python
from pyecharts import options as opts
from pyecharts.charts import Line

x = [f"{h}时" for h in range(24)]
line = Line().add_xaxis(x)
for index, day in enumerate(wide.columns):
    line.add_yaxis(
        str(day),
        [None if pd.isna(v) else round(float(v), 1) for v in wide[day]],
        is_symbol_show=False,
        markarea_opts=opts.MarkAreaOpts(
            data=areas,
            itemstyle_opts=opts.ItemStyleOpts(color="#f5deb3", opacity=0.22),
            label_opts=opts.LabelOpts(position="insideTop", color="#8a6d3b"),
        ) if index == 0 and areas else None,
    )

line.set_global_opts(
    title_opts=opts.TitleOpts(title="多日负荷曲线与峰谷时段"),
    xaxis_opts=opts.AxisOpts(name="时刻"),
    yaxis_opts=opts.AxisOpts(name=load_col, is_scale=True),
    legend_opts=opts.LegendOpts(pos_bottom="2%"),
    tooltip_opts=opts.TooltipOpts(trigger="axis"),
)
line.render()
```

- x 轴类目可用 `0时…23时`，也可用 `00…23` / `00:00…23:00`；选定一种后，
  `markArea` 的起止字符串必须与类目**逐字一致**，不能混用两种格式。
- 只把 `markarea_opts` 挂在第一条日曲线上，避免 7 条线重复叠加同一块底色。
- 7 条线时图例放底部并允许横向滚动；超过 7 天先取最近 7 天，或在 `assumptions` 说明抽样。
- 想看“平均日曲线”时用 Area 单条线 + 峰谷区间；不要把 7 天的面积全部叠在一起。
- 缺失小时会让折线断开，这是正确表达；不要用前值填充掩盖停机/缺采。

## 踩坑点

- 不要直接把 168 个时间戳当 x 轴画 168 个点；必须派生 `小时` 并透视成 `小时 × 日期`，
  否则多天无法对齐比较。
- 不要把 `温度` 画到负荷轴上；如用户明确要求双轴，再单独加右轴并注明单位。
- `pivot_table` 默认会把缺失组合丢掉；`reindex(range(24))` 必须保留，避免缺小时被压缩。
- 峰谷时段是数据推导结果，不是电网政策；在 `assumptions` 写清“按日均曲线 3 小时窗口推导”。
- 用户给了明确峰谷时段时以用户为准；不要再画一套数据推导的区间。
