"""回测引擎测试：滞后、费用、回撤、三线近似、输出。"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_ALPHA_ROOT = _Path(__file__).resolve().parents[1]
if str(_ALPHA_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ALPHA_ROOT))

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from tools.alpha_onchain import backtest, dataset, report, rules


def _price(values) -> pd.Series:
    index = pd.date_range("2024-01-01", periods=len(values), freq="D")
    return pd.Series(values, index=index, dtype="float64")


def test_simulate_position_lag_and_return():
    price = _price([100, 110, 121, 133.1])
    signal = pd.Series(1.0, index=price.index)
    result = backtest.simulate_position(price, signal, name="t", fee_bps=0)
    # 信号 D 收盘 → D+1 生效；第一天不持仓
    assert result.position.tolist() == [0.0, 1.0, 1.0, 1.0]
    assert result.metrics["total_return_pct"] == pytest.approx(33.1, abs=1e-6)


def test_simulate_position_fee():
    price = _price([100, 110, 121])
    signal = pd.Series(1.0, index=price.index)
    result = backtest.simulate_position(price, signal, name="t", fee_bps=10)
    # 第 2 天开仓，turnover=1 → 10bps 费
    assert result.metrics["total_return_pct"] < 21.0
    assert result.metrics["turnover"] == 1.0


def test_simulate_position_liquidation_floor():
    price = _price([100, 50, 20, 10])
    signal = pd.Series(2.0, index=price.index)  # 2x 杠杆
    result = backtest.simulate_position(price, signal, name="t", fee_bps=0)
    assert result.metrics["liquidated"] is True
    assert result.equity.iloc[-1] == 0.0
    assert result.metrics["max_drawdown_pct"] == -100.0


def test_simulate_short_with_stop():
    price = _price([100, 100, 120, 130, 110])
    signal = pd.Series(-0.25, index=price.index)
    result = backtest.simulate_short_with_stop(
        price, signal, name="short", stop_loss=0.15, fee_bps=0)
    # 第 3 天价格从 100 涨到 120（+20%），超过 15% → 平仓
    assert result.position.iloc[3] == 0.0
    assert result.metrics["total_return_pct"] > -10.0


def test_simulate_three_line_additive_and_liquidation():
    price = _price([100, 110, 121])
    l = pd.Series(1.0, index=price.index)
    zero = pd.Series(0.0, index=price.index)
    result = backtest.simulate_three_line(price, l, zero, zero, fee_bps=0)
    assert result.metrics["final_equity"] == pytest.approx(1.2, abs=1e-9)

    crash = _price([100, 40, 10])
    crash_l = pd.Series(1.0, index=crash.index)
    crash_zero = pd.Series(0.0, index=crash.index)
    crashed = backtest.simulate_three_line(crash, crash_l, crash_zero, crash_zero, fee_bps=0)
    assert crashed.metrics["liquidated"] is True
    assert crashed.metrics["final_equity"] == 0.0


def test_signals_and_run_all_smoke():
    index = pd.date_range("2018-01-01", periods=1800, freq="D")
    rng = np.random.default_rng(3)
    price = pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0002, 0.02, len(index)))), index=index)
    frame = pd.DataFrame({
        "price": price,
        "mvrv": 1.0 + price / price.rolling(200, min_periods=20).mean() - 1.0,
        "mvrv_z": (price / price.rolling(200, min_periods=20).mean() - 1.0) * 4,
        "nupl": (price / price.rolling(200, min_periods=20).mean() - 1.0).clip(-1, 1),
        "supply_profit_pct": np.clip(50 + 20 * np.sin(np.arange(len(index)) / 80.0), 0, 100),
        "sth_sopr": 1.0 + rng.normal(0, 0.005, len(index)),
        "sopr": 1.0 + rng.normal(0, 0.005, len(index)),
    }, index=index)
    derived = dataset._derive(frame, rules.RuleConfig())
    results = backtest.run_all(derived, rules.RuleConfig(), fee_bps=10)
    for key in ("buy_hold", "h_oc1_goldilocks", "h_oc2_risk_budget",
                "h_oc3_euphoria_short", "three_line_v2", "only_l", "three_line_current"):
        assert key in results
        assert "total_return_pct" in results[key].metrics


def test_report_outputs(tmp_path):
    index = pd.date_range("2020-01-01", periods=800, freq="D")
    price = pd.Series(100 + np.arange(len(index)) * 0.1, index=index)
    frame = pd.DataFrame({
        "price": price,
        "mvrv": 1.5,
        "nupl": 0.3,
        "onchain_score": 0.5,
        "regime": "NEUTRAL",
        "goldilocks": False,
        "sma200": price.rolling(200, min_periods=1).mean(),
        "sma200_slope_30d": 0.0,
    }, index=index)
    results = backtest.run_all(frame, rules.RuleConfig(), fee_bps=10)
    out = report.write_outputs(results, frame, tmp_path, cfg=rules.RuleConfig())
    assert Path(out["report"]).exists()
    text = Path(out["report"]).read_text(encoding="utf-8")
    assert "Alpha v2 链上回测报告" in text
    assert "使用规则" in text
    assert (tmp_path / "metrics.json").exists()
    assert (tmp_path / "yearly.csv").exists()
    assert json.loads((tmp_path / "metrics.json").read_text(encoding="utf-8"))
