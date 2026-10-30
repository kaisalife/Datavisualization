"""关键词词云（keyword-wordcloud）场景回归（无 LLM）。

fixture 口径 + 技能范式实跑 + 技能命中 + wordcloud 插件捆绑内联 + prompt 契约。
数据与验收基准见 tests/fixtures/industry/keyword_wordcloud/README.md；
真模型 e2e 在 tests/test_file/test_industry_e2e.py（needs_llm）。
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import pytest

from service.data_ingestion import DataSource, ingest
from service.pipeline.chart_data_check import chart_type_mismatch, summarize_chart_options
from service.skills import get_skill_registry

pytestmark = pytest.mark.whitebox

FIXTURE_DIR = Path(__file__).resolve().parents[0] / "fixtures" / "industry" / "keyword_wordcloud"
CSV_PATH = FIXTURE_DIR / "工单关键词.csv"
SKILL_BODY = (Path(__file__).resolve().parents[1] / "skills" / "keyword-wordcloud" / "SKILL.md").read_text(
    encoding="utf-8"
)

WORDCLOUD_PLUGIN_URL = "https://assets.pyecharts.org/assets/v6/echarts-wordcloud.min.js"


@pytest.fixture(scope="module")
def keywords() -> pd.DataFrame:
    return pd.read_csv(CSV_PATH, encoding="gbk")


# ── fixture 口径 ──────────────────────────────────────────────


def test_fixture_is_realistic_and_baseline_matches(keywords: pd.DataFrame):
    assert (FIXTURE_DIR / "README.md").is_file()
    assert (FIXTURE_DIR / "make_ticket_keywords.py").is_file()

    assert list(keywords.columns) == ["关键词", "出现次数"]
    assert len(keywords) == 24
    assert keywords["关键词"].iloc[0] == "退款慢" and keywords["出现次数"].iloc[0] == 456
    # 0 频次占位行在末尾
    assert keywords["出现次数"].min() == 0
    assert keywords.loc[keywords["出现次数"] == 0, "关键词"].tolist() == ["系统故障"]
    assert round(float(keywords["出现次数"].sum()), 1) == 3341.0


# ── 接入形态 + 技能范式实跑 ───────────────────────────────────


async def test_ingest_shape(tmp_path: Path):
    profile = await ingest(
        DataSource(kind="file", path=str(CSV_PATH), name="工单关键词")
    )
    series = list(profile.series_catalog.series)
    assert len(series) == 1
    spec = series[0]
    assert spec.axis_kind == "categorical_comparison"
    assert spec.row_label_column == "关键词"
    assert list(spec.column_label_columns) == ["出现次数"]


def test_skill_body_builds_clean_pairs(keywords: pd.DataFrame):
    """技能正文的词频清洗范式必须能在 fixture 上实跑（0 频过滤 + Top-N 截断）。"""
    blocks = re.findall(r"```python(.*?)```", SKILL_BODY, re.S)
    build_blocks = [b for b in blocks if "data_pair" in b and "head(100)" in b]
    assert build_blocks, "技能正文缺少可执行的词频清洗代码块"

    ns: dict = {"df": keywords.copy()}
    exec(compile(build_blocks[0], "<skill>", "exec"), ns)
    data_pair = ns["data_pair"]

    names = [w for w, _ in data_pair]
    assert "系统故障" not in names, "0 频词必须被过滤"
    assert ["退款慢", "物流破损", "客服态度"] == names[:3]
    assert all(v > 0 for _, v in data_pair)
    assert len(data_pair) == 23  # 24 - 1 个 0 频行
    assert data_pair[0][1] == 456.0


def test_wordcloud_skill_is_keyword_gated_and_selected():
    registry = get_skill_registry()
    skill = registry.get("keyword-wordcloud")
    assert skill is not None
    assert skill.metadata.get("require_keywords") is True
    assert "WordCloud" in (skill.metadata.get("chart_types") or [])

    common = dict(
        chart_type="WordCloud",
        analysis_task="comparison",
        time_like=False,
        rows=24,
        series_count=1,
    )
    assert skill.matches(user_prompt="用词云展示这批工单的高频关键词", **common)
    assert skill.matches(user_prompt="看看这个月的搜索热词分布", **common)
    assert not skill.matches(user_prompt="各问题类型的工单数对比", **common)  # 分类计数 → Bar
    assert not skill.matches(user_prompt="按月份画销售额趋势", **common)


# ── 插件捆绑内联（词云离线自包含） ────────────────────────────


def test_wordcloud_plugin_served_from_bundled_mirror(tmp_path: Path):
    """echarts-wordcloud 插件不随 pyecharts 分发，CDN 证书过期 → 捆绑镜像兜底。"""
    from service.pipeline.chart_asset_inliner import ensure_remote_asset

    path = ensure_remote_asset(WORDCLOUD_PLUGIN_URL, cache_dir=tmp_path, allow_download=False)
    data = path.read_bytes()
    assert data, "捆绑镜像 echarts-wordcloud.min.js 不应为空"
    assert b"wordcloud" in data.lower() or b"echarts" in data[:8192]


def test_wordcloud_chart_html_inlines_bundled_plugin(tmp_path: Path):
    from service.pipeline.chart_asset_inliner import inline_echarts_assets

    html = (
        '<html><head>'
        '<script type="text/javascript" src="https://assets.pyecharts.org/assets/v6/echarts.min.js"></script>'
        f'<script type="text/javascript" src="{WORDCLOUD_PLUGIN_URL}"></script>'
        '</head><body></body></html>'
    )
    new_html, inlined, kept = inline_echarts_assets(
        html, allow_download=False, cache_dir=tmp_path
    )
    # 插件走捆绑镜像内联；echarts.min.js 无捆绑镜像、隔离缓存未命中 → 保留 CDN（真实渲染走缓存命中）
    assert inlined == [WORDCLOUD_PLUGIN_URL]
    assert kept == ["https://assets.pyecharts.org/assets/v6/echarts.min.js"]
    assert WORDCLOUD_PLUGIN_URL not in new_html


# ── 守护层 / prompt 同步 ──────────────────────────────────────


def test_wordcloud_series_type_matches_data_check():
    options = {
        "series": [{
            "type": "wordCloud",
            "sizeRange": [12, 72],
            "data": [{"name": "退款慢", "value": 456, "textStyle": {"color": "rgb(1,2,3)"}}],
        }]
    }
    summary = summarize_chart_options(options)
    assert chart_type_mismatch(summary, "WordCloud") is None
    bar_summary = summarize_chart_options({"series": [{"type": "bar", "data": []}]})
    assert chart_type_mismatch(bar_summary, "WordCloud") is not None


def test_generate_prompt_explains_wordcloud_scaling_and_filtering():
    from prompts.chart_gen_prompt import agent_generate_chart_prompt

    assert "from pyecharts.charts import WordCloud" in agent_generate_chart_prompt
    assert "word_size_range" in agent_generate_chart_prompt
    assert "rotate_step=45" in agent_generate_chart_prompt
    assert "词频 ≤0 的词剔除" in agent_generate_chart_prompt
    assert "100" in agent_generate_chart_prompt  # 词数截断
