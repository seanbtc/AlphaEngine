"""Promo 公开帖子延迟到流量窗口（21:30-23:00 北京时间）测试。"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

_ALPHA_ROOT = Path(__file__).resolve().parents[1]
if str(_ALPHA_ROOT) not in sys.path:
    sys.path.insert(0, str(_ALPHA_ROOT))

import src.alpha as alpha_module  # noqa: E402
from src.alpha import (  # noqa: E402
    _write_promo_post,
    flush_promo_queue,
)


def _cfg(tmp_path):
    return {
        "paths": {"data_dir": str(tmp_path)},
        "promo": {
            "enabled": True,
            "term_replacements": [],
            "delay_window": {
                "enabled": True,
                "start": "21:30",
                "end": "23:00",
                "timezone": "Asia/Shanghai",
                "queue_file": "promo_queue.jsonl",
            },
        },
    }


def _capture(monkeypatch, ok=True):
    sent = []

    def _fake(record):
        sent.append(record)
        return ok

    monkeypatch.setattr(alpha_module, "_push_promo_event", _fake)
    return sent


def _queue_rows(tmp_path):
    p = Path(tmp_path) / "promo_queue.jsonl"
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_post_outside_window_is_queued(tmp_path, monkeypatch, capsys):
    sent = _capture(monkeypatch)
    cfg = _cfg(tmp_path)
    now = datetime(2026, 12, 29, 4, 25, tzinfo=timezone.utc)  # 12:25 CST
    _write_promo_post(cfg, "No.58 分析内容", 58, 0.16, now=now)
    assert sent == []
    rows = _queue_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["record"]["post_no"] == 58
    assert rows[0]["record"]["content"] == "No.58 分析内容"
    assert rows[0]["record"]["event_id"]
    assert "已入队" in capsys.readouterr().out


def test_post_inside_window_sends_immediately(tmp_path, monkeypatch):
    sent = _capture(monkeypatch)
    cfg = _cfg(tmp_path)
    now = datetime(2026, 12, 29, 13, 45, tzinfo=timezone.utc)  # 21:45 CST
    _write_promo_post(cfg, "No.59", 59, 0.16, now=now)
    assert len(sent) == 1
    assert sent[0]["post_no"] == 59
    assert _queue_rows(tmp_path) == []


def test_flush_skips_outside_window_and_sends_inside(tmp_path, monkeypatch):
    sent = _capture(monkeypatch)
    cfg = _cfg(tmp_path)
    _write_promo_post(cfg, "queued", 60, 0.16,
                      now=datetime(2026, 12, 29, 4, 25, tzinfo=timezone.utc))
    before = flush_promo_queue(cfg, now=datetime(2026, 12, 29, 13, 0, tzinfo=timezone.utc))
    assert before["skipped"] == "outside_window"
    assert sent == []
    assert len(_queue_rows(tmp_path)) == 1

    result = flush_promo_queue(cfg, now=datetime(2026, 12, 29, 13, 45, tzinfo=timezone.utc))
    assert result["sent"] == 1
    assert result["pending"] == 0
    assert len(sent) == 1
    assert sent[0]["content"] == "queued"
    assert _queue_rows(tmp_path) == []

    # 再次 flush 空队列不重复发送
    assert flush_promo_queue(cfg, now=datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc))["sent"] == 0
    assert len(sent) == 1


def test_flush_failure_retains_queue_then_retries(tmp_path, monkeypatch):
    sent = _capture(monkeypatch, ok=False)
    cfg = _cfg(tmp_path)
    _write_promo_post(cfg, "retry me", 61, 0.16,
                      now=datetime(2026, 12, 29, 4, 25, tzinfo=timezone.utc))
    result = flush_promo_queue(cfg, now=datetime(2026, 12, 29, 13, 45, tzinfo=timezone.utc))
    assert result["failed"] == 1 and result["pending"] == 1
    rows = _queue_rows(tmp_path)
    assert rows[0]["attempts"] == 1

    sent.clear()
    monkeypatch.setattr(alpha_module, "_push_promo_event", lambda record: sent.append(record) or True)
    result2 = flush_promo_queue(cfg, now=datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc))
    assert result2["sent"] == 1 and result2["pending"] == 0
    assert len(sent) == 1
    assert _queue_rows(tmp_path) == []
