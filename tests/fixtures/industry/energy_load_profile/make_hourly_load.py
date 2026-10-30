"""生成能源/电力日负荷曲线用例数据（GBK CSV，小时采集粒度）。

场景：某园区变压器 2026-09-01 ~ 2026-09-07 的 168 条小时负荷记录。
负荷有明显早高峰、午间平台、晚间高峰和凌晨低谷；多日按小时对齐、峰谷
区间识别由生成代码完成，脚本输出基准数字供 README / 测试使用。
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

OUT = Path(__file__).with_name("hourly_load.csv")
START = datetime(2026, 9, 1, 0, 0, 0)


def _hour_load(day_index: int, hour: int, rng: random.Random) -> int:
    weekend = (START + timedelta(days=day_index)).weekday() >= 5
    # 凌晨低谷 280~330，早高峰 8-9，午间平台 10-16，晚间高峰 18-20
    base = 300 + 35 * math.sin((hour - 3) / 24 * 2 * math.pi)
    if 8 <= hour <= 9:
        base += 180
    elif 10 <= hour <= 16:
        base += 320
    elif 17 <= hour <= 20:
        base += 470
    elif 21 <= hour <= 22:
        base += 180
    if weekend:
        base *= 0.90
    return max(120, int(round(base + rng.uniform(-22, 22))))


def build_rows() -> list[dict[str, object]]:
    rng = random.Random(20260907)
    rows: list[dict[str, object]] = []
    for day_index in range(7):
        day = START + timedelta(days=day_index)
        for hour in range(24):
            stamp = day + timedelta(hours=hour)
            load = _hour_load(day_index, hour, rng)
            temperature = round(25.5 + 4.5 * math.sin((hour - 8) / 24 * 2 * math.pi) + rng.uniform(-0.8, 0.8), 1)
            rows.append(
                {
                    "采集时间": stamp.strftime("%Y-%m-%d %H:%M:%S"),
                    "有功负荷": load,
                    "温度": temperature,
                }
            )
    return rows


def main() -> None:
    df = pd.DataFrame(build_rows())
    df.to_csv(OUT, index=False, encoding="gbk")
    work = df.copy()
    work["采集时间"] = pd.to_datetime(work["采集时间"])
    work["小时"] = work["采集时间"].dt.hour
    work["日期"] = work["采集时间"].dt.strftime("%Y-%m-%d")
    avg = work.groupby("小时")["有功负荷"].mean()
    print(f"rows={len(df)} days={work['日期'].nunique()} total_load={int(work['有功负荷'].sum())}")
    print(f"avg_load={work['有功负荷'].mean():.2f} peak_hour={int(avg.idxmax())} peak_avg={avg.max():.2f}")
    print(f"valley_hour={int(avg.idxmin())} valley_avg={avg.min():.2f}")
    for day, group in work.groupby("日期"):
        print(
            f"  {day}: max={int(group['有功负荷'].max())} "
            f"min={int(group['有功负荷'].min())} avg={group['有功负荷'].mean():.2f}"
        )


if __name__ == "__main__":
    main()
