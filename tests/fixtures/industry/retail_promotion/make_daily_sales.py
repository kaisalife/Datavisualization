"""生成零售促销期日销售用例数据（GBK CSV，业务系统导出风格）。

场景：2026-05-01 ~ 2026-06-30 的日销售，包含 618 预热（6/1-6/3）与爆发
（6/16-6/18）两个促销窗口。数据故意保留周末抬升、轻微趋势和噪声，聚合与
促销区间识别由生成代码完成；脚本输出基准数字供 README / 测试使用。
"""
from __future__ import annotations

import math
import random
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

OUT = Path(__file__).with_name("daily_sales.csv")

PREHEAT = (date(2026, 6, 1), date(2026, 6, 3))
CLIMAX = (date(2026, 6, 16), date(2026, 6, 18))


def _in_range(day: date, start: date, end: date) -> bool:
    return start <= day <= end


def build_rows() -> list[dict[str, object]]:
    rng = random.Random(20260618)
    rows: list[dict[str, object]] = []
    start = date(2026, 5, 1)
    for offset in range(61):
        day = start + timedelta(days=offset)
        weekend = day.weekday() >= 5
        base = 11800 + 900 * math.sin(offset / 6.0) + (2200 if weekend else 0) + offset * 18
        if _in_range(day, *PREHEAT):
            factor = 1.28
        elif _in_range(day, *CLIMAX):
            factor = 1.65
        else:
            factor = 1.0
        sales = max(1000, int(round(base * factor + rng.uniform(-450, 450))))
        aov = 320 + (60 if weekend else 0)
        orders = max(1, int(round(sales / aov + rng.uniform(-4, 4))))
        rows.append(
            {
                "日期": day.isoformat(),
                "销售额": sales,
                "订单数": orders,
                "促销标记": 1 if (factor > 1.0) else 0,
            }
        )
    return rows


def main() -> None:
    df = pd.DataFrame(build_rows())
    df.to_csv(OUT, index=False, encoding="gbk")
    promo = df[df["促销标记"] == 1]
    normal = df[df["促销标记"] == 0]
    peak = df.loc[df["销售额"].idxmax()]
    print(f"rows={len(df)} total_sales={int(df['销售额'].sum())} total_orders={int(df['订单数'].sum())}")
    print(f"promo_days={len(promo)} normal_avg={normal['销售额'].mean():.2f}")
    print(f"preheat_avg={df[df['日期'].between(PREHEAT[0].isoformat(), PREHEAT[1].isoformat())]['销售额'].mean():.2f}")
    print(f"climax_avg={df[df['日期'].between(CLIMAX[0].isoformat(), CLIMAX[1].isoformat())]['销售额'].mean():.2f}")
    print(f"peak={peak['日期']} peak_sales={int(peak['销售额'])}")


if __name__ == "__main__":
    main()
