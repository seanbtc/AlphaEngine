"""链上数据集构建/派生/QC 测试（合成数据，不联网）。"""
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

from tools.alpha_onchain import dataset, rules, sources


def _synthetic_frame(days: int = 900) -> pd.DataFrame:
    index = pd.date_range("2020-01-01", periods=days, freq="D")
    rng = np.random.default_rng(7)
    price = pd.Series(10000 * np.exp(np.cumsum(rng.normal(0.0003, 0.02, days))), index=index)
    frame = pd.DataFrame({
        "price": price,
        "market_cap_usd": price * 19_000_000,
        "supply_btc": 19_000_000.0,
        "mvrv": 1.0 + price / price.rolling(200, min_periods=20).mean() - 1.0,
        "nupl": 0.2 + 0.1 * np.sin(np.arange(days) / 50.0),
        "supply_profit_pct": np.clip(50 + 20 * np.sin(np.arange(days) / 80.0), 0, 100),
        "sth_sopr": 1.0 + rng.normal(0, 0.005, days),
        "sopr": 1.0 + rng.normal(0, 0.005, days),
        "exchange_inflow_usd": rng.uniform(1e8, 2e8, days),
        "exchange_outflow_usd": rng.uniform(1e8, 2e8, days),
    }, index=index)
    return frame


def test_derive_price_prefers_existing_column():
    frame = _synthetic_frame()
    out = dataset._derive(frame, rules.RuleConfig())
    assert out["price"].notna().all()
    assert np.allclose(out["price"], frame["price"])


def test_derive_price_from_market_cap_and_supply():
    frame = _synthetic_frame().drop(columns=["price"])
    out = dataset._derive(frame, rules.RuleConfig())
    assert out["price"].notna().all()
    assert np.allclose(out["price"], frame["market_cap_usd"] / frame["supply_btc"])


def test_derive_nupl_fallback_from_mvrv():
    frame = _synthetic_frame().drop(columns=["nupl"])
    out = dataset._derive(frame, rules.RuleConfig())
    expected = 1.0 - 1.0 / frame["mvrv"]
    assert np.allclose(out["nupl"].dropna(), expected.loc[out["nupl"].dropna().index])


def test_derive_exchange_netflow_and_derived_fields():
    frame = _synthetic_frame()
    out = dataset._derive(frame, rules.RuleConfig())
    assert "exchange_netflow_usd" in out.columns
    assert np.allclose(out["exchange_netflow_usd"].dropna(),
                       (frame["exchange_inflow_usd"] - frame["exchange_outflow_usd"]).loc[
                           out["exchange_netflow_usd"].dropna().index])
    for column in ("sma200", "profit_rsi30", "sth_sopr_dev30", "onchain_score",
                   "regime", "goldilocks", "regime_code"):
        assert column in out.columns


def test_derive_profit_pct_from_supply_profit():
    frame = _synthetic_frame().copy()
    frame["supply_profit"] = frame["supply_profit_pct"] / 100.0 * frame["supply_btc"]
    frame = frame.drop(columns=["supply_profit_pct"])
    out = dataset._derive(frame, rules.RuleConfig())
    expected = frame["supply_profit"] / frame["supply_btc"] * 100.0
    actual = out["supply_profit_pct"].dropna()
    assert not actual.empty
    assert np.allclose(actual, expected.loc[actual.index])


def test_derive_normalizes_profit_pct_0_1():
    frame = _synthetic_frame().copy()
    frame["supply_profit_pct"] = frame["supply_profit_pct"] / 100.0
    out = dataset._derive(frame, rules.RuleConfig())
    valid = out["supply_profit_pct"].dropna()
    assert not valid.empty
    assert valid.max() <= 100.0 and valid.max() > 1.0


def test_derive_is_causal_for_past_rows():
    frame = _synthetic_frame(600)
    out = dataset._derive(frame, rules.RuleConfig())
    changed = frame.copy()
    changed.iloc[-1, changed.columns.get_loc("supply_profit_pct")] = 0.0
    changed_out = dataset._derive(changed, rules.RuleConfig())
    # 未来单点修改不应改变过去已计算的分数/regime
    assert out["onchain_score"].iloc[:-1].fillna(-1).tolist() == \
        changed_out["onchain_score"].iloc[:-1].fillna(-1).tolist()
    assert out["regime"].iloc[:-1].tolist() == changed_out["regime"].iloc[:-1].tolist()


def test_save_load_and_qc(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "OUT_DIR", tmp_path)
    frame = dataset._derive(_synthetic_frame(400), rules.RuleConfig())
    data_path, manifest_path = dataset.save_dataset(frame)
    assert data_path.exists() and manifest_path.exists()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["rows"] == len(frame)
    assert manifest["qc"]["rows"] == len(frame)

    loaded = dataset.load_dataset(data_path)
    assert len(loaded) == len(frame)
    assert loaded.index.is_monotonic_increasing
    snapshot = dataset.latest_snapshot(loaded)
    assert snapshot["available"] is True
    assert snapshot["date"] == str(frame.index.max().date())
    assert "onchain_score" in snapshot


def test_build_dataset_missing_cache_raises(monkeypatch):
    monkeypatch.setattr(sources, "load_coinmetrics", lambda: None)
    monkeypatch.setattr(sources, "load_bgeometrics", lambda _: None)
    try:
        dataset.build_dataset()
    except ValueError as exc:
        assert "没有可用数据源" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("应抛出 ValueError")
