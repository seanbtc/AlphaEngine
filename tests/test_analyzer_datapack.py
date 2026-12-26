from src.analyzer import Analyzer


def _result(confidence="high"):
    return {"valuation": 0.2, "valuation_confidence": confidence}


def test_datapack_coverage_caps_confidence():
    result = Analyzer._apply_data_quality_confidence(
        _result("high"),
        {"datapack": {"quality": {"coverage": 0.5, "stale": ["macro.dgs10"]}}},
    )
    assert result["valuation_confidence"] == "medium"
    assert result["data_coverage"] == 0.5
    assert result["confidence_downgrade"]["reason"] == "datapack_quality"


def test_datapack_very_low_coverage_forces_low():
    result = Analyzer._apply_data_quality_confidence(
        _result("high"),
        {"datapack": {"quality": {"coverage": 0.3, "stale": []}}},
    )
    assert result["valuation_confidence"] == "low"


def test_no_datapack_keeps_confidence():
    result = Analyzer._apply_data_quality_confidence(_result("high"), {})
    assert result["valuation_confidence"] == "high"


def test_market_state_includes_datapack_section():
    analyzer = Analyzer({"enabled": False})
    text = analyzer._format_market_state({
        "datapack": {
            "available": True,
            "as_of": "2026-12-15",
            "blocks": {
                "derivatives": {
                    "funding_ann": {
                        "value": 0.1, "display": "+0.10%", "unit": "pct",
                        "z": 1.0, "pct_4y": 0.8, "as_of": "2026-12-15",
                        "age_days": 0, "source": "live",
                    }
                }
            },
            "quality": {"coverage": 0.5, "stale": [], "missing": []},
        }
    })
    assert "定量数据包" in text
    assert "资金费" in text


def test_prompt_has_confidence_rubric_and_neutral_example():
    from src.analyzer import SYSTEM_PROMPT
    assert "估值置信度 (valuation_confidence) 判定标准" in SYSTEM_PROMPT
    assert "不要默认填 medium" in SYSTEM_PROMPT
    assert "链上覆盖高但宏观部分数据过期，故 medium" not in SYSTEM_PROMPT
