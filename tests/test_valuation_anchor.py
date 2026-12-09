"""估值锚/校准测试（纯函数，不联网）。"""
from __future__ import annotations

import pytest

from src.valuation_anchor import (calibrate_valuation, compute_anchor,
                                  format_anchor_context, summarize_anchor)


def _onchain(score=0.8, available=True, stale=False):
    return {"available": available, "score": score, "as_of": "2026-12-07", "stale": stale}


def _ref(fng=80, ahr=1.0):
    return {
        "fear_greed": {"available": True, "value": fng, "as_of": "2026-12-07", "stale": False},
        "ahr999": {"available": True, "value": ahr, "as_of": "2026-12-06", "stale": False},
    }


def test_compute_anchor_all_components():
    anchor = compute_anchor(onchain=_onchain(0.8), ma200={"dist_pct": 20.0},
                            market_reference=_ref(fng=80, ahr=1.0))
    assert anchor["available"] is True
    assert anchor["coverage"] == pytest.approx(1.0)
    # 0.5*0.8 + 0.2*0.9 + 0.2*0.5 + 0.1*0.8 = 0.76
    assert anchor["value"] == pytest.approx(0.76, abs=1e-4)
    assert set(anchor["components"]) == {"onchain", "ma", "ahr999", "fng"}


def test_compute_anchor_renormalizes_missing_components():
    anchor = compute_anchor(onchain=_onchain(0.8), ma200={"dist_pct": 20.0},
                            market_reference={})
    assert anchor["available"] is True
    assert anchor["coverage"] == pytest.approx(0.7)
    # (0.5*0.8 + 0.2*0.9) / 0.7 = 0.8286
    assert anchor["value"] == pytest.approx((0.4 + 0.18) / 0.7, abs=1e-4)


def test_compute_anchor_unavailable_below_coverage():
    anchor = compute_anchor(onchain=_onchain(0.8), ma200={}, market_reference={},
                            cfg={"min_coverage": 0.6})
    assert anchor["available"] is False
    assert anchor["value"] is None


def test_calibration_shadow_blend_clamp():
    anchor = {"available": True, "value": 0.8, "coverage": 1.0, "stale": False,
              "min_coverage": 0.5}
    shadow = calibrate_valuation(0.2, anchor=anchor,
                                 cfg={"mode": "audit", "blend_ai_weight": 0.5})
    assert shadow["value"] == 0.2
    assert shadow["mode"] == "audit"
    assert shadow["blend"] == pytest.approx(0.5)
    assert shadow["confidence"] == "low"  # divergence 0.6

    blend = calibrate_valuation(0.4, anchor=anchor,
                                cfg={"mode": "blend", "blend_ai_weight": 0.5})
    assert blend["status"] == "applied"
    assert blend["value"] == pytest.approx(0.6)

    clamp = calibrate_valuation(0.1, anchor=anchor,
                                cfg={"mode": "clamp", "clamp_band": 0.25})
    assert clamp["value"] == pytest.approx(0.55)


def test_calibration_unavailable_anchor():
    result = calibrate_valuation(0.5, anchor={"available": False})
    assert result["available"] is False
    assert result["value"] == 0.5


def test_format_and_summary():
    anchor = compute_anchor(onchain=_onchain(0.8), ma200={"dist_pct": 20.0},
                            market_reference=_ref())
    text = format_anchor_context(anchor)
    assert "估值锚" in text
    assert "anchor" in text
    assert format_anchor_context(None) == ""
    summary = summarize_anchor(anchor)
    assert summary["available"] is True
    assert "onchain" in summary["components"]


def test_apply_valuation_anchor_modes():
    from src.alpha import _apply_valuation_anchor

    analysis = {"valuation": 0.2, "valuation_confidence": "medium"}
    market_state = {"valuation_anchor": {
        "available": True, "value": 0.8, "coverage": 1.0, "stale": False,
        "min_coverage": 0.5, "components": {},
    }}
    shadow = _apply_valuation_anchor(dict(analysis), market_state,
                                     {"valuation": {"anchor": {"mode": "audit"}}})
    assert shadow["valuation"] == 0.2
    assert shadow["valuation_calibration"]["mode"] == "audit"

    blend = _apply_valuation_anchor(dict(analysis), market_state,
                                    {"valuation": {"anchor": {"mode": "blend",
                                                             "blend_ai_weight": 0.5}}})
    assert blend["valuation"] == pytest.approx(0.5)
    assert blend["valuation_raw"] == 0.2
    assert blend["valuation_confidence"] == "low"
