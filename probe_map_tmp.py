"""一次性探针：Map 渲染产物的 options JSON 结构。"""
import json
import re
import warnings

warnings.filterwarnings("ignore")

from pyecharts import options as opts
from pyecharts.charts import Map

out = "runtime/_map_probe2.html"
(
    Map()
    .add("销售额（万元）", [["广东", 1850.6], ["北京", 610.8]], "china")
    .set_global_opts(
        title_opts=opts.TitleOpts(title="各省销售额分布"),
        visualmap_opts=opts.VisualMapOpts(min_=610.8, max_=1850.6),
    )
    .render(out)
)
html = open(out, encoding="utf-8").read()
# pyecharts 把 options JSON 嵌在 setOption 调用里
match = re.search(r"setOption\((\{.*\})\);", html, re.S)
options = json.loads(match.group(1)) if match else {}
series = options.get("series") or []
print("series keys:", [sorted(s.keys()) for s in series])
s0 = series[0] if series else {}
print("type:", s0.get("type"), "| map:", s0.get("map"), "| mapType:", s0.get("mapType"))
print("data[0]:", (s0.get("data") or [None])[0])
print("visualMap:", (options.get("visualMap") or [None])[0] if isinstance(options.get("visualMap"), list) else options.get("visualMap"))
