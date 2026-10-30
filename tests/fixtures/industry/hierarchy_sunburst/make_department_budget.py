"""生成 hierarchy-sunburst 场景的部门预算 fixture（一次性，产物提交入库）。

按 docs/行业场景扩展规划.md §4.1 规范：
- 这是财务系统导出的「部门 × 费用科目」年度预算宽表，一行 = 一个部门；
- 列名用行业原生词（部门/人力成本/设备采购/差旅费/培训费），不写 name/children；
- 行标签 = 父级（部门），多个数值列 = 子级（科目）——Sunburst 宽表建树的
  标准形态，series 拆分契约（row_label + 多列数值）完整承载两级层级；
- 行政部的培训费为 0：考验"负值/0 剔除、不画零宽度扇区"的范式；
- 分布带真实特征：研发部人力成本独大，市场部差旅占比高；
- GBK 编码（财务系统导出常态）。
"""
from __future__ import annotations

import csv
from pathlib import Path

OUT = Path(__file__).resolve().parent / "部门预算.csv"

# (部门, 人力成本, 设备采购, 差旅费, 培训费)  单位：万元
ROWS = [
    ("研发部", 480.0, 150.5, 32.0, 25.0),
    ("市场部", 220.0, 60.0, 88.5, 40.0),
    ("销售部", 260.0, 45.0, 120.0, 35.0),
    ("售后部", 180.0, 30.0, 18.0, 12.0),
    ("行政部", 150.0, 20.0, 10.0, 0.0),
]


def main() -> None:
    with OUT.open("w", encoding="gbk", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["部门", "人力成本", "设备采购", "差旅费", "培训费"])
        writer.writerows(ROWS)

    subjects = ["人力成本", "设备采购", "差旅费", "培训费"]
    total = sum(r[i] for r in ROWS for i in range(1, 5))
    print("部门数:", len(ROWS), "科目数:", len(subjects))
    print("预算合计:", round(total, 1), "万元")
    for idx, subject in enumerate(subjects, start=1):
        print(subject, "合计:", round(sum(r[idx] for r in ROWS), 1))
    print("研发部合计:", round(sum(ROWS[0][1:]), 1))
    print("行政部培训费:", ROWS[-1][4], "（0，须剔除）")


if __name__ == "__main__":
    main()
