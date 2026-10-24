"""生成 temporal-heatmap 场景的地铁客流 fixture（一次性，产物提交入库）。

按 docs/行业场景扩展规划.md §4.1 规范：
- 这是车站 AFC 系统按「日期 × 小时」导出的客流明细，一行 = 某天某小时进站量；
- 列名用行业原生词（日期/小时/站点/进站客流/数据来源），不写 category/value；
- 4 个完整星期，工作日早高峰（08–09 时）与晚高峰（17–18 时）、
  周末午后高峰（13–15 时）形成可辨认的二维形态；
- 每周六 10 时设备检修，客流写成 ``—`` 占位符，考验空 bucket 不补 0；
- GBK 编码（车站导出系统常态，走 CSV 编码探测）。
"""
from __future__ import annotations

import csv
from datetime import date, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parent / "traffic_week_hour.csv"

HOURS = [f"{hour:02d}时" for hour in range(8, 20)]

# 工作日：早高峰 + 晚高峰；周末：午后高峰。相同 12 个时段便于二维比较。
WEEKDAY_FACTORS = [
    1.68, 1.46, 1.10, 1.00, 1.02, 0.96,
    0.94, 0.98, 1.12, 1.78, 1.96, 1.30,
]
WEEKEND_FACTORS = [
    0.62, 0.80, 1.08, 1.28, 1.40, 1.62,
    1.82, 1.70, 1.38, 1.18, 1.05, 0.88,
]

START = date(2026, 9, 1)
DAYS = 28


def main() -> None:
    rows: list[list[object]] = []
    for day_index in range(DAYS):
        current = START + timedelta(days=day_index)
        is_weekend = current.weekday() >= 5
        factors = WEEKEND_FACTORS if is_weekend else WEEKDAY_FACTORS
        # 每周基数略有差异，避免所有星期几一模一样；完全不随机，保证可复现。
        base = 1080 + (current.isocalendar().week % 3) * 30 + (current.day % 4) * 12
        for hour_index, hour in enumerate(HOURS):
            # 小幅确定性扰动，保留真实客流的毛刺感。
            jitter = ((day_index * 7 + hour_index * 5) % 13) - 6
            value = int(round(base * factors[hour_index] + jitter))
            if current.weekday() == 5 and hour == "10时":
                value = "—"
            rows.append([
                current.isoformat(),
                hour,
                "人民广场站",
                value,
                "AFC进站",
            ])

    with OUT.open("w", encoding="gbk", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["日期", "小时", "站点", "进站客流", "数据来源"])
        writer.writerows(rows)

    # 输出 README 用的基准：按星期 × 小时求平均，缺失 bucket 不补 0。
    import pandas as pd

    df = pd.read_csv(OUT, encoding="gbk")
    df["进站客流"] = pd.to_numeric(df["进站客流"], errors="coerce")
    df["星期"] = pd.to_datetime(df["日期"]).dt.weekday.map(
        dict(enumerate(["周一", "周二", "周三", "周四", "周五", "周六", "周日"]))
    )
    matrix = (
        df.groupby(["星期", "小时"], as_index=False)["进站客流"]
        .mean()
        .pivot(index="星期", columns="小时", values="进站客流")
        .reindex(["周一", "周二", "周三", "周四", "周五", "周六", "周日"])
        .reindex(columns=HOURS)
    )
    print("行数:", len(df), "缺失:", int(df["进站客流"].isna().sum()))
    print("工作日峰值:", matrix.loc["周三"].idxmax(), round(matrix.loc["周三"].max(), 1))
    print("周六峰值:", matrix.loc["周六"].idxmax(), round(matrix.loc["周六"].max(), 1))
    print("周日峰值:", matrix.loc["周日"].idxmax(), round(matrix.loc["周日"].max(), 1))
    print("矩阵最大值:", round(matrix.max().max(), 1))
    print("周六 10时（空 bucket）:", matrix.loc["周六", "10时"])


if __name__ == "__main__":
    main()
