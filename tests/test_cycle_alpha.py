"""cycle_alpha 慢变量、周期审计字段落盘、prompt/输出归一 & 历史回填测试。"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_ALPHA_ROOT = Path(__file__).resolve().parents[1]
if str(_ALPHA_ROOT) not in sys.path:
    sys.path.insert(0, str(_ALPHA_ROOT))

from src.analyzer import Analyzer, SYSTEM_PROMPT  # noqa: E402
from src.knowledge import Knowledge  # noqa: E402
from src.state_manager import StateManager  # noqa: E402
from src.valuation import smooth_cycle_alpha  # noqa: E402


def test_smooth_cycle_alpha_step_cap():
    assert smooth_cycle_alpha(None, 0.42) == (0.42, False)
    assert smooth_cycle_alpha(0.2, 0.25) == (0.25, False)
    assert smooth_cycle_alpha(0.2, 0.85, max_step=0.10) == (0.30, True)
    assert smooth_cycle_alpha(0.8, 0.1, max_step=0.10) == (0.70, True)
    assert smooth_cycle_alpha(0.5, None) == (None, False)


def test_set_valuation_stores_tactical_and_slow_cycle_alpha(tmp_path):
    sm = StateManager(str(tmp_path), "state.json")
    sm.load()
    block = sm.set_valuation(0.15, confidence="medium", evidence="x", data_coverage=0.9)
    assert block["current"] == 0.15
    assert block["tactical_alpha"] == 0.15
    assert block["cycle_alpha"] == 0.15
    # 单轮跳升 0.15 → 0.85：cycle_alpha 只走 0.10
    block = sm.set_valuation(0.85, confidence="high", evidence="jump", data_coverage=0.9)
    assert block["current"] == 0.85
    assert block["tactical_alpha"] == 0.85
    assert block["cycle_alpha"] == pytest.approx(0.25)
    assert block["cycle_alpha_capped"] is True
    sm.save()


def test_state_load_migrates_cycle_alpha_from_current(tmp_path):
    StateManager(str(tmp_path), "state.json")
    # 旧 state 无 cycle_alpha 字段
    state = {
        "version": 2,
        "valuation": {
            "current": 0.35, "previous": None, "label": "偏低估", "state": "偏低估",
            "confidence": "medium", "evidence": "", "updated_at": "2026-12-24T04:25:58Z",
            "changes": 0, "data_coverage": 0.9,
        },
        "runtime": {"analysis_count": 1, "post_count": 0},
    }
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    sm = StateManager(str(tmp_path), "state.json")
    loaded = sm.load()
    assert loaded["valuation"]["cycle_alpha"] == pytest.approx(0.35)
    assert loaded["valuation"]["tactical_alpha"] == pytest.approx(0.35)
    assert loaded["valuation"]["cycle_alpha_max_step"] == pytest.approx(0.10)


def test_set_valuation_records_anchor_audit_fields(tmp_path):
    sm = StateManager(str(tmp_path), "state.json")
    sm.load()
    block = sm.set_valuation(
        0.20, confidence="medium", evidence="x", data_coverage=1.0,
        alpha_ref=0.19, alpha_gap=0.01, cycle_phase="accumulation",
        cycle_anchor_check="within",
    )
    assert block["alpha_ref"] == pytest.approx(0.19)
    assert block["alpha_gap"] == pytest.approx(0.01)
    assert block["cycle_phase"] == "accumulation"
    assert block["cycle_anchor_check"] == "within"


def test_knowledge_log_prediction_writes_cycle_fields(tmp_path):
    class _Analyzer:
        prompt_hash = "abc123"
    knowledge = Knowledge({}, str(tmp_path), _Analyzer())
    knowledge.log_prediction(
        0.42, "medium", 50000.0, cycle_alpha=0.35, tactical_alpha=0.42,
        alpha_ref=0.30, alpha_gap=0.12, cycle_phase="accumulation",
        cycle_anchor_check="above", cycle_alpha_capped=True,
    )
    entry = json.loads((tmp_path / "prediction_log.jsonl").read_text(encoding="utf-8").strip())
    assert entry["cycle_alpha"] == pytest.approx(0.35)
    assert entry["tactical_alpha"] == pytest.approx(0.42)
    assert entry["alpha_ref"] == pytest.approx(0.30)
    assert entry["alpha_gap"] == pytest.approx(0.12)
    assert entry["cycle_phase"] == "accumulation"
    assert entry["cycle_anchor_check"] == "above"
    assert entry["cycle_alpha_capped"] is True


def test_prompt_has_cycle_anchor_section_and_output_fields():
    assert "周期锚与周期阶段" in SYSTEM_PROMPT
    assert "cycle_phase" in SYSTEM_PROMPT
    assert "cycle_anchor_check" in SYSTEM_PROMPT


def test_normalize_audit_fields_cycle_fields():
    out = Analyzer._normalize_audit_fields({
        "valuation": 0.4,
        "cycle_phase": "Bull",
        "cycle_anchor_check": {"alpha_ref": 0.3, "check": "ABOVE", "reason": "证据更贵"},
    })
    assert out["cycle_phase"] == "early_bull"
    assert out["cycle_anchor_check"]["check"] == "above"
    assert out["cycle_anchor_check"]["alpha_ref"] == pytest.approx(0.3)
    out2 = Analyzer._normalize_audit_fields({"valuation": 0.4})
    assert out2["cycle_phase"] == "unknown"
    assert "cycle_anchor_check" not in out2


def _load_backfill_tool():
    tool_path = _ALPHA_ROOT / "tools" / "backfill_cycle_history.py"
    spec = importlib.util.spec_from_file_location("backfill_cycle_history", tool_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backfill_cycle_history_fields(tmp_path):
    mod = _load_backfill_tool()
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    history = [
        {"date": "2026-12-01T00:00:00Z", "valuation": 0.15, "label": "深度低估", "confidence": "medium"},
        {"date": "2026-12-05T00:00:00Z", "valuation": 0.35, "label": "偏低估", "confidence": "medium"},
    ]
    (data_dir / "valuation_history.json").write_text(json.dumps(history), encoding="utf-8")
    log_rows = [
        {"ts": "2026-12-01T04:25:00Z", "valuation": 0.15, "confidence": "medium"},
        {"ts": "2026-12-05T04:25:00Z", "valuation": 0.35, "confidence": "medium"},
    ]
    (data_dir / "prediction_log.jsonl").write_text(
        "\n".join(json.dumps(r) for r in log_rows) + "\n", encoding="utf-8")
    report = mod.backfill_data(data_dir, tmp_path, dry_run=False)
    assert report["valuation_history"]["updated"] == 2
    assert report["prediction_log"]["updated"] == 2
    out_hist = json.loads((data_dir / "valuation_history.json").read_text(encoding="utf-8"))
    assert out_hist[0]["tactical_alpha"] == pytest.approx(0.15)
    assert out_hist[0]["cycle_alpha"] == pytest.approx(0.15)
    # 0.15 → 0.35 单步 cap 0.10 → 0.25
    assert out_hist[1]["cycle_alpha"] == pytest.approx(0.25)
    assert out_hist[1]["schema_version"] == 2
    out_log = [json.loads(l) for l in (data_dir / "prediction_log.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert out_log[1]["cycle_alpha"] == pytest.approx(0.25)
    assert (data_dir / "cycle_history_audit.json").is_file()
    assert any("pre-cycle-backfill" in p for p in report["backups"])
