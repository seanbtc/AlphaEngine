"""数据驱动模式（data_only）：不依赖推文、定时按结构化数据评估。"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

_ALPHA_ROOT = Path(__file__).resolve().parents[1]
if str(_ALPHA_ROOT) not in sys.path:
    sys.path.insert(0, str(_ALPHA_ROOT))

from src.alpha import run_cycle  # noqa: E402
from src.analyzer import DATA_SYSTEM_PROMPT, PROMPT_HASH, Analyzer  # noqa: E402
from src.pending_analysis import PendingAnalysis  # noqa: E402
from src.state_manager import StateManager  # noqa: E402


class _Memory:
    def get_context_for_ai(self):
        return ""

    def append_valuation(self, record):
        pass

    def append_entry(self, text):
        pass

    def add_metric(self, name, value):
        pass


class _Knowledge:
    def load_knowledge_base(self):
        return ""

    def log_drift_meta(self, meta, valuation_label=""):
        pass

    def check_drift(self):
        return []

    def log_prediction(self, valuation, confidence, btc_price=None, **kwargs):
        pass

    def distill_due(self, state_manager, now=None):
        return False

    def record_price(self, price, valuation=None):
        pass

    def price_trend(self):
        return {}


class _DataFeed:
    def get_price(self):
        return None


class _DingTalk:
    def valuation_change(self, *args, **kwargs):
        pass

    def analysis(self, *args, **kwargs):
        return ""

    def alert(self, title, body=""):
        return True


class _Fetcher:
    def __init__(self):
        self.fetch_calls = 0

    def fetch(self):
        self.fetch_calls += 1
        raise AssertionError("data_only 模式不应调用 fetcher.fetch")

    def get_tweets_by_ids(self, ids):
        return []


class _Analyzer:
    data_only = True

    def __init__(self, result):
        self.result = result
        self.calls = []

    def analyze(self, tweets, memory_context, knowledge_base="", retries=1, market_state=None):
        self.calls.append({"tweets": list(tweets), "market_state": market_state})
        return self.result


def _analysis(valuation=0.42):
    return {
        "valuation": valuation,
        "valuation_confidence": "medium",
        "valuation_evidence": "MVRV-Z -0.4, 顶级交易员持仓多空比 1.91, 覆盖率 100%",
        "summary": "数据驱动估值",
        "evidence_scores": {
            "profitability": 0.4, "positioning": -0.2,
            "macro": -0.1, "structure": 0.2,
        },
        "signal_board": [],
        "meta": {"analysis_quality": 8},
    }


def _components(tmp_path, analyzer, *, last_deepseek_at=""):
    sm = StateManager(str(tmp_path), "state.json")
    sm.load()
    sm.set_valuation(0.55, confidence="medium", evidence="seed")
    if last_deepseek_at:
        sm.set("runtime.last_deepseek_at", last_deepseek_at)
    comp = {
        "cfg": {"schedule": {"min_analysis_interval_hours": 0}},
        "data_dir": str(tmp_path),
        "memory": _Memory(),
        "state": sm,
        "fetcher": _Fetcher(),
        "analyzer": analyzer,
        "knowledge": _Knowledge(),
        "datafeed": _DataFeed(),
        "dingtalk": _DingTalk(),
        "pending": PendingAnalysis(str(tmp_path)),
    }
    return comp


class _StubDataAnalyzer(Analyzer):
    def __init__(self):
        super().__init__({
            "endpoint": "http://127.0.0.1:5010", "enabled": True,
            "data_only": True, "cross_check": {"samples": 1},
        })
        self.messages = []

    def _call_api(self, message, images=None):
        self.messages.append((message, images))
        return _analysis(0.42), False


def test_data_only_analyzer_runs_without_tweets_and_uses_data_prompt():
    analyzer = _StubDataAnalyzer()
    assert analyzer.data_only is True
    assert analyzer.prompt_hash != PROMPT_HASH
    assert "模型维度与数据解读" in analyzer.system_prompt
    assert "## 新推文" not in analyzer.system_prompt
    result = analyzer.analyze([], "", market_state={
        "valuation": 0.55, "valuation_label": "中性偏上",
        "onchain": {
            "available": True, "as_of": "2026-12-28", "stale": False,
            "metrics": {"mvrv_z": -0.39, "supply_profit_pct": 54.2},
            "capitulation_index": 48.7, "capitulation_label": "中等",
        },
        "datapack": {"available": True, "blocks": {}, "quality": {"coverage": 1.0}},
    })
    assert result is not None
    assert result["valuation"] == 0.42
    assert len(analyzer.messages) == 1
    message, images = analyzer.messages[0]
    assert "## 新推文" not in message
    assert "链上估值核心" in message
    assert images == []


def test_data_only_validation_accepts_four_dimension_scores():
    assert Analyzer._validate(_analysis()) is True
    assert Analyzer._validate({
        **_analysis(),
        "evidence_scores": {"profitability": 0.1, "positioning": 0.1,
                            "macro": 0.1},
    }) is False
    assert Analyzer._validate({
        **_analysis(),
        "evidence_scores": {"profitability": 0.1, "positioning": 0.1,
                            "macro": 0.1, "structure": 0.1, "sentiment": 0.1},
    }) is False


def test_data_only_run_cycle_skips_fetch_and_updates_valuation(tmp_path):
    analyzer = _Analyzer(_analysis(0.42))
    comp = _components(tmp_path, analyzer)
    assert run_cycle(comp) is True
    sm = comp["state"]
    assert comp["fetcher"].fetch_calls == 0
    assert len(analyzer.calls) == 1
    assert analyzer.calls[0]["tweets"] == []
    assert analyzer.calls[0]["market_state"] is not None
    assert sm.get_valuation() == pytest.approx(0.42)
    assert sm.get("runtime.analysis_count") == 1


def test_data_only_respects_analysis_lock(tmp_path):
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + "Z"
    analyzer = _Analyzer(_analysis(0.42))
    comp = _components(tmp_path, analyzer, last_deepseek_at=now)
    comp["cfg"]["schedule"]["min_analysis_interval_hours"] = 24
    assert run_cycle(comp) is False
    assert comp["fetcher"].fetch_calls == 0
    assert analyzer.calls == []
    assert comp["state"].get_valuation() == pytest.approx(0.55)


def test_data_prompt_constant_exists():
    assert "evidence_scores(4 个维度)" in DATA_SYSTEM_PROMPT
    assert "signal_board" in DATA_SYSTEM_PROMPT
