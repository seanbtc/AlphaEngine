"""周期锚（AHR999 → alpha_ref）与周期阶段审计测试。"""
import sys
from pathlib import Path

import pytest

_ALPHA_ROOT = Path(__file__).resolve().parents[1]
if str(_ALPHA_ROOT) not in sys.path:
    sys.path.insert(0, str(_ALPHA_ROOT))

from src.cycle_anchor import (  # noqa: E402
    alpha_from_ahr999,
    build_cycle_anchor,
    compare_to_anchor,
    format_cycle_anchor,
    normalize_cycle_phase,
)


@pytest.mark.parametrize("ahr,expected", [
    (0.30, 0.08),
    (0.45, 0.19),
    (0.85, 0.50),
    (1.20, 0.69),
    (1.50, 0.79),
    (2.00, 0.88),
])
def test_alpha_from_ahr999_anchors(ahr, expected):
    assert alpha_from_ahr999(ahr) == pytest.approx(expected, abs=0.01)


@pytest.mark.parametrize("bad", [None, "", 0, -1, "abc"])
def test_alpha_from_ahr999_invalid(bad):
    assert alpha_from_ahr999(bad) is None


def test_alpha_from_ahr999_monotonic():
    values = [alpha_from_ahr999(x) for x in (0.2, 0.5, 1.0, 2.0, 5.0)]
    assert all(values[i] < values[i + 1] for i in range(len(values) - 1))


def test_build_cycle_anchor_with_ahr999_and_phase_hint():
    state = {
        "market_reference": {"ahr999": {
            "available": True, "value": 0.45, "as_of": "2026-12-22", "stale": False,
        }},
        "cycle_context": {"phase": {"code": 4, "label": "熊市"}},
    }
    anchor = build_cycle_anchor(state)
    assert anchor["available"] is True
    assert anchor["alpha_ref"] == pytest.approx(0.19, abs=0.01)
    assert anchor["cycle_phase_hint"]["phase"] == "bear"
    assert len(anchor["historical_anchors"]) >= 5
    text = format_cycle_anchor(anchor)
    assert "周期锚" in text and "0.19" in text and "AHR999" in text
    assert "cycle_phase" in text and "cycle_anchor_check" in text


def test_build_cycle_anchor_unavailable():
    anchor = build_cycle_anchor({"market_reference": {"ahr999": {"available": False, "error": "x"}}})
    assert anchor["available"] is False
    assert anchor["alpha_ref"] is None
    assert "不可用" in format_cycle_anchor(anchor)


def test_compare_to_anchor_checks():
    assert compare_to_anchor(0.30, 0.19)["check"] == "above"
    assert compare_to_anchor(0.19, 0.19)["check"] == "within"
    assert compare_to_anchor(0.05, 0.19)["check"] == "below"
    assert compare_to_anchor(None, 0.19) is None
    assert compare_to_anchor(0.2, None) is None
    assert compare_to_anchor(0.30, 0.19)["gap"] == pytest.approx(0.11)


def test_normalize_cycle_phase():
    assert normalize_cycle_phase("accumulation") == "accumulation"
    assert normalize_cycle_phase("Accumulate") == "accumulation"
    assert normalize_cycle_phase("bull") == "early_bull"
    assert normalize_cycle_phase("late-bull") == "late_bull"
    assert normalize_cycle_phase("weird") == "unknown"
    assert normalize_cycle_phase(None) == "unknown"
