"""Statistics shared across studies. All functions are pure and offline."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
import polars as pl
from scipy.optimize import least_squares


# ---------------------------------------------------------------- liquidity
def amihud(returns: pl.Series, value_traded: pl.Series, scale: float = 1e9) -> float:
    """Amihud illiquidity: mean(|r| / value) * scale. Zero-value days are dropped."""
    df = pl.DataFrame({"r": returns, "v": value_traded}).filter(pl.col("v") > 0)
    if df.height == 0:
        return float("nan")
    return float((df["r"].abs() / df["v"]).mean() * scale)


def corwin_schultz_spread(high: np.ndarray, low: np.ndarray) -> np.ndarray:
    """Corwin-Schultz (2012) high-low bid-ask spread estimator; negatives set to 0."""
    high, low = np.asarray(high, float), np.asarray(low, float)
    hl = np.log(high / low) ** 2
    beta = hl[1:] + hl[:-1]
    h2 = np.maximum(high[1:], high[:-1])
    l2 = np.minimum(low[1:], low[:-1])
    gamma = np.log(h2 / l2) ** 2
    k = 3 - 2 * np.sqrt(2)
    alpha = (np.sqrt(2 * beta) - np.sqrt(beta)) / k - np.sqrt(gamma / k)
    s = 2 * (np.exp(alpha) - 1) / (1 + np.exp(alpha))
    return np.clip(s, 0, None)


# ---------------------------------------------------------------- event study
def event_study(
    returns: pl.DataFrame,
    events: pl.DataFrame,
    window: tuple[int, int] = (-5, 20),
) -> pl.DataFrame:
    """Market-adjusted event study.

    returns: columns [date, id, ret, bench_ret] on trading days.
    events:  columns [id, event_date, group] (group optional).
    Returns long frame [id, group, t, ar, car] where t is trading-day offset.
    """
    lo, hi = window
    r = returns.sort(["id", "date"]).with_columns(
        (pl.col("ret") - pl.col("bench_ret")).alias("ar"),
        pl.int_range(pl.len()).over("id").alias("_i"),
    )
    ev = events if "group" in events.columns else events.with_columns(pl.lit("all").alias("group"))
    anchor = (
        ev.join(r.select(["id", "date", "_i"]), on="id")
        .filter(pl.col("date") >= pl.col("event_date"))
        .group_by(["id", "event_date", "group"])
        .agg(pl.col("_i").min().alias("_i0"))
    )
    out = (
        anchor.join(r.select(["id", "_i", "ar"]), on="id")
        .with_columns((pl.col("_i") - pl.col("_i0")).alias("t"))
        .filter(pl.col("t").is_between(lo, hi))
        .sort(["id", "event_date", "t"])
        .with_columns(pl.col("ar").cum_sum().over(["id", "event_date"]).alias("car"))
        .select(["id", "event_date", "group", "t", "ar", "car"])
    )
    return out


def mean_car_path(es: pl.DataFrame) -> pl.DataFrame:
    """Average CAR by group and t with a simple cross-sectional t-stat."""
    return (
        es.group_by(["group", "t"])
        .agg(
            pl.col("car").mean().alias("car_mean"),
            pl.col("car").std().alias("car_sd"),
            pl.len().alias("n"),
        )
        .with_columns((pl.col("car_mean") / (pl.col("car_sd") / pl.col("n").sqrt())).alias("t_stat"))
        .sort(["group", "t"])
    )


# ---------------------------------------------------------------- curves
def nelson_siegel(tau: np.ndarray, b0: float, b1: float, b2: float, lam: float) -> np.ndarray:
    tau = np.asarray(tau, float)
    x = tau / lam
    f1 = (1 - np.exp(-x)) / x
    f2 = f1 - np.exp(-x)
    return b0 + b1 * f1 + b2 * f2


def nelson_siegel_fit(tenors: np.ndarray, yields: np.ndarray, lam0: float = 1.5) -> dict:
    """Fit NS to one curve. Returns b0 (level), b1 (slope), b2 (curvature), lam, rmse."""
    tenors, yields = np.asarray(tenors, float), np.asarray(yields, float)

    def resid(p):
        return nelson_siegel(tenors, *p) - yields

    p0 = [yields[-1], yields[0] - yields[-1], 0.0, lam0]
    res = least_squares(resid, p0, bounds=([-np.inf, -np.inf, -np.inf, 0.05], [np.inf, np.inf, np.inf, 30]))
    rmse = float(np.sqrt(np.mean(res.fun**2)))
    b0, b1, b2, lam = res.x
    return {"b0": b0, "b1": b1, "b2": b2, "lam": lam, "rmse": rmse}


# ---------------------------------------------------------------- inference
def bootstrap_ci(
    x: np.ndarray,
    stat: Callable[[np.ndarray], float] = np.mean,
    n: int = 5000,
    alpha: float = 0.05,
    seed: int = 7,
) -> tuple[float, float, float]:
    """Percentile bootstrap. Returns (point, lo, hi)."""
    x = np.asarray(x, float)
    x = x[~np.isnan(x)]
    rng = np.random.default_rng(seed)
    boots = np.array([stat(rng.choice(x, size=x.size, replace=True)) for _ in range(n)])
    return float(stat(x)), float(np.quantile(boots, alpha / 2)), float(np.quantile(boots, 1 - alpha / 2))


def zscore(s: pl.Series) -> pl.Series:
    return (s - s.mean()) / s.std()
