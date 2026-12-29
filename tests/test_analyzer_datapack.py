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


def test_core_quality_stale_or_missing_two_caps_medium():
    result = Analyzer._apply_data_quality_confidence(
        _result("high"),
        {"datapack": {"quality": {"coverage": 1.0, "stale": ["a", "b"], "missing": []}}},
    )
    assert result["valuation_confidence"] == "medium"
    result2 = Analyzer._apply_data_quality_confidence(
        _result("high"),
        {"datapack": {"quality": {"coverage": 1.0, "stale": [], "missing": ["a", "b"]}}},
    )
    assert result2["valuation_confidence"] == "medium"


def test_onchain_stale_caps_confidence_medium():
    result = Analyzer._apply_data_quality_confidence(
        _result("high"),
        {"datapack": {"quality": {"coverage": 1.0, "stale": [], "missing": []}},
         "onchain": {"available": True, "stale": True}},
    )
    assert result["valuation_confidence"] == "medium"
    assert result["confidence_downgrade"]["onchain_stale"] is True


def test_data_prompt_has_new_rubric():
    from src.analyzer import DATA_SYSTEM_PROMPT
    assert "模型维度与数据解读" in DATA_SYSTEM_PROMPT
    assert "evidence_scores(4 个维度)" in DATA_SYSTEM_PROMPT
    assert "顶级交易员持仓多空比" in DATA_SYSTEM_PROMPT
    assert "减半周期进度" in DATA_SYSTEM_PROMPT
    assert "4 年周期" in DATA_SYSTEM_PROMPT
    assert '"horizon": "4y"' in DATA_SYSTEM_PROMPT
