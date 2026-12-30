"""日频回测：H-OC1/H-OC2/H-OC3 + Alpha 三线 v2（研究近似）。

口径
----
- 信号在 **D 日收盘** 计算，**D+1** 才生效（``signal.shift(1)``）；收益用收盘到收盘。
- 多头/风险预算按 BTC 计价；三线近似用 BTC 数量权益，含手续费，不含资金费/强平
  （报告里显式标注）。
- 所有结果都是研究口径，不构成实盘参数。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import numpy as np
import pandas as pd

from . import rules

TRADING_DAYS = 365.25


@dataclass
class BacktestResult:
    name: str
    equity: pd.Series
    position: pd.Series
    strategy_returns: pd.Series
    metrics: dict
    notes: str = ""


def _safe_series(series: pd.Series | None, index: pd.Index, default=0.0) -> pd.Series:
    if series is None:
        return pd.Series(default, index=index, dtype="float64")
    return pd.to_numeric(series.reindex(index), errors="coerce").fillna(default)


def _max_drawdown(equity: pd.Series) -> float:
    if equity.empty:
        return 0.0
    peak = equity.cummax()
    drawdown = equity / peak - 1.0
    return float(drawdown.min()) if len(drawdown) else 0.0


def _metrics(equity: pd.Series, strategy_returns: pd.Series,
             position: pd.Series, fee_bps: float) -> dict:
    equity = equity.dropna()
    returns = strategy_returns.reindex(equity.index).fillna(0.0)
    if len(equity) < 2:
        return {"days": int(len(equity)), "final_equity": None}
    days = max(1.0, (equity.index[-1] - equity.index[0]).days)
    final = float(equity.iloc[-1])
    total_return = final / float(equity.iloc[0]) - 1.0 if equity.iloc[0] else np.nan
    cagr = (final ** (TRADING_DAYS / days) - 1.0) if final > 0 else -1.0
    vol = float(returns.std(ddof=0))
    sharpe = float(returns.mean() / vol * np.sqrt(TRADING_DAYS)) if vol > 0 else np.nan
    downside = returns[returns < 0]
    downside_vol = float(downside.std(ddof=0)) if len(downside) > 1 else np.nan
    sortino = (float(returns.mean() / downside_vol * np.sqrt(TRADING_DAYS))
               if downside_vol and np.isfinite(downside_vol) and downside_vol > 0 else np.nan)
    max_dd = _max_drawdown(equity)
    calmar = float(cagr / abs(max_dd)) if max_dd < 0 else np.nan
    active = position.reindex(equity.index).fillna(0.0)
    exposure = float(active.abs().mean())
    turnover = float(active.diff().abs().fillna(active.abs()).sum())
    changes = active.diff().fillna(active)
    trades = int(((changes.abs() > 1e-9) & (active.abs() > 1e-9)).sum())
    hit = float((returns[active.shift(1).abs() > 1e-9] > 0).mean()) if len(returns) else np.nan
    rolling_30 = equity.pct_change(30)
    rolling_90 = equity.pct_change(90)
    return {
        "days": int(len(equity)),
        "start": str(equity.index[0].date()),
        "end": str(equity.index[-1].date()),
        "final_equity": final,
        "total_return_pct": total_return * 100.0,
        "cagr_pct": cagr * 100.0,
        "max_drawdown_pct": max_dd * 100.0,
        "sharpe": sharpe,
        "sortino": sortino,
        "calmar": calmar,
        "exposure": exposure,
        "turnover": turnover,
        "trades": trades,
        "hit_rate": hit,
        "worst_30d_pct": float(rolling_30.min() * 100.0) if rolling_30.notna().any() else np.nan,
        "worst_90d_pct": float(rolling_90.min() * 100.0) if rolling_90.notna().any() else np.nan,
        "fee_bps": fee_bps,
    }


def yearly_returns(equity: pd.Series) -> pd.Series:
    if equity.empty:
        return pd.Series(dtype=float)
    yearly = equity.resample("YE").last().dropna()
    if yearly.empty:
        return pd.Series(dtype=float)
    out: dict[int, float] = {}
    base = float(equity.iloc[0])
    for stamp, value in yearly.items():
        if base and np.isfinite(base):
            out[int(stamp.year)] = float(value / base - 1.0)
        base = float(value)
    return pd.Series(out, dtype=float)


def simulate_position(
    price: pd.Series,
    position: pd.Series,
    *,
    name: str,
    fee_bps: float = 10.0,
    lag: int = 1,
    notes: str = "",
    floor_zero: bool = True,
) -> BacktestResult:
    """通用：给定目标仓位（BTC 计价，1=满仓多头），按日收益模拟。"""
    price = pd.to_numeric(price, errors="coerce").dropna().sort_index()
    if price.empty:
        raise ValueError("价格为空")
    pos = _safe_series(position, price.index)
    returns = price.pct_change().fillna(0.0)
    effective = pos.shift(lag).fillna(0.0)
    turnover = effective.diff().abs().fillna(effective.abs())
    strategy_returns = effective * returns - turnover * (fee_bps / 10000.0)
    equity = (1.0 + strategy_returns).cumprod()
    liquidated = bool((equity <= 0).any())
    if floor_zero and liquidated:
        first = int(np.argmax(equity.to_numpy() <= 0))
        equity.iloc[first:] = 0.0
        strategy_returns.iloc[first:] = 0.0
        effective.iloc[first:] = 0.0
    return BacktestResult(
        name=name,
        equity=equity,
        position=effective,
        strategy_returns=strategy_returns,
        metrics={**_metrics(equity, strategy_returns, effective, fee_bps),
                 "liquidated": liquidated},
        notes=notes,
    )


def simulate_short_with_stop(
    price: pd.Series,
    short_signal: pd.Series,
    *,
    name: str,
    stop_loss: float = 0.15,
    fee_bps: float = 10.0,
    lag: int = 1,
    notes: str = "",
) -> BacktestResult:
    """空头：signal 为负仓位（如 -0.25）；从入场价反向波动超过 stop_loss 时平仓。"""
    price = pd.to_numeric(price, errors="coerce").dropna().sort_index()
    raw = _safe_series(short_signal, price.index, 0.0).clip(upper=0.0)
    position = pd.Series(0.0, index=price.index)
    entry_price: float | None = None
    for index, value in raw.items():
        current = float(value)
        if current < 0:
            if entry_price is None:
                entry_price = float(price.loc[index])
            elif (float(price.loc[index]) / entry_price - 1.0) >= stop_loss:
                current = 0.0
                entry_price = None
        else:
            entry_price = None
        position.loc[index] = current
    result = simulate_position(price, position, name=name, fee_bps=fee_bps, lag=lag, notes=notes)
    result.notes = (notes + "；空头含 15% 反向波动止损（日收盘近似）").strip("；")
    return result


def simulate_three_line(
    price: pd.Series,
    l_target: pd.Series,
    h_target: pd.Series,
    t_target: pd.Series,
    *,
    name: str = "Alpha 三线 v2",
    fee_bps: float = 10.0,
    lag: int = 1,
) -> BacktestResult:
    """三线近似：现货 1 BTC + L 多 / H/T 空（BTC 计价），每日再平衡。

    权益（BTC）= 1 + 累计( L×ret - H×ret - T×ret ) - 手续费。
    不含资金费/强平/基差；用于相对比较，不用于实盘参数。
    """
    price = pd.to_numeric(price, errors="coerce").dropna().sort_index()
    if price.empty:
        raise ValueError("价格为空")
    l = _safe_series(l_target, price.index).clip(lower=0.0)
    h = _safe_series(h_target, price.index).clip(lower=0.0)
    t = _safe_series(t_target, price.index).clip(lower=0.0)
    l_eff = l.shift(lag).fillna(0.0)
    h_eff = h.shift(lag).fillna(0.0)
    t_eff = t.shift(lag).fillna(0.0)
    returns = price.pct_change().fillna(0.0)
    pnl = (l_eff - h_eff - t_eff) * returns
    turnover = (l.diff().abs().fillna(l.abs())
                + h.diff().abs().fillna(h.abs())
                + t.diff().abs().fillna(t.abs()))
    fees = turnover * (fee_bps / 10000.0)
    equity = 1.0 + (pnl - fees).cumsum()
    net_returns = pnl - fees
    liquidated = bool((equity <= 0).any())
    if liquidated:
        first = int(np.argmax(equity.to_numpy() <= 0))
        equity.iloc[first:] = 0.0
        net_returns.iloc[first:] = 0.0
    result = BacktestResult(
        name=name,
        equity=equity,
        position=l_eff - h_eff - t_eff,
        strategy_returns=net_returns,
        metrics=_metrics(equity, net_returns, l_eff - h_eff - t_eff, fee_bps),
        notes="BTC 计价近似；现货 1 BTC 不动，L/H/T 按日目标再平衡；不含资金费/强平/基差",
    )
    result.metrics["liquidated"] = liquidated
    result.metrics["max_gross_short"] = float((h + t).max())
    return result


def signals_from_dataset(df: pd.DataFrame, cfg: rules.RuleConfig) -> pd.DataFrame:
    """把数据集转成回测信号（不含未来数据）。"""
    out = pd.DataFrame(index=df.index)
    out["price"] = pd.to_numeric(df.get("price"), errors="coerce")
    out["score"] = pd.to_numeric(df.get("onchain_score"), errors="coerce")
    if "regime" in df.columns:
        out["regime"] = df["regime"].astype(str)
    else:
        out["regime"] = "NEUTRAL"
    if "goldilocks" in df.columns:
        out["goldilocks"] = df["goldilocks"].fillna(False).astype(bool)
    else:
        out["goldilocks"] = False
    out["long_exposure"] = out["score"].apply(lambda value: rules.long_exposure(value, cfg))
    out["long_goldilocks"] = out["goldilocks"].astype(float)
    # 空头：近期出现过 EUPHORIA/高分（60 日窗口）+ 价格<200DMA + 200DMA 下行；固定 0.25X
    # 不能要求“当前 regime 仍是 EUPHORIA”——顶部跌破 200DMA 时 regime 往往已切走。
    price = out["price"]
    sma200 = pd.to_numeric(df.get("sma200"), errors="coerce") if "sma200" in df.columns else pd.Series(np.nan, index=df.index)
    slope = pd.to_numeric(df.get("sma200_slope_30d"), errors="coerce") if "sma200_slope_30d" in df.columns else pd.Series(np.nan, index=df.index)
    euphoria_now = (out["regime"] == "EUPHORIA") | (out["score"] >= cfg.expensive)
    euphoria_recent = euphoria_now.rolling(60, min_periods=1).max().fillna(0).astype(bool)
    short_condition = (
        euphoria_recent
        & (price < sma200)
        & (slope < 0)
    )
    out["short_signal"] = np.where(short_condition, -abs(cfg.short_size), 0.0)
    # 三线 v2 目标
    out["l_target"] = np.where(
        out["regime"].isin(["CAPITULATION", "GOLDILOCKS"]) | (out["score"] <= cfg.cheap),
        1.0, 0.0,
    )
    short_target = np.where(short_condition, abs(cfg.short_size), 0.0)
    out["h_target"] = short_target
    out["t_target"] = short_target
    # 总空上限
    total_short = out["h_target"] + out["t_target"]
    scale = np.where(total_short > cfg.short_max_total,
                     cfg.short_max_total / total_short.replace(0, np.nan), 1.0)
    out["h_target"] = out["h_target"] * scale
    out["t_target"] = out["t_target"] * scale
    return out


def _btc_hold(price: pd.Series, name: str = "BTC 本位持有") -> BacktestResult:
    """1 BTC 不动（BTC 计价基准）；用于三线策略对比。"""
    equity = pd.Series(1.0, index=price.index)
    zero = pd.Series(0.0, index=price.index)
    metrics = _metrics(equity, zero, zero, 0.0)
    return BacktestResult(
        name=name,
        equity=equity,
        position=zero,
        strategy_returns=zero,
        metrics=metrics,
        notes="1 BTC 持有不动；三线策略的基准（不是 USD 收益）",
    )


def run_all(df: pd.DataFrame, cfg: rules.RuleConfig | None = None,
            *, fee_bps: float = 10.0) -> dict[str, BacktestResult]:
    """跑 H-OC1/2/3 + 三线 v2 + 基准（USD 与 BTC 两套口径）。"""
    cfg = cfg or rules.RuleConfig()
    signals = signals_from_dataset(df, cfg)
    price = signals["price"].dropna()
    results: dict[str, BacktestResult] = {}

    # USD 口径基准（买入持有 BTC 的 USD 价值）
    bench = simulate_position(price, pd.Series(1.0, index=price.index),
                              name="Buy & Hold（USD）", fee_bps=0.0, notes="买入持有，不计费用")
    results["buy_hold"] = bench
    # BTC 口径基准（1 BTC 数量不动）
    results["btc_hold"] = _btc_hold(price)

    # H-OC1 Goldilocks 多头
    results["h_oc1_goldilocks"] = simulate_position(
        price, signals["long_goldilocks"], name="H-OC1 Goldilocks 多头",
        fee_bps=fee_bps, notes="Goldilocks=True 满仓多头；条件失效退出；D+1 生效",
    )
    # H-OC2 链上风险预算
    results["h_oc2_risk_budget"] = simulate_position(
        price, signals["long_exposure"], name="H-OC2 链上风险预算",
        fee_bps=fee_bps, notes="score≤0.25 满仓 / 0.25-0.75 半仓 / ≥0.75 空仓；D+1",
    )
    # H-OC3 极端贪婪空头（只做空，独立）
    results["h_oc3_euphoria_short"] = simulate_short_with_stop(
        price, signals["short_signal"], name="H-OC3 极端贪婪空头",
        stop_loss=cfg.short_stop, fee_bps=fee_bps,
        notes="EUPHORIA + close<200DMA + 200DMA 下行；0.25X 空；15% 止损",
    )
    # 三线 v2
    results["three_line_v2"] = simulate_three_line(
        price, signals["l_target"], signals["h_target"], signals["t_target"],
        name="Alpha 三线 v2（研究近似）", fee_bps=fee_bps,
    )
    # 仅 L（对照）
    results["only_l"] = simulate_three_line(
        price, signals["l_target"],
        pd.Series(0.0, index=price.index), pd.Series(0.0, index=price.index),
        name="仅 L（对照）", fee_bps=fee_bps,
    )
    # 现行三线（单分数阈值 0.30/0.60/0.70）近似
    score = signals["score"].reindex(price.index)
    l_current = pd.Series(np.where(score <= 0.30, 1.0, 0.0), index=price.index)
    short_current = pd.Series(np.where(score >= 0.70, 0.25, 0.0), index=price.index)
    results["three_line_current"] = simulate_three_line(
        price, l_current, short_current, short_current,
        name="现行三线（单分数阈值近似）", fee_bps=fee_bps,
    )
    return results
