"""生成 HR 薪酬分布用例数据（GBK CSV，员工明细粒度）。

场景：120 名员工的部门 / 职级 / 月薪 / 年度奖金 / 司龄明细。月薪按部门与
职级有业务差异，并刻意保留少量高低异常值；箱线图统计与异常值判断由生成
代码完成，脚本输出基准数字供 README / 测试使用。
"""
from __future__ import annotations

import random
from pathlib import Path

import pandas as pd

OUT = Path(__file__).with_name("employee_salary.csv")

BASE = {
    "研发": {"初级": 12000, "中级": 18000, "高级": 26000},
    "销售": {"初级": 9000, "中级": 14000, "高级": 21000},
    "市场": {"初级": 8500, "中级": 12500, "高级": 19000},
    "职能": {"初级": 7500, "中级": 11000, "高级": 16000},
}
HEADCOUNT = {"研发": 40, "销售": 30, "市场": 25, "职能": 25}
LEVELS = ["初级", "中级", "高级"]
OUTLIERS = {
    # 员工序号（从 0 开始）-> 月薪，刻意制造箱线图离群点
    3: 60000.0,
    8: 3000.0,
    45: 48000.0,
    52: 3500.0,
    96: 30000.0,
}


def build_rows() -> list[dict[str, object]]:
    rng = random.Random(20261029)
    rows: list[dict[str, object]] = []
    index = 0
    for dept, count in HEADCOUNT.items():
        for i in range(count):
            level = LEVELS[min(2, i * 3 // count)]
            base = BASE[dept][level]
            salary = base * (1.0 + rng.uniform(-0.10, 0.12))
            if index in OUTLIERS:
                salary = OUTLIERS[index]
            salary = int(round(max(3500.0, salary)))
            bonus_months = rng.choice([1.0, 1.5, 2.0, 2.5, 3.0])
            bonus = int(round(salary * bonus_months * rng.uniform(0.85, 1.15)))
            tenure = max(1, int(round(rng.gauss(4.5, 2.4))))
            rows.append(
                {
                    "员工编号": f"E{index + 1:04d}",
                    "部门": dept,
                    "职级": level,
                    "月薪": salary,
                    "年度奖金": bonus,
                    "司龄": tenure,
                }
            )
            index += 1
    rng.shuffle(rows)
    return rows


def main() -> None:
    df = pd.DataFrame(build_rows())
    df.to_csv(OUT, index=False, encoding="gbk")

    print(f"rows={len(df)} departments={df['部门'].nunique()} total_salary={int(df['月薪'].sum())}")
    print(f"overall_median={df['月薪'].median():.2f}")
    print("department stats:")
    for dept, group in df.groupby("部门", sort=False):
        q1, median, q3 = group["月薪"].quantile([0.25, 0.5, 0.75])
        iqr = q3 - q1
        low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        outliers = group[(group["月薪"] < low) | (group["月薪"] > high)]
        print(
            f"  {dept}: n={len(group)} q1={q1:.2f} median={median:.2f} "
            f"q3={q3:.2f} iqr={iqr:.2f} outliers={len(outliers)}"
        )


if __name__ == "__main__":
    main()
