---
name: temporal-heatmap
title: 时段×星期热力矩阵
description: 客流/挂号/访问等按星期与小时分布的二维热力图——先做二维时间透视，空时段保留缺失，不补 0
chart_types: [Heatmap]
analysis_tasks: [relationship, comparison, distribution, trend]
min_rows: 2
user_keywords: [时段, 星期, 周一, 周二, 周三, 周四, 周五, 周六, 周日, 工作日, 周末,
  小时, 时段分布, 班次, 客流, 人流, 客流高峰, 高峰, 挂号, 门诊, 流量, 峰谷, 热力,
  热力图, 热图, 留存, cohort, Cohort, 矩阵, 二维]
require_keywords: true
---

# 时段×星期热力矩阵（temporal-heatmap）

## 适用判断

- 用户关心的是**两个时间维度的交叉分布**，而不是单条时间趋势：
  - 交通/园区：星期 × 小时的地铁进站、道路流量、停车场占用；
  - 医疗：星期 × 小时的挂号量、门诊人数、急诊到达量；
  - 互联网/SaaS：星期 × 小时的访问/订单，或 cohort 的「首周 × 第 N 周留存」；
  - 能源/运维：日期 × 小时的负荷、告警、请求量。
- 典型话术：“工作日和周末的客流高峰在哪些时段”“门诊量按星期和小时怎么分布”
  “看看每天几点最忙”“各周留存的热力矩阵”。
- **不适用**：只有一个时间轴的趋势（用 Line/Area）；只有一个维度的排行（用 Bar）；
  用户明确要热力图时仍按本技能，但先确认两个轴都是有序时间/序数。
- 热力图回答的是“哪种组合更密/更疏”，不要在图上再堆一条合计折线；
  合计看趋势就另出一张 Line。

## 数据加工范式

注入的 `df` 是接入层拆分后的表。最常见两种形态：

1. **已经是宽矩阵**：第一列是行标签（`日期` / `星期` / `周次`），其余列是
   `08时`、`09时`…（或 cohort 的第 0 周、第 1 周…）。接入层把
   `日期 + 小时 + 指标` 透视后就是这种形态。
2. **仍是明细长表**：列里有 `日期`、`小时`/`时段` 和指标值，需要自己
   `groupby` 成矩阵。

先判断行标签，再统一 melt 成 `(行标签, 时段, 值)`，最后补全空组合：

```python
import pandas as pd

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
WEEKDAY_MAP = dict(enumerate(WEEKDAYS))

# 1) 找行标签列：日期列优先；没有就取第一列（星期/周次/cohort）
row_col = next((c for c in ("日期", "统计日期", "星期", "周次") if c in df.columns), df.columns[0])
work = df.copy()

# 2) 行标签 -> 星期（如果行标签是日期）；已经是星期/周次则保持原值
if "日期" in str(row_col) or pd.api.types.is_datetime64_any_dtype(work[row_col]):
    parsed = pd.to_datetime(work[row_col], errors="coerce")
    work["星期"] = parsed.dt.dayofweek.map(WEEKDAY_MAP)
    row_key = "星期"
else:
    row_key = row_col

# 3) 时段列：除行标签外的数值列；按数字自然排序（10时 不能排在 2时 前面）
def _is_time_bucket(col) -> bool:
    text = str(col)
    return (
        text.endswith("时")
        or text.endswith("周")
        or text.startswith("第")
        or any(ch.isdigit() for ch in text)
    )

hour_cols = [c for c in work.columns if c != row_col and c != row_key]
hour_cols = [
    c for c in hour_cols
    if _is_time_bucket(c) or pd.to_numeric(work[c], errors="coerce").notna().any()
]
hour_cols = sorted(hour_cols, key=lambda c: int("".join(ch for ch in str(c) if ch.isdigit()) or 0))

# 4) 宽矩阵 -> 长表；同一行标签、同一时段可能有多天，按业务口径聚合
long = work.melt(
    id_vars=[row_key],
    value_vars=hour_cols,
    var_name="时段",
    value_name="值",
)
long["值"] = pd.to_numeric(long["值"], errors="coerce")
# “典型一天”用平均；要总客流/总量时把 mean 改成 sum，并在标题/副标题写明
matrix = (
    long.groupby([row_key, "时段"], as_index=False, dropna=False)["值"]
    .mean()
)

# 5) 补全完整网格，空组合保留 NaN（后面跳过，绝不补 0）
row_order = WEEKDAYS if row_key == "星期" else list(dict.fromkeys(work[row_key].dropna().astype(str)))
full = pd.MultiIndex.from_product([row_order, hour_cols], names=[row_key, "时段"]).to_frame(index=False)
matrix = full.merge(matrix, on=[row_key, "时段"], how="left")
values = (
    matrix.pivot(index=row_key, columns="时段", values="值")
    .reindex(index=row_order, columns=hour_cols)
)
```

如果 `df` 仍是明细长表（`日期`、`小时`、`值` 三列），先聚合成矩阵再走上面的
第 5 步：

```python
long = df.copy()
long["日期"] = pd.to_datetime(long["日期"], errors="coerce")
long["星期"] = long["日期"].dt.dayofweek.map(WEEKDAY_MAP)
long["值"] = pd.to_numeric(long["值"], errors="coerce")
matrix = long.pivot_table(
    index="星期", columns="小时", values="值",
    aggfunc="mean", dropna=False,
)
```

