---
name: china-region-map
title: 省级区域分布图（中国地图）
description: 各省/自治区/直辖市单指标分布——区域填色地图（Map），地名先清洗成 region 键，未匹配行过滤不臆造
chart_types: [Map, Bar]
analysis_tasks: [comparison, composition]
min_rows: 4
user_keywords: [地图, 中国地图, 省份地图, 区域地图, 填色地图, 各省, 省份, 全国, 区域分布,
  地域, 地理分布, 行政区划, 分布图, map]
require_keywords: true
---

# 省级区域分布图（china-region-map）

## 适用判断

- 用户关心的是**指标在省级行政区上的空间分布**："全国各省销售分布""哪些省份门店最多"
  "做个省份地图""区域分布填色图"。列里的值是省级地名（带不带后缀都常见：
  广东省 / 北京市 / 内蒙古自治区 / 新疆维吾尔自治区）。
- **不适用**：
  - 地级市/区县数据——省级 china 地图画不了市级，改用 Top-N Bar 并在注释说明；
  - 时间趋势（用 Line）、两个指标关系（用 Scatter）、环节转化（用 Funnel）；
  - 用户只是随口说"分布"但没有地名语义（如年龄分布）——那是 Histogram。
- 一个指标一张地图；两个指标都想要地理视角时出两张，或第二张用 Bar 排名辅助。
- 海外/全球数据不要硬套 china 地图（region 键对不上会整图空白）。

## 数据加工范式

注入的 `df` 行标签（或指定列）是省级地名，**必须先清洗**——echarts china 地图的
region 键是短名（"广东"），带后缀的值对不上会被地图静默忽略，表现为整片空白：

```python
import re

import pandas as pd

region_col = next(
    (c for c in ("省份", "省", "地区", "省份/直辖市", "省/自治区/直辖市", "区域") if c in df.columns),
    df.columns[0],
)
value_col = next((c for c in ("销售额", "数量", "门店数", "数值") if c in df.columns), df.columns[1])

regions = df[[region_col, value_col]].dropna(subset=[region_col]).copy()
regions[value_col] = pd.to_numeric(regions[value_col], errors="coerce")
regions = regions.dropna(subset=[value_col])

# 地名清洗：剥民族自治区/特别行政区/自治区/省/市后缀（北京市→北京，广东省→广东，
# 内蒙古自治区→内蒙古，新疆维吾尔自治区→新疆，香港特别行政区→香港）
regions["_region"] = (
    regions[region_col].astype(str).str.replace(
        r"\s+", "", regex=True
    ).str.replace(
        r"(维吾尔|壮族|回族)?自治区$|特别行政区$|省$|市$", "", regex=True
    )
)

# 只保留能对上省级 region 键的行；同一地区多条记录先聚合
KNOWN_REGIONS = {
    "北京", "天津", "上海", "重庆", "河北", "山西", "辽宁", "吉林", "黑龙江",
    "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南",
    "广东", "海南", "四川", "贵州", "云南", "陕西", "甘肃", "青海", "台湾",
    "内蒙古", "广西", "西藏", "宁夏", "新疆", "香港", "澳门",
}
regions = regions[regions["_region"].isin(KNOWN_REGIONS)]
regions = regions.groupby("_region", as_index=False)[value_col].sum()

data_pair = [[row["_region"], float(row[value_col])] for _, row in regions.iterrows()]
```

- **不要臆造映射**：清洗后仍匹配不上省级地名的行直接过滤；它们是地级市/区县
  或海外地区，硬猜会把数值安到错误的省份上。
- 匹配上的行数过少（比如少于 4 个省份）时，地图信息量不足，改用 Top-N Bar
  排名并在 `chart_reason` 里说明原因，不要硬画一片空地图。
- 同名地区多行（分月/分渠道的各省数据）先 `groupby` 聚合，一张地图只表达一个指标口径。

## 生成要点

```python
from pyecharts import options as opts
from pyecharts.charts import Map

values = [v for _, v in data_pair]

chart = (
    Map(init_opts=opts.InitOpts(width="1000px", height="620px"))
    .add("销售额（万元）", data_pair, "china")
    .set_global_opts(
        title_opts=opts.TitleOpts(title="各省销售额分布"),
        visualmap_opts=opts.VisualMapOpts(
            min_=min(values),
            max_=max(values),
            range_text=["高", "低"],
            is_piecewise=False,
        ),
        tooltip_opts=opts.TooltipOpts(trigger="item", formatter="{b}: {c}"),
    )
)
chart.render()
```

- **`maptype` 固定写 `"china"`**（第 2 个位置参数），大小写必须一致；
  框架会把地图 JS 内联进 HTML，产物离线可打开，不要自己引 CDN 脚本。
- **`visualmap` 必须显式给 `min_`/`max_`**（按数据范围），不要写死 0-100——
  销售额是几万时全图会一片深色，看不出省份差异。
- 系列名写清指标 + 单位（"销售额（万元）"），tooltip 用 `{b}: {c}` 显示"省份: 数值"。
- 数值悬停只对匹配上的 region 生效；标题里不要写"全国 34 省"这类与实际数据行数不符的说法。

## 踩坑点

- 地名带后缀没清洗是本类图**第一大失败原因**：症状是地图渲染成功但几乎所有省份无色。
  清洗范式必须放在数据变换阶段，不要指望 ECharts 模糊匹配。
- "陕西省"清洗后是"陕西"，但"陕西"不能误剥成"陕"——后缀正则只剥结尾，
  不要用 `strip("省市")` 这种按字符剥离（会把"北京"剥成"北"）。
- 直辖市数据（北京市/上海市/重庆市/天津市）剥后缀后是"北京/上海/重庆/天津"，
  与 region 键一致；不要给直辖市单独设色阶。
- 用户显式说"用柱状图"时以用户为准（Bar 排名），地图只进备选；
  plan 被标为 `Map` 时才生成地图代码。
