"""生成 funnel-conversion 场景的注册转化 fixture（一次性，产物提交入库）。

按 docs/行业场景扩展规划.md §4.1 规范：
- 这是增长分析系统导出的「环节到达人数」报表，一行 = 一个业务环节；
- 列名用行业原生词（环节/到达人数），不写 category/value；
- 环节按业务顺序排列，数值严格递减（访问 > 注册 > 激活 > 下单 > 支付）；
- 整体转化率 4.05%，各步转化率 40% / 45% / 30% / 75%，
  用于验证生成代码保持环节顺序、不按值重新排序；
- GBK 编码（分析系统导出常态）。
"""
from __future__ import annotations

import csv
from pathlib import Path

OUT = Path(__file__).resolve().parent / "signup_funnel.csv"

STAGES = [
    ("访问", 120_000),
    ("注册", 48_000),
    ("激活", 21_600),
    ("下单", 6_480),
    ("支付", 4_860),
]


def main() -> None:
    with OUT.open("w", encoding="gbk", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["环节", "到达人数"])
        writer.writerows(STAGES)

    print("整体转化率:", round(STAGES[-1][1] / STAGES[0][1] * 100, 2), "%")
    for (prev_name, prev), (name, value) in zip(STAGES, STAGES[1:]):
        print(f"{prev_name}->{name}:", round(value / prev * 100, 1), "%")


if __name__ == "__main__":
    main()
