"""一次性探针：种入 wordcloud 插件捆绑镜像并验证内联。"""
import re
import shutil
from pathlib import Path

import warnings

warnings.filterwarnings("ignore")

src = Path("runtime/_wordcloud_plugin.js")
if src.is_file():
    dest = Path("assets/pyecharts_mirror/assets/v6/echarts-wordcloud.min.js")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    src.unlink()
    print("bundled:", dest, dest.stat().st_size, "bytes")

from service.pipeline.chart_asset_inliner import inline_echarts_assets

html = (
    '<html><head>'
    '<script type="text/javascript" src="https://assets.pyecharts.org/assets/v6/echarts.min.js"></script>'
    '<script type="text/javascript" src="https://assets.pyecharts.org/assets/v6/echarts-wordcloud.min.js"></script>'
    '</head><body></body></html>'
)
new_html, inlined, kept = inline_echarts_assets(html, allow_download=False)
print("inlined:", inlined)
print("kept:", kept)
print("CDN left:", re.findall(r"https://assets\.pyecharts\.org[^\"']+", new_html))
print("has plugin content:", "wordCloud" in new_html.lower() or "wordcloud" in new_html.lower())
