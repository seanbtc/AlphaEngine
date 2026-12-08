"""AlphaEngine 链上上下文测试（无网络、无运行时数据）。"""
from __future__ import annotations

import csv
import gzip
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.analyzer import Analyzer
from src.onchain_context import (format_onchain_context, load_onchain_context,
                                 read_last_row, summarize_for_state)


def _write_csv(path: Path, rows: list[dict]) -> None:
    fields = list(rows[0].keys())
    with gzip.open(path, "wt", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _row(date: str, **overrides):
    base = {
        "date": date,
        "price": "50000",
        "mvrv": "1.2",
        "mvrv_z": "1.5",
        "nupl": "0.2",
        "sopr": "1.01",
        "sth_sopr": "1.0",
        "lth_sopr": "1.02",
        "supply_profit_pct": "80",
        "utxo_profit_pct": "85",
        "realized_price": "40000",
        "exchange_netflow_usd": "-1000000",
        "profit_rsi30": "60",
        "sth_sopr_dev30": "0.01",
        "sth_sopr_z30": "0.5",
        "nupl_vol30": "0.02",
        "onchain_score": "0.40",
        "sma200": "45000",
        "price_to_sma200": "0.11",
        "sma200_slope_30d": "10",
        "regime": "GOLDILOCKS",
        "goldilocks": "True",
    }
    base.update(overrides)
    return base


def test_read_last_row(tmp_path):
    path = tmp_path / "x.csv.gz"
    _write_csv(path, [_row("2024-01-01"), _row("2024-01-02", onchain_score="0.5")])
    row = read_last_row(path)
    assert row["date"] == "2024-01-02"
    assert row["onchain_score"] == "0.5"


def test_load_context_available_and_stale(tmp_path):
    path = tmp_path / "x.csv.gz"
    _write_csv(path, [_row("2024-01-01"), _row("2024-01-02")])
    now = datetime(2024, 1, 3, tzinfo=timezone.utc)
    ctx = load_onchain_context({"source_path": str(path), "stale_hours": 48}, now=now)
    assert ctx["available"] is True
    assert ctx["as_of"] == "2024-01-02"
    assert ctx["regime"] == "GOLDILOCKS"
    assert ctx["goldilocks"] is True
    assert ctx["score"] == pytest.approx(0.40)
    assert ctx["score_band"] == "neutral"
    assert ctx["stale"] is False

    stale = load_onchain_context({"source_path": str(path), "stale_hours": 1},
                                 now=datetime(2024, 1, 10, tzinfo=timezone.utc))
    assert stale["stale"] is True


def test_load_context_missing_or_bad(tmp_path):
    missing = load_onchain_context({"source_path": str(tmp_path / "missing.csv.gz")})
    assert missing["available"] is False
    assert "不可用" in missing["error"]

    bad = tmp_path / "bad.csv.gz"
    _write_csv(bad, [_row("not-a-date")])
    ctx = load_onchain_context({"source_path": str(bad)})
    assert ctx["available"] is False


def test_format_context_and_summary(tmp_path):
    path = tmp_path / "x.csv.gz"
    _write_csv(path, [_row("2024-01-02")])
    ctx = load_onchain_context({"source_path": str(path)},
                               now=datetime(2024, 1, 2, tzinfo=timezone.utc))
    text = format_onchain_context(ctx)
    assert "链上定量锚点" in text
    assert "GOLDILOCKS" in text
    assert "Goldilocks: 是" in text
    assert "链上分数" in text
    assert format_onchain_context(None) == ""
    assert format_onchain_context({"available": False}) == ""

    summary = summarize_for_state(ctx)
    assert summary["available"] is True
    assert summary["score"] == pytest.approx(0.40)
    assert summary["goldilocks"] is True


def test_analyzer_market_state_includes_onchain_block(tmp_path):
    path = tmp_path / "x.csv.gz"
    _write_csv(path, [_row("2024-01-02")])
    ctx = load_onchain_context({"source_path": str(path)},
                               now=datetime(2024, 1, 2, tzinfo=timezone.utc))
    analyzer = Analyzer({"enabled": False})
    text = analyzer._format_market_state({
        "valuation": 0.4,
        "valuation_label": "中性偏下",
        "onchain": ctx,
    })
    assert "链上定量锚点" in text
    assert "GOLDILOCKS" in text
    assert "valuation_confidence" in text


def test_source_path_resolves_relative_to_workspace():
    from src.onchain_context import _resolve_path

    resolved = _resolve_path({"source_path": "KlinesData/FACTORS/1d/onchain/btc_onchain.csv.gz"})
    assert resolved.as_posix().endswith("investment/KlinesData/FACTORS/1d/onchain/btc_onchain.csv.gz")


def test_apply_onchain_conflict_downgrades_confidence():
    from src.alpha import _apply_onchain_conflict

    analysis = {"valuation": 0.2, "valuation_confidence": "medium"}
    market_state = {"onchain": {"available": True, "score": 0.8, "regime": "EUPHORIA",
                                 "as_of": "2026-12-07"}}
    updated = _apply_onchain_conflict(analysis, market_state)
    assert updated["valuation_confidence"] == "low"
    assert updated["onchain_conflict"]["diff"] == pytest.approx(0.6)
    assert updated["onchain_conflict"]["regime"] == "EUPHORIA"

    # 分歧小/不可用时不改
    same = {"valuation": 0.6, "valuation_confidence": "high"}
    assert _apply_onchain_conflict(same, market_state)["valuation_confidence"] == "high"
    assert _apply_onchain_conflict(same, {"onchain": {"available": False}})["valuation_confidence"] == "high"
