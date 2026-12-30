"""链上规则：分数、regime、Goldilocks 与三线 v2 的纯函数。

所有函数都是 **因果** 的：只用当前行及之前的数据；regime 状态机的“上一状态”
由外部传入，调用方按时间顺序迭代。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

import numpy as np
import pandas as pd

REGIMES = ("CAPITULATION", "GOLDILOCKS", "NEUTRAL", "EUPHORIA")
_REGIME_ORDER = {"CAPITULATION": 0, "GOLDILOCKS": 1, "NEUTRAL": 2, "EUPHORIA": 3}


@dataclass(frozen=True)
class RuleConfig:
    # 百分位/RSI
    percentile_window_days: int = 1460  # 4 年滚动，避免全样本未来函数
    percentile_min_periods: int = 365
    rsi_window: int = 30
    sth_dev_window: int = 30
    nupl_vol_window: int = 30

    # 分数权重（只在可用分量上重新归一化）
    score_weights: Mapping[str, float] = field(default_factory=lambda: {
        "mvrv": 0.35,
        "nupl": 0.25,
        "profit_rsi30": 0.20,
        "sth_sopr": 0.20,
    })
    cheap: float = 0.25
    expensive: float = 0.75

    # Goldilocks（BSS 公开规则的可读代理）
    goldilocks_profit_rsi_low: float = 52.0
    goldilocks_profit_rsi_high: float = 65.0
    goldilocks_sth_dev_max: float = 0.04

    # 极端状态（优先用 4 年滚动百分位，阈值与数据尺度无关；缺失时回退原始阈值）
    capitulation_mvrv_z: float = 0.0
    capitulation_nupl: float = 0.0
    capitulation_mvrv_pct: float = 0.05
    capitulation_nupl_pct: float = 0.05
    euphoria_mvrv_z: float = 7.0
    euphoria_nupl: float = 0.75
    euphoria_mvrv_pct: float = 0.95
    euphoria_nupl_pct: float = 0.95
    capitulation_profit_pct: float = 50.0
    capitulation_sopr: float = 0.98
    euphoria_profit_pct: float = 95.0
    euphoria_sopr: float = 1.05
    regime_confirm_days: int = 2

    # 多头风险预算（H-OC2）
    long_exposure_cheap: float = 1.0
    long_exposure_mid: float = 0.5
    long_exposure_expensive: float = 0.0

    # 空头（H-OC3 / 三线 v2）
    short_size: float = 0.25
    short_stop: float = 0.15
    short_require_below_200dma: bool = True
    short_max_total: float = 0.5


def rsi(series: pd.Series, window: int = 30) -> pd.Series:
    """Wilder RSI；只用过去数据（ewm 因果）。"""
    values = pd.to_numeric(series, errors="coerce")
    delta = values.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1.0 / max(1, window), adjust=False, min_periods=window).mean()
    avg_loss = loss.ewm(alpha=1.0 / max(1, window), adjust=False, min_periods=window).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    result = 100.0 - 100.0 / (1.0 + rs)
    result = result.where(avg_loss > 0, 100.0)
    result = result.where(avg_gain > 0, 0.0)
    result = result.where(avg_gain.notna() & avg_loss.notna(), np.nan)
    return result.where(values.notna(), np.nan)


def rolling_percentile(series: pd.Series, window: int, min_periods: int) -> pd.Series:
    """当前值在最近 window 个观测中的百分位（0-1，因果）。"""
    values = pd.to_numeric(series, errors="coerce")

    def _rank_last(array: np.ndarray) -> float:
        if len(array) == 0 or np.isnan(array[-1]):
            return np.nan
        valid = array[~np.isnan(array)]
        if len(valid) == 0:
            return np.nan
        return float((valid <= array[-1]).mean())

    return values.rolling(window=window, min_periods=min_periods).apply(_rank_last, raw=True)


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def score_row(row: Mapping, cfg: RuleConfig) -> float:
    """0=最便宜，1=最贵；缺失分量按剩余权重归一化。"""
    pairs = (
        ("mvrv", _num(row.get("mvrv_pct"))),
        ("nupl", _num(row.get("nupl_pct"))),
        ("profit_rsi30", _num(row.get("profit_rsi30_pct"))),
        ("sth_sopr", _num(row.get("sth_sopr_pct"))),
    )
    total = 0.0
    weight_sum = 0.0
    for key, value in pairs:
        weight = float(cfg.score_weights.get(key, 0.0))
        if weight <= 0 or value is None:
            continue
        total += weight * value
        weight_sum += weight
    if weight_sum <= 0:
        return np.nan
    return float(total / weight_sum)


def raw_regime_row(row: Mapping, cfg: RuleConfig) -> str:
    """按优先级 CAPITULATION > EUPHORIA > GOLDILOCKS > NEUTRAL 判定。

    优先用 4 年滚动百分位（与 MVRV Z 的供应商尺度无关）；百分位缺失时回退原始阈值。
    """
    mvrv_z = _num(row.get("mvrv_z"))
    mvrv_pct = _num(row.get("mvrv_pct"))
    nupl = _num(row.get("nupl"))
    nupl_pct = _num(row.get("nupl_pct"))
    profit = _num(row.get("supply_profit_pct"))
    sopr = _num(row.get("sopr"))

    cap = (
        (mvrv_pct is not None and mvrv_pct <= cfg.capitulation_mvrv_pct)
        or (nupl_pct is not None and nupl_pct <= cfg.capitulation_nupl_pct)
        or (mvrv_pct is None and mvrv_z is not None and mvrv_z <= cfg.capitulation_mvrv_z)
        or (nupl_pct is None and nupl is not None and nupl <= cfg.capitulation_nupl)
        or (profit is not None and profit <= cfg.capitulation_profit_pct)
        or (sopr is not None and sopr < cfg.capitulation_sopr)
    )
    if cap:
        return "CAPITULATION"
    euph = (
        (mvrv_pct is not None and mvrv_pct >= cfg.euphoria_mvrv_pct)
        or (nupl_pct is not None and nupl_pct >= cfg.euphoria_nupl_pct)
        or (mvrv_pct is None and mvrv_z is not None and mvrv_z >= cfg.euphoria_mvrv_z)
        or (nupl_pct is None and nupl is not None and nupl >= cfg.euphoria_nupl)
        or (profit is not None and profit >= cfg.euphoria_profit_pct)
        or (sopr is not None and sopr >= cfg.euphoria_sopr)
    )
    if euph:
        return "EUPHORIA"
    if bool(row.get("goldilocks")):
        return "GOLDILOCKS"
    return "NEUTRAL"


def apply_regime_hysteresis(raw: pd.Series, cfg: RuleConfig) -> pd.Series:
    """连续 confirm_days 才切换 regime；首日从 NEUTRAL 开始。"""
    current = "NEUTRAL"
    candidate = "NEUTRAL"
    candidate_days = 0
    out: list[str] = []
    confirm = max(1, int(cfg.regime_confirm_days))
    for value in raw.tolist():
        target = str(value) if value in REGIMES else "NEUTRAL"
        if target == current:
            candidate = current
            candidate_days = 0
        elif target == candidate:
            candidate_days += 1
        else:
            candidate = target
            candidate_days = 1
        if candidate != current and candidate_days >= confirm:
            current = candidate
            candidate = current
            candidate_days = 0
        out.append(current)
    return pd.Series(out, index=raw.index, name="regime")


def goldilocks_mask(df: pd.DataFrame, cfg: RuleConfig) -> pd.Series:
    profit_rsi = pd.to_numeric(df.get("profit_rsi30"), errors="coerce")
    sth_dev = pd.to_numeric(df.get("sth_sopr_dev30"), errors="coerce")
    mask = (
        profit_rsi.between(cfg.goldilocks_profit_rsi_low, cfg.goldilocks_profit_rsi_high)
        & (sth_dev <= cfg.goldilocks_sth_dev_max)
    )
    return mask.fillna(False)


def long_exposure(score: float, cfg: RuleConfig) -> float:
    value = _num(score)
    if value is None:
        return 0.0
    if value <= cfg.cheap:
        return float(cfg.long_exposure_cheap)
    if value >= cfg.expensive:
        return float(cfg.long_exposure_expensive)
    return float(cfg.long_exposure_mid)


def short_signal(
    row: Mapping,
    cfg: RuleConfig,
    *,
    price: float | None = None,
    sma200: float | None = None,
    sma200_slope: float | None = None,
) -> float:
    """返回空头仓位（负值）；只在 EUPHORIA + 趋势确认时开。"""
    if str(row.get("regime")) != "EUPHORIA":
        return 0.0
    if cfg.short_require_below_200dma:
        if price is None or sma200 is None or not (price < sma200):
            return 0.0
        if sma200_slope is not None and sma200_slope >= 0:
            return 0.0
    return -abs(float(cfg.short_size))


def format_state(row: Mapping) -> str:
    """一行可读状态，供 CLI/钉钉/日志使用。"""
    def _fmt(key: str, digits: int = 4) -> str:
        value = _num(row.get(key))
        return "?" if value is None else f"{value:.{digits}g}"

    gold = "是" if bool(row.get("goldilocks")) else "否"
    return (
        f"{str(row.get('date', '?'))[:10]} | 价格 ${_fmt('price', 6)} | "
        f"MVRV {_fmt('mvrv', 4)} | MVRV-Z {_fmt('mvrv_z', 3)} | "
        f"NUPL {_fmt('nupl', 3)} | SOPR {_fmt('sopr', 4)} | "
        f"STH-SOPR {_fmt('sth_sopr', 4)} | 盈利供应 {_fmt('supply_profit_pct', 4)}% | "
        f"分数 {_fmt('onchain_score', 3)} | {row.get('regime', '?')} | Goldilocks {gold}"
    )
