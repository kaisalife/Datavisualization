"""生成金融组合净值用例数据（GBK CSV，日频净值）。

场景：2026-01-02 起 130 个交易日的 4 类资产净值（沪深300 / 中证500 / 债券 /
黄金）及等权组合净值。数据刻意包含一段权益回撤，收益分布、最大回撤、
相关性矩阵由生成代码计算，脚本输出基准供 README / 测试使用。
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from pathlib import Path

OUT = Path(__file__).with_name("portfolio_nav.csv")
N_DAYS = 130
ASSETS = ["沪深300", "中证500", "债券", "黄金"]
MEANS = np.array([0.00045, 0.00055, 0.00015, 0.00030])
VOLS = np.array([0.0120, 0.0150, 0.0020, 0.0090])
CORR = np.array(
    [
        [1.00, 0.82, -0.10, 0.15],
        [0.82, 1.00, -0.05, 0.10],
        [-0.10, -0.05, 1.00, 0.05],
        [0.15, 0.10, 0.05, 1.00],
    ]
)


def build_nav() -> pd.DataFrame:
    rng = np.random.default_rng(20261030)
    cov = CORR * np.outer(VOLS, VOLS)
    returns = rng.multivariate_normal(MEANS, cov, N_DAYS)
    # 2026-03 中旬一段权益回撤，债券/黄金相对抗跌
    returns[55:66, 0] -= 0.012
    returns[55:66, 1] -= 0.015
    returns[55:66, 2] -= 0.002
    returns[55:66, 3] += 0.003

    nav = np.cumprod(1.0 + returns, axis=0)
    portfolio_returns = returns.mean(axis=1)
    portfolio_nav = np.cumprod(1.0 + portfolio_returns)
    dates = pd.bdate_range("2026-01-02", periods=N_DAYS)
    frame = pd.DataFrame(nav, columns=ASSETS)
    frame.insert(0, "日期", dates.strftime("%Y-%m-%d"))
    frame["等权组合"] = portfolio_nav
    for col in ASSETS + ["等权组合"]:
        frame[col] = frame[col].round(4)
    return frame


def main() -> None:
    df = build_nav()
    df.to_csv(OUT, index=False, encoding="gbk")
    returns = df[ASSETS].pct_change().dropna()
    portfolio_returns = df["等权组合"].pct_change().dropna()
    print(f"rows={len(df)} assets={len(ASSETS)}")
    for col in ASSETS + ["等权组合"]:
        series = df[col]
        peak = series.cummax()
        drawdown = series / peak - 1.0
        print(
            f"  {col}: final={series.iloc[-1]:.4f} "
            f"total_return={(series.iloc[-1] - 1) * 100:.2f}% "
            f"max_drawdown={drawdown.min() * 100:.2f}%"
        )
    print(f"portfolio_hist_mean={portfolio_returns.mean() * 100:.4f}%")
    print("corr:")
    print(returns.corr().round(4).to_string())


if __name__ == "__main__":
    main()
