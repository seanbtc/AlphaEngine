"""每日交易认知推文：幂等、轮换、AI/兜底、推送与状态测试（离线、无真实网络）。"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.knowledge_post import (
    TOPICS,
    _load_state,
    _normalize_body,
    _truncate_body,
    beijing_date,
    publish_post,
    run_once,
)


class FakeClient:
    def __init__(self, content="核心结论：先算风险，再算收益。\n\n1. 机制说明。\n2. 常见误区。\n\n记住：活下来才有复利。",
                 ok=True, error="boom"):
        self.content = content
        self.ok = ok
        self.error = error
        self.calls = []

    def chat(self, messages, **kwargs):
        self.calls.append({"messages": messages, "kwargs": kwargs})
        if not self.ok:
            return {"ok": False, "error": self.error, "retryable": False}
        return {"ok": True, "content": self.content}


def _cfg(tmp_path, **overrides):
    cfg = {
        "paths": {"data_dir": str(tmp_path)},
        "ai_service": {"endpoint": "http://127.0.0.1:5010", "timeout_seconds": 30},
        "promo": {
            "enabled": True,
            "term_replacements": [{"pattern": "Binance", "replacement": "中心化平台"}],
        },
        "knowledge_post": {
            "enabled": True,
            "purpose": "knowledge",
            "state_file": "knowledge_post_state.json",
            "max_body_chars": 420,
            "max_content_chars": 520,
            "publish_retries": 0,
            "dingtalk_enabled": False,
        },
    }
    cfg["knowledge_post"].update(overrides.get("knowledge_post", {}))
    return cfg


def test_daily_posts_once_and_rotates_topic(tmp_path):
    cfg = _cfg(tmp_path)
    pushed = []
    now1 = datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc)  # 北京 09:00
    client = FakeClient()
    res = run_once(cfg, now=now1, client=client, push_fn=lambda rec: pushed.append(rec) or True)
    assert res["status"] == "posted"
    assert res["post_no"] == 1
    assert res["source"] == "ai"
    assert res["topic"] == TOPICS[0]["title"]
    assert res["content"].startswith(f"交易认知 No.1 | {TOPICS[0]['title']}\n")
    assert "活下来才有复利" in res["content"]
    assert len(pushed) == 1
    assert pushed[0]["event_type"] == "alpha_post"
    assert pushed[0]["source"] == "AlphaEngine"
    assert pushed[0]["post_no"] == 1
    assert TOPICS[0]["title"] in client.calls[0]["messages"][1]["content"]
    assert client.calls[0]["kwargs"]["purpose"] == "knowledge"
    state = _load_state(str(Path(tmp_path) / "knowledge_post_state.json"))
    assert state["count"] == 1
    assert state["topic_index"] == 1
    assert state["last_post_date"] == "2026-12-24"
    assert state["history"][-1]["title"] == TOPICS[0]["title"]

    # 同一北京日期重复执行不重复发
    res2 = run_once(cfg, now=now1, client=FakeClient(), push_fn=lambda rec: pushed.append(rec) or True)
    assert res2["status"] == "skipped"
    assert len(pushed) == 1

    # 次日轮换到下一主题
    now2 = datetime(2026, 12, 25, 1, 0, tzinfo=timezone.utc)
    res3 = run_once(cfg, now=now2, client=client, push_fn=lambda rec: pushed.append(rec) or True)
    assert res3["status"] == "posted"
    assert res3["post_no"] == 2
    assert res3["topic"] == TOPICS[1]["title"]
    assert len(pushed) == 2


def test_dry_run_does_not_publish_or_write_state(tmp_path):
    cfg = _cfg(tmp_path, knowledge_post={"dingtalk_enabled": True})
    pushed = []
    dingtalk = []
    res = run_once(
        cfg,
        now=datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc),
        dry_run=True,
        client=FakeClient(),
        push_fn=lambda rec: pushed.append(rec) or True,
        dingtalk_send_fn=lambda content: dingtalk.append(content) or True,
    )
    assert res["status"] == "dry_run"
    assert res["content"].startswith("交易认知 No.1 |")
    assert pushed == []
    assert dingtalk == []
    assert not (Path(tmp_path) / "knowledge_post_state.json").exists()


def test_ai_failure_falls_back_to_topic_seed(tmp_path):
    cfg = _cfg(tmp_path)
    pushed = []
    res = run_once(
        cfg,
        now=datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc),
        client=FakeClient(ok=False, error="down"),
        push_fn=lambda rec: pushed.append(rec) or True,
    )
    assert res["status"] == "posted"
    assert res["source"] == "fallback"
    assert "记住：" in res["content"]
    assert TOPICS[0]["title"] in res["content"]
    assert len(pushed) == 1


def test_publish_failure_does_not_advance_state(tmp_path):
    cfg = _cfg(tmp_path)
    res = run_once(
        cfg,
        now=datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc),
        client=FakeClient(),
        push_fn=lambda rec: False,
    )
    assert res["status"] == "error"
    state = _load_state(str(Path(tmp_path) / "knowledge_post_state.json"))
    assert state["count"] == 0
    assert state["last_post_date"] == ""


def test_dingtalk_pushed_and_recorded(tmp_path):
    cfg = _cfg(tmp_path, knowledge_post={"dingtalk_enabled": True, "dingtalk_retries": 0})
    dingtalk = []
    now = datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc)
    res = run_once(cfg, now=now, client=FakeClient(),
                   push_fn=lambda rec: True,
                   dingtalk_send_fn=lambda content: dingtalk.append(content) or True)
    assert res["status"] == "posted"
    assert res["dingtalk_sent"] is True
    assert dingtalk == [res["content"]]
    state = _load_state(str(Path(tmp_path) / "knowledge_post_state.json"))
    assert state["last_dingtalk_date"] == "2026-12-24"
    assert state["last_dingtalk_at"] == "2026-12-24T01:00:00Z"


def test_dingtalk_failure_does_not_affect_post_or_repeat(tmp_path):
    cfg = _cfg(tmp_path, knowledge_post={"dingtalk_enabled": True, "dingtalk_retries": 0})
    pushed = []
    dingtalk = []
    now = datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc)
    res = run_once(cfg, now=now, client=FakeClient(),
                   push_fn=lambda rec: pushed.append(rec) or True,
                   dingtalk_send_fn=lambda content: dingtalk.append(content) or False)
    assert res["status"] == "posted"
    assert res["dingtalk_sent"] is False
    assert len(pushed) == 1
    assert len(dingtalk) == 1
    state = _load_state(str(Path(tmp_path) / "knowledge_post_state.json"))
    assert state["count"] == 1
    assert state["last_post_date"] == "2026-12-24"
    assert state["last_dingtalk_date"] == ""
    res2 = run_once(cfg, now=now, client=FakeClient(),
                    push_fn=lambda rec: pushed.append(rec) or True,
                    dingtalk_send_fn=lambda content: dingtalk.append(content) or True)
    assert res2["status"] == "skipped"
    assert len(pushed) == 1
    assert len(dingtalk) == 1


def test_dingtalk_retry_then_success(tmp_path):
    cfg = _cfg(tmp_path, knowledge_post={
        "dingtalk_enabled": True, "dingtalk_retries": 1,
        "dingtalk_retry_delay_seconds": 0,
    })
    calls = []

    def sender(content):
        calls.append(content)
        return len(calls) == 2

    res = run_once(cfg, now=datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc),
                   client=FakeClient(), push_fn=lambda rec: True,
                   dingtalk_send_fn=sender)
    assert res["status"] == "posted"
    assert res["dingtalk_sent"] is True
    assert len(calls) == 2


def test_force_republishes_same_day(tmp_path):
    cfg = _cfg(tmp_path)
    pushed = []
    now = datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc)
    run_once(cfg, now=now, client=FakeClient(), push_fn=lambda rec: pushed.append(rec) or True)
    res = run_once(cfg, now=now, force=True, client=FakeClient(),
                   push_fn=lambda rec: pushed.append(rec) or True)
    assert res["status"] == "posted"
    assert res["post_no"] == 2
    assert len(pushed) == 2


def test_publish_applies_term_replacements_and_normalizes_body():
    cfg = _cfg(Path("/tmp"), promo={
        "enabled": True,
        "term_replacements": [{"pattern": "Binance", "replacement": "中心化平台"}],
    })
    pushed = []
    ok = publish_post(cfg, "测试 Binance 风控", 7, push_fn=lambda rec: pushed.append(rec) or True)
    assert ok is True
    assert pushed[0]["content"] == "测试 中心化平台 风控"
    body = _normalize_body("### 标题\n**重点**\n正文\n\n\n结束")
    assert body == "标题\n重点\n正文\n\n结束"
    long_body = _truncate_body("第一句。第二句。" * 120, 60)
    assert 0 < len(long_body) <= 62


def test_beijing_date_rollover():
    assert beijing_date(datetime(2026, 12, 23, 16, 0, tzinfo=timezone.utc)) == "2026-12-24"
    assert beijing_date(datetime(2026, 12, 23, 15, 59, tzinfo=timezone.utc)) == "2026-12-23"


def test_topics_cover_and_unique():
    titles = [item["title"] for item in TOPICS]
    assert len(titles) >= 30
    assert len(titles) == len(set(titles))
    for item in TOPICS:
        assert item.get("category") and item.get("title")
        assert item.get("seed") and item.get("takeaway")


def test_dingtalk_only_mode_skips_promo(tmp_path):
    cfg = _cfg(tmp_path, knowledge_post={
        "publish_enabled": False, "dingtalk_enabled": True, "dingtalk_retries": 0,
    })
    pushed = []
    dingtalk = []
    now = datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc)
    res = run_once(
        cfg, now=now, client=FakeClient(),
        push_fn=lambda rec: pushed.append(rec) or True,
        dingtalk_send_fn=lambda content: dingtalk.append(content) or True,
    )
    assert res["status"] == "posted"
    assert res["dingtalk_sent"] is True
    assert pushed == []
    assert dingtalk == [res["content"]]
    state = _load_state(str(Path(tmp_path) / "knowledge_post_state.json"))
    assert state["count"] == 1
    assert state["last_post_date"] == "2026-12-24"
    assert state["last_dingtalk_date"] == "2026-12-24"


def test_dingtalk_only_failure_does_not_advance_state(tmp_path):
    cfg = _cfg(tmp_path, knowledge_post={
        "publish_enabled": False, "dingtalk_enabled": True, "dingtalk_retries": 0,
    })
    pushed = []
    res = run_once(
        cfg, now=datetime(2026, 12, 24, 1, 0, tzinfo=timezone.utc),
        client=FakeClient(),
        push_fn=lambda rec: pushed.append(rec) or True,
        dingtalk_send_fn=lambda content: False,
    )
    assert res["status"] == "error"
    assert res["reason"] == "dingtalk failed"
    assert pushed == []
    state = _load_state(str(Path(tmp_path) / "knowledge_post_state.json"))
    assert state["count"] == 0
    assert state["last_post_date"] == ""
    assert state["last_dingtalk_date"] == ""
