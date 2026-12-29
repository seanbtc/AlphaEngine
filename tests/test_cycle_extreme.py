"""4 年周期极值评定（见底/见顶）— 门控、自我纠正与状态测试（离线）。"""
from __future__ import annotations

import sys
from pathlib import Path

_ALPHA_ROOT = Path(__file__).resolve().parents[1]
if str(_ALPHA_ROOT) not in sys.path:
    sys.path.insert(0, str(_ALPHA_ROOT))

from src.alpha import _record_cycle_extreme  # noqa: E402
from src.analyzer import Analyzer, DATA_SYSTEM_PROMPT  # noqa: E402
from src.state_manager import StateManager  # noqa: E402


def _result(valuation=0.16, extreme=None):
    data = {
        "valuation": valuation,
        "valuation_confidence": "medium",
        "valuation_evidence": "MVRV-Z -0.4",
        "summary": "x",
        "evidence_scores": {"profitability": 0.5, "positioning": 0.0,
                            "macro": 0.0, "structure": 0.2},
    }
    if extreme is not None:
        data["cycle_extreme"] = extreme
    return data


def _state(phase_code=4, dist=-29.2, top_active=False):
    return {
        "cycle_context": {"phase": {"code": phase_code},
                          "top_risk": {"active": top_active}},
        "ma200": {"dist_pct": dist},
    }


def _state_manager(tmp_path):
    sm = StateManager(str(tmp_path), "state.json")
    sm.load()
    return sm


def test_prompt_and_normalize_bottom_allowed_in_bear_bottom():
    assert "cycle_extreme" in DATA_SYSTEM_PROMPT
    assert "熊市底部" in DATA_SYSTEM_PROMPT
    result = Analyzer._normalize_cycle_extreme(
        _result(0.16, {"judgement": "bottom", "confidence": "medium",
                       "reason": "深度低估+熊市底部"}),
        _state(phase_code=4, dist=-29.2),
    )
    ce = result["cycle_extreme"]
    assert ce["judgement"] == "bottom"
    assert ce["confidence"] == "medium"
    assert ce["corrects_previous"] is False


def test_bottom_disallowed_outside_bear_bottom():
    result = Analyzer._normalize_cycle_extreme(
        _result(0.55, {"judgement": "bottom", "confidence": "high",
                       "reason": "错判"}),
        _state(phase_code=2, dist=10.0),
    )
    ce = result["cycle_extreme"]
    assert ce["judgement"] == "none"
    assert ce["corrects_previous"] is True
    assert "不允许" in ce["correction_note"]


def test_top_allowed_only_in_bull_top():
    allowed = Analyzer._normalize_cycle_extreme(
        _result(0.82, {"judgement": "top", "confidence": "high", "reason": "顶部"}),
        _state(phase_code=3, dist=25.0, top_active=False),
    )
    assert allowed["cycle_extreme"]["judgement"] == "top"

    blocked = Analyzer._normalize_cycle_extreme(
        _result(0.82, {"judgement": "top", "confidence": "high", "reason": "顶部"}),
        _state(phase_code=4, dist=-20.0),
    )
    assert blocked["cycle_extreme"]["judgement"] == "none"
    assert blocked["cycle_extreme"]["corrects_previous"] is True


def test_change_from_previous_marks_correction():
    ms = _state(phase_code=4, dist=-29.2)
    ms["cycle_extreme_prev"] = {"judgement": "bottom", "called_price": 48000}
    result = Analyzer._normalize_cycle_extreme(
        _result(0.20, {"judgement": "none", "confidence": "low", "reason": "证据不足"}),
        ms,
    )
    ce = result["cycle_extreme"]
    assert ce["judgement"] == "none"
    assert ce["corrects_previous"] is True
    assert "bottom" in ce["correction_note"] and "none" in ce["correction_note"]


def test_record_cycle_extreme_persists_and_records_history(tmp_path):
    sm = _state_manager(tmp_path)
    state = _record_cycle_extreme(sm, {
        **_result(0.16),
        "cycle_extreme": {"judgement": "bottom", "confidence": "medium",
                          "reason": "深度低估", "corrects_previous": False},
    }, btc_price=48274.0)
    assert sm.get("cycle_extreme.judgement") == "bottom"
    assert state["called_price"] == 48274.0
    assert state["called_at"]
    assert state["called_valuation"] == 0.16
    assert len(state["history"]) == 1


def test_record_cycle_extreme_auto_corrects_adverse_move(tmp_path):
    sm = _state_manager(tmp_path)
    _record_cycle_extreme(sm, {
        **_result(0.16),
        "cycle_extreme": {"judgement": "bottom", "confidence": "medium",
                          "reason": "深度低估"},
    }, btc_price=48000.0, now=__import__("datetime").datetime(2026, 12, 29, 12, 0))
    state = _record_cycle_extreme(sm, {
        **_result(0.12),
        "cycle_extreme": {"judgement": "bottom", "confidence": "medium",
                          "reason": "继续抄底"},
    }, btc_price=37000.0, now=__import__("datetime").datetime(2026, 12, 30, 12, 0))
    assert state["judgement"] == "none"
    assert state["corrects_previous"] is True
    assert "自动判定失效" in state["correction_note"]
    assert state["corrected_from"] == "bottom"
    assert len(state["history"]) == 2
