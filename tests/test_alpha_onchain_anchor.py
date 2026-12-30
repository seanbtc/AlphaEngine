"""估值锚测试（合成数据，不联网）。"""
from __future__ import annotations

import sys as _sys
from pathlib import Path as _Path
_ALPHA_ROOT = _Path(__file__).resolve().parents[1]
if str(_ALPHA_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_ALPHA_ROOT))

import numpy as np
import pandas as pd
import pytest

from tools.alpha_onchain import anchor


def _frame(days: int = 800) -> pd.DataFrame:
    index = pd.date_range("2020-01-01", periods=days, freq="D")
    x = np.linspace(0, 1, days)
    price = pd.Series(100 * np.exp(np.cumsum(np.sin(np.arange(days) / 60.0) * 0.01)), index=index)
    frame = pd.DataFrame({
        "price": price,
        "onchain_score": np.clip(0.1 + 0.8 * x, 0, 1),
        "price_to_sma200": np.sin(np.arange(days) / 90.0) * 0.3,
    }, index=index)
    return frame


def test_compute_anchor_bounds_and_coverage():
    frame = _frame()
    result = anchor.compute_anchor(frame)
    assert set(result["anchor"].dropna().between(0, 1)) == {True}
    assert result["coverage"].max() <= 1.0
    assert result["coverage"].min() >= 0.0
    assert result["anchor"].notna().sum() > 0


def test_compute_anchor_missing_components_renormalize():
    frame = _frame()
    with_external = anchor.compute_anchor(
        frame, ahr999=pd.Series(0.5, index=frame.index), fng=pd.Series(50.0, index=frame.index))
    without = anchor.compute_anchor(frame)
    # 全分量覆盖 1.0；缺 AHR/F&G 时覆盖 0.7
    assert with_external["coverage"].dropna().iloc[-1] == pytest.approx(1.0)
    assert without["coverage"].dropna().iloc[-1] == pytest.approx(0.7)


def test_forward_returns_and_rank_ic_sign():
    index = pd.date_range("2020-01-01", periods=100, freq="D")
    # 构造：anchor 高 → 未来收益低
    anchor_series = pd.Series(np.linspace(0, 1, 100), index=index)
    forward = pd.Series(np.linspace(0.2, -0.2, 100), index=index)
    stats = anchor._rank_ic(anchor_series, forward)
    assert stats["n"] > 30
    assert stats["ic"] is not None and stats["ic"] < 0

    price = pd.Series([100.0, 110.0, 121.0],
                      index=pd.date_range("2020-01-01", periods=3, freq="D"))
    fwd = anchor.forward_returns(price, 1)
    assert fwd.iloc[0] == pytest.approx(0.10)
    assert fwd.iloc[1] == pytest.approx(0.10)


def test_decile_table_contains_buckets():
    index = pd.date_range("2020-01-01", periods=300, freq="D")
    anchor_series = pd.Series(np.linspace(0, 1, 300), index=index)
    forward = pd.Series(np.linspace(0.2, -0.2, 300), index=index)
    table = anchor.decile_table(anchor_series, forward, buckets=5)
    assert len(table) == 5
    assert "mean_fwd_pct" in table.columns
    assert table["mean_fwd_pct"].is_monotonic_decreasing


def test_evaluate_anchor_returns_horizons():
    frame = _frame(1000)
    result = anchor.evaluate_anchor(frame, horizons=(30, 730))
    assert set(result["horizons"]) == {30, 730}
    assert result["anchor"]["n"] > 0
    assert "onchain" in result["components"]
    text = anchor.render_report(result)
    assert "估值锚" in text
    assert "730d" in text
