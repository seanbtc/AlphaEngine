"""链上规则测试：RSI/百分位/Goldilocks/regime 状态机/分数。"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_ALPHA_ROOT = _Path(__file__).resolve().parents[1]
if str(_ALPHA_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ALPHA_ROOT))

import numpy as np
import pandas as pd
import pytest

from tools.alpha_onchain import rules


def test_rsi_bounds_and_nan():
    values = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0, 4.0, 3.0, 2.0, 1.0, 2.0, 3.0, 4.0])
    result = rules.rsi(values, window=3)
    assert result.iloc[:3].isna().all()
    valid = result.dropna()
    assert (valid >= 0).all() and (valid <= 100).all()
    all_nan = rules.rsi(pd.Series([np.nan, np.nan, np.nan]), window=2)
    assert all_nan.isna().all()


def test_rolling_percentile_is_causal():
    values = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    pct = rules.rolling_percentile(values, window=3, min_periods=1)
    # 第 3 个值 3 在 [1,2,3] 中百分位 = 1.0
    assert pct.iloc[2] == 1.0
    # 修改未来值不应改变过去
    changed = values.copy()
    changed.iloc[4] = 100.0
    changed_pct = rules.rolling_percentile(changed, window=3, min_periods=1)
    assert changed_pct.iloc[2] == pct.iloc[2]


def test_goldilocks_boundaries():
    cfg = rules.RuleConfig(goldilocks_profit_rsi_low=52, goldilocks_profit_rsi_high=65,
                           goldilocks_sth_dev_max=0.04)
    frame = pd.DataFrame({
        "profit_rsi30": [51.9, 52.0, 65.0, 65.1, 60.0, 60.0],
        "sth_sopr_dev30": [0.01, 0.01, 0.04, 0.01, 0.041, 0.04],
    })
    mask = rules.goldilocks_mask(frame, cfg)
    assert mask.tolist() == [False, True, True, False, False, True]


def test_score_renormalizes_missing_components():
    cfg = rules.RuleConfig(score_weights={"mvrv": 0.5, "nupl": 0.5})
    row = {"mvrv_pct": 1.0, "nupl_pct": np.nan}
    assert rules.score_row(row, cfg) == 1.0
    assert np.isnan(rules.score_row({}, cfg))


def test_long_exposure_bands():
    cfg = rules.RuleConfig(cheap=0.25, expensive=0.75,
                           long_exposure_cheap=1.0, long_exposure_mid=0.5,
                           long_exposure_expensive=0.0)
    assert rules.long_exposure(0.25, cfg) == 1.0
    assert rules.long_exposure(0.5, cfg) == 0.5
    assert rules.long_exposure(0.75, cfg) == 0.0
    assert rules.long_exposure(None, cfg) == 0.0


def test_regime_priority_and_hysteresis():
    cfg = rules.RuleConfig(regime_confirm_days=2)
    raw = pd.Series(["CAPITULATION", "CAPITULATION", "NEUTRAL", "NEUTRAL",
                     "EUPHORIA", "EUPHORIA", "GOLDILOCKS", "GOLDILOCKS"])
    regime = rules.apply_regime_hysteresis(raw, cfg)
    # 首日 NEUTRAL；连续 2 日 CAPITULATION 后在第 2 日切换
    assert regime.tolist()[:3] == ["NEUTRAL", "CAPITULATION", "CAPITULATION"]
    assert regime.iloc[-1] == "GOLDILOCKS"


def test_raw_regime_priority():
    cfg = rules.RuleConfig()
    assert rules.raw_regime_row({"mvrv_z": -0.1, "nupl": 0.5}, cfg) == "CAPITULATION"
    assert rules.raw_regime_row({"mvrv_z": 8, "nupl": 0.5}, cfg) == "EUPHORIA"
    assert rules.raw_regime_row({"goldilocks": True, "nupl": 0.2}, cfg) == "GOLDILOCKS"
    assert rules.raw_regime_row({"nupl": 0.2}, cfg) == "NEUTRAL"


def test_raw_regime_prefers_percentile_scale():
    cfg = rules.RuleConfig()
    assert rules.raw_regime_row(
        {"mvrv_pct": 0.99, "nupl_pct": 0.5, "mvrv_z": 0.5}, cfg) == "EUPHORIA"
    assert rules.raw_regime_row(
        {"mvrv_pct": 0.5, "nupl_pct": 0.5, "mvrv_z": 8}, cfg) == "NEUTRAL"
    assert rules.raw_regime_row(
        {"mvrv_pct": 0.01, "nupl_pct": 0.5, "mvrv_z": 1}, cfg) == "CAPITULATION"


def test_short_signal_requires_euphoria_and_trend():
    cfg = rules.RuleConfig(short_require_below_200dma=True)
    row = {"regime": "EUPHORIA"}
    assert rules.short_signal(row, cfg, price=90, sma200=100, sma200_slope=-1) < 0
    assert rules.short_signal(row, cfg, price=110, sma200=100, sma200_slope=-1) == 0
    assert rules.short_signal(row, cfg, price=90, sma200=100, sma200_slope=1) == 0
    assert rules.short_signal({"regime": "NEUTRAL"}, cfg, price=90, sma200=100, sma200_slope=-1) == 0


def test_format_state_handles_missing():
    text = rules.format_state({"date": "2024-01-01", "regime": "NEUTRAL"})
    assert "2024-01-01" in text
    assert "NEUTRAL" in text
    assert "Goldilocks 否" in text