- **行顺序固定**：星期必须是 `周一…周日`；cohort 用周次自然序；不要按数值排序。
- **时段顺序固定**：按小时数字排序，`8时 < 9时 < 10时 < 19时`；`10时` 不能排在
  `2时` 前面。列名没有数字时，保留源文件顺序。
- **空 bucket**：设备停运、闭诊、尚未发生的 cohort 周都可能是空值。保留为
  NaN / `None`，不要 `fillna(0)`——0 会被画成“客流为零”，与“没有数据”语义不同。
- **聚合口径**：比较“星期几的典型形态”用 `mean`；要回答“总客流”用 `sum`。
  四个完整星期的数据用均值即可，但标题里要写清“日均客流”或“总客流”。
- **cohort 变体**：行 = 首周 cohort，列 = 第 0/1/2… 周，值 = 留存率；
  空组合同样不补 0。它和星期×小时共用同一个 HeatMap 生成结构，不要另写一套图。

## 生成要点

```python
import pandas as pd
from pyecharts import options as opts
from pyecharts.charts import HeatMap
from pyecharts.globals import ThemeType

# matrix 来自上一步：index=行标签，columns=时段
hours = [str(c) for c in matrix.columns]
days = [str(i) for i in matrix.index]
flat = matrix.to_numpy(dtype=float)

data = []
for y_index, day in enumerate(days):
    for x_index, hour in enumerate(hours):
        value = flat[y_index, x_index]
        if pd.isna(value):
            continue  # 空 bucket 直接不画，不要补 0
        data.append([x_index, y_index, round(float(value), 1)])

finite = [item[2] for item in data]
vmax = max(finite) if finite else 1
vmin = min(finite) if finite else 0
if vmax == vmin:
    vmax = vmin + 1  # 全等时避免 visualMap 域为 0

chart = (
    HeatMap(init_opts=opts.InitOpts(width="900px", height="500px", theme=ThemeType.LIGHT))
    .add_xaxis(hours)
    .add_yaxis(
        "客流",
        days,
        data,
        label_opts=opts.LabelOpts(is_show=False),
    )
    .set_global_opts(
        title_opts=opts.TitleOpts(title="工作日与周末客流时段分布", subtitle="日均进站客流"),
        xaxis_opts=opts.AxisOpts(name="时段", type_="category", splitarea_opts=opts.SplitAreaOpts(is_show=True)),
        yaxis_opts=opts.AxisOpts(name="星期", type_="category", splitarea_opts=opts.SplitAreaOpts(is_show=True)),
        visualmap_opts=opts.VisualMapOpts(
            min_=vmin,
            max_=vmax,
            is_piecewise=False,
            is_calculable=True,
            orient="horizontal",
            pos_left="center",
            pos_bottom="1%",
            range_color=["#f7fbff", "#6baed6", "#08306b"],
        ),
    )
)
chart.render()
```

- **`HeatMap` 的 API**：`.add_xaxis(时段)` 设置 x 轴；`.add_yaxis(系列名, 行标签, 数据)`
  设置 y 轴；数据是 `[x_index, y_index, value]` 三元组。**没有 `HeatMap.add`**，
  也不要把 `[类目, 值]` 当成 HeatMap 数据。
- **必须设置 visualMap**，否则所有格子同色。`min_`/`max_` 取实际数据范围，
  不要固定 0–100；客流是计数时尤其不能写死 100。
- **标签**：格子超过 80 个（例如 7×12、7×24）时隐藏数据标签，靠颜色和 tooltip；
  格子少时可以 `position="middle"` 显示数值。
- **坐标轴**：x 轴放时段、y 轴放星期是默认读法；cohort 则 x 轴放“第 N 周”，
  y 轴放 cohort。不要把日期直接堆在 x 轴却又声称是“星期×小时”。
- **标题写清口径**：期间、站点/科室、指标和“日均/总量”。例如
  “人民广场站工作日与周末进站客流（日均，2026-09）”。

## 踩坑点

- `HeatMap` 不是 `Heatmap`（类名大写 M），写错直接 ImportError；`add_yaxis` 的
  第二个参数是 y 轴类目，第三个才是 `[x, y, value]` 数据。
- **用户说“工作日/周末”时不要只画两条折线**：先按 weekday 聚合成 7×N 矩阵，
  否则高峰期和周末形态的交叉关系看不出来。
- 日期按字符串排序会得到 `10月` 在 `2月` 前的错误顺序；时间段同样要按数字自然排序。
- 不要把空 bucket 补 0、不要把缺失行整体删掉；缺失应保持为空，tooltip 不显示即可。
- visualMap 默认可能是 0–100 或 0–1；不按数据范围设置会把真实峰谷压成一片同色。
- 不要把“日期×小时”的矩阵直接当“星期×小时”用；用户问星期分布时先
  `dt.dayofweek` 聚合，问具体日期分布时才保留日期行。
- cohort 留存率是百分比时，`min_=0`、`max_=100`；不要把百分比再乘 100。
- 多站点/多科室需要对比时，一张热力图只放一个对象；多个对象分图或选用户点名的对象，
  不要把不同站点混进同一矩阵。
