---
name: keyword-wordcloud
title: 关键词词云（词频计数）
description: 工单关键词/搜索热词/标签频次等已聚合的「关键词 + 词频」两列表——Top-N 词云，0 频过滤，不引 CDN
chart_types: [WordCloud, Bar]
analysis_tasks: [comparison]
min_rows: 5
user_keywords: [词云, wordcloud, 关键词, 词频, 高频词, 热词, 标签云, 工单关键词,
  关键词分布, 文本标签, 提及次数]
require_keywords: true
---

# 关键词词云（keyword-wordcloud）

## 适用判断

- 数据**已经是聚合好的「关键词 + 词频」两列**（工单关键词月报、搜索热词榜、
  标签计数表），用户想一眼看出哪些词出现得最多："用词云展示这批工单的关键词"
  "看看搜索热词"。
- **不适用**：
  - **自由文本/工单明细（一列长文本）**——当前不支持分词（无 jieba），
    画不了词云；改用提示用户先做关键词计数，或用 Bar 展示已有分类的计数；
  - 词频之外还要看趋势/占比——词云只能表达"相对频次"，趋势用 Line、
    精确占比用 Bar/Pie；
  - 词数 < 5（词云没有信息量，用 Bar）。
- 词云只表达相对大小，精确数值写进 tooltip/副标题；需要精读时补一张 Top-N Bar。

## 数据加工范式

注入的 `df`：`[关键词列, 词频列]`（可能还有日期等冗余列，取前两列即可）。

```python
import pandas as pd

word_col = next((c for c in ("关键词", "词语", "热词", "标签") if c in df.columns), df.columns[0])
count_col = next((c for c in ("出现次数", "词频", "次数", "提及次数") if c in df.columns), df.columns[1])

words = df[[word_col, count_col]].dropna(subset=[word_col]).copy()
words[word_col] = words[word_col].astype(str).str.strip()   # 尾随空格算清洗
words[count_col] = pd.to_numeric(words[count_col], errors="coerce")
words = words.dropna(subset=[count_col])
words = words[words[count_col] > 0]                          # 0/负频次不进词云
words = words.groupby(word_col, as_index=False)[count_col].sum()  # 同词多行先聚合
words = words.sort_values(count_col, ascending=False).head(100)   # 词云最多 100 词

data_pair = [[row[word_col], float(row[count_col])] for _, row in words.iterrows()]
```

- **0 频次的词不进词云**：`sizeRange` 按最小词渲染会把 0 频词画成看不见的点，
  还占布局名额。
- **最多 100 词**：词再多会密不透风且渲染明显变慢；长尾词交给 Bar/明细。
- 同义词（"退款慢" / "退款 慢"）**不要擅自合并**——只做 strip 清洗；
  语义合并需要业务判断，说明后留给用户决定。
- 词频口径混用时（次数 + 占比两列）只取用户点名的那一列，单位写进副标题。

## 生成要点

```python
from pyecharts import options as opts
from pyecharts.charts import WordCloud

min_count = min(v for _, v in data_pair)
max_count = max(v for _, v in data_pair)
# 字号按量级映射：最大词固定 72，最小词随频次差距缩放（最低 12 保证可读）
low = max(12, int(72 * min_count / max_count)) if max_count > 0 else 16

chart = (
    WordCloud(init_opts=opts.InitOpts(width="920px", height="600px"))
    .add(
        "",
        data_pair,
        word_size_range=[low, 72],
        rotate_step=45,
        shape="circle",
    )
    .set_global_opts(
        title_opts=opts.TitleOpts(title="工单关键词", subtitle="字号越大出现次数越多"),
        tooltip_opts=opts.TooltipOpts(trigger="item", formatter="{b}: {c} 次"),
    )
)
chart.render()
```

- **`word_size_range` 按数据量级设置**：词频 10~5000 时固定 `[12, 24]` 会看不出
  差距；上界 72、下界按 `min/max` 比例缩放（不低于 12）。
- `rotate_step=45`（横竖交错排布更紧凑）；`shape` 用默认 `"circle"`，
  不要为了花哨用 `"star"`（词会互相挤掉）。
- 词云的 JS 插件（echarts-wordcloud）由框架自动内联进产物，离线可打开；
  **不要在代码里手写 `<script>` 引 CDN**。
- 图例关闭：词云没有图例语义；tooltip 显示词与次数。

## 踩坑点

- 把自由文本列当关键词列画词云是最常见错法——注入的 df 必须已有
  「关键词 + 计数」结构，长文本先确认无法分词再回退 Bar（按已有分类计数）。
- 词频列有 0/负值（统计窗口对齐产生的占位行）会触发 `sizeRange` 下界异常，
  范式里先 `> 0` 过滤。
- 词数很少（<10）时词云空洞——降级 Top-N Bar 并说明原因，不要硬撑。
- 用户说"关键词"但数据是**分类列 + 计数列**（如 各问题类型工单数）时，
  那是 Bar 的场景；词云只在"词"语义（文本标签）下使用。
