"""生成 keyword-wordcloud 场景的工单关键词 fixture（一次性，产物提交入库）。

按 docs/行业场景扩展规划.md §4.1 规范：
- 这是客服系统导出的「关键词 + 出现次数」月度统计表，一行 = 一个关键词；
- 列名用行业原生词（关键词/出现次数），不写 name/value；
- 分布带真实特征：售后类词（退款慢/物流破损/客服态度）高频领先，长尾词多；
- 末行「系统故障」0 频次——统计窗口对齐的占位行，考验 ">0 过滤、不画零频词"；
- GBK 编码（客服系统导出常态）。
"""
from __future__ import annotations

import csv
from pathlib import Path

OUT = Path(__file__).resolve().parent / "工单关键词.csv"

ROWS = [
    ("退款慢", 456), ("物流破损", 389), ("客服态度", 356), ("发货延迟", 302),
    ("尺寸不符", 267), ("色差", 234), ("漏发", 198), ("包装破损", 176),
    ("质量瑕疵", 155), ("发票问题", 132), ("退换货流程", 118), ("APP卡顿", 102),
    ("优惠券失效", 88), ("赠品缺失", 76), ("客服响应慢", 64), ("尺寸偏大", 52),
    ("色差明显", 45), ("发货错误", 38), ("安装困难", 31), ("噪音大", 24),
    ("配件不全", 18), ("续航短", 12), ("说明书不清", 8), ("系统故障", 0),
]


def main() -> None:
    with OUT.open("w", encoding="gbk", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["关键词", "出现次数"])
        writer.writerows(ROWS)

    nonzero = [r for r in ROWS if r[1] > 0]
    print("关键词数:", len(ROWS), "（其中 0 频次 1 行）")
    print("非零词频合计:", sum(r[1] for r in nonzero))
    print("TOP3:", nonzero[:3])
    print("最低非零频次:", nonzero[-1])


if __name__ == "__main__":
    main()
