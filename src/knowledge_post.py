"""AlphaEngine 每日交易认知推文（每次一条，滚动主题 + AI 重写 + 失败兜底）.

设计目标：
- 每天一条、篇幅短（约 250–400 字）、可直接发布到 AlphaEngine 推文流
  （经 Promo 事件 `alpha_post` -> Web / 已配置平台）；
- AI 只负责把主题写成有洞察的短文；主题库覆盖风险/合约/微观结构/链上/统计/
  行为金融/宏观/系统，固定轮换，避免同主题连续重复；
- 使用独立 state 文件（knowledge_post_state.json），每天幂等（同一北京日期只发一次）；
- AI 失败回退到主题库里的 seed + takeaway，仍保持当天有一条；
- 环境变量从工作区 .env 读取（cron 场景没有 start_all 注入）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

_SRC_DIR = Path(__file__).resolve().parent
_ENGINE_DIR = _SRC_DIR.parent
_REPO_ROOT = _ENGINE_DIR.parent
for _path in (str(_REPO_ROOT), str(_ENGINE_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from AIService.client import AIClient  # noqa: E402
from commons.event_contract import build_event  # noqa: E402
from src.config_loader import load_config, resolve_data_dir  # noqa: E402
from src.knowledge_topics import TOPICS  # noqa: E402

BEIJING_TZ = timezone(timedelta(hours=8))
DEFAULT_STATE_FILE = "knowledge_post_state.json"
DEFAULT_SYSTEM_PROMPT = (
    "你是 AlphaEngine 的每日交易认知教练，读者是有实盘经验的加密交易者。"
    "你的任务是把一个交易/加密行业知识点写成一条短小、硬核、可反复温习的中文推文。"
    "风格：先给反直觉结论，再讲机制/常见误区/一个小例子，最后用一句话收束。"
    "禁止喊单、预测价格、承诺收益、推荐具体币种或交易平台；"
    "不要输出 Markdown 标题(#)、代码块、粗体(**)、表情或外部链接；"
    "不要重复近期主题或例子；不要写空泛的鸡汤。"
)


def load_workspace_env(env_file: Path | None = None) -> None:
    """读取工作区 .env 到 os.environ（不覆盖已存在环境变量；不记录值）。"""
    path = env_file or (_REPO_ROOT / ".env")
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key and key not in os.environ:
            os.environ[key] = value


def beijing_date(now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(BEIJING_TZ).strftime("%Y-%m-%d")


def _utc_iso(now: datetime | None = None) -> str:
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "count": 0,
        "topic_index": 0,
        "last_post_date": "",
        "last_posted_at": "",
        "last_dingtalk_date": "",
        "last_dingtalk_at": "",
        "history": [],
    }


def _state_path(cfg: dict, data_dir: str) -> str:
    name = str((cfg.get("knowledge_post") or {}).get("state_file") or DEFAULT_STATE_FILE)
    if os.path.isabs(name):
        return name
    return os.path.join(data_dir, name)


def _load_state(path: str) -> dict[str, Any]:
    state = _default_state()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        if isinstance(raw, dict):
            state.update(raw)
            if not isinstance(state.get("history"), list):
                state["history"] = []
    except (OSError, ValueError, TypeError):
        pass
    return state


def _save_state(path: str, state: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp, path)


def _pick_topic(state: dict, topics: list[dict]) -> tuple[int, dict]:
    if not topics:
        raise ValueError("知识主题库为空")
    index = int(state.get("topic_index") or 0) % len(topics)
    return index, topics[index]


def _build_messages(topic: dict, today: str, recent_titles: list[str], max_body_chars: int) -> list[dict]:
    recent = "、".join(recent_titles[-8:]) if recent_titles else "无"
    user = (
        f"日期：{today}\n"
        f"主题分类：{topic.get('category', '')}\n"
        f"主题：{topic.get('title', '')}\n"
        f"核心线索：{topic.get('seed', '')}\n"
        f"希望落点：{topic.get('takeaway', '')}\n"
        f"最近已经写过（避免角度/例子重复）：{recent}\n\n"
        "请写推文正文（程序会自动加上「交易认知 No.x | 主题」开头，正文不要重复标题）：\n"
        "- 开头直接给反直觉/核心结论，不写问候语；\n"
        "- 用 2–4 个短段或编号要点讲清机制、一个常见误区和一个小例子；\n"
        "- 最后一行以「记住：」开头，一句可背下来的话；\n"
        f"- 总字数控制在 180–{min(380, max_body_chars)} 个中文字符（含标点），不要超过 {max_body_chars}；\n"
        "- 不要 Markdown 标记、不要表情、不要推币/喊单/收益承诺。"
    )
    return [
        {"role": "system", "content": DEFAULT_SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def _fallback_body(topic: dict) -> str:
    seed = str(topic.get("seed") or "").strip()
    takeaway = str(topic.get("takeaway") or "").strip()
    if takeaway:
        return f"{seed}\n\n记住：{takeaway}".strip()
    return seed


def _normalize_body(text: str) -> str:
    body = str(text or "").strip()
    if body.startswith("```"):
        body = re.sub(r"^```[^\n]*\n?", "", body)
        body = re.sub(r"\n?```$", "", body)
    body = re.sub(r"(?m)^#{1,6}\s*", "", body)
    body = body.replace("**", "").strip("\"'“”")
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    body = re.sub(r"^(?:正文|推文正文)\s*[:：]\s*", "", body)
    return body


def _truncate_body(body: str, max_chars: int) -> str:
    if max_chars <= 0 or len(body) <= max_chars:
        return body
    cut = body[:max_chars]
    best = max(cut.rfind("。"), cut.rfind("！"), cut.rfind("？"), cut.rfind("\n"))
    if best >= int(max_chars * 0.55):
        return cut[:best + 1].rstrip()
    return cut.rstrip() + "…"


def _generate_body(
    cfg: dict,
    topic: dict,
    today: str,
    recent_titles: list[str],
    *,
    client: Any = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[str, str]:
    """返回 (body, source)；AI 不可用/失败时回退到主题库内容。"""
    kcfg = cfg.get("knowledge_post") or {}
    max_chars = int(kcfg.get("max_body_chars") or 420)
    if not bool(kcfg.get("enabled", True)):
        return _fallback_body(topic), "fallback_disabled"
    ai_cfg = cfg.get("ai_service") or {}
    if client is None:
        endpoint = str(ai_cfg.get("endpoint") or os.getenv("AISERVICE_URL", "") or "http://127.0.0.1:5010")
        timeout = int(kcfg.get("timeout_seconds") or ai_cfg.get("timeout_seconds") or 90)
        client = AIClient(endpoint=endpoint, timeout=timeout)
    messages = _build_messages(topic, today, recent_titles, max_chars)
    attempts = 1 + max(0, min(2, int(kcfg.get("ai_retries") or 0)))
    last_error = ""
    for attempt in range(attempts):
        try:
            response = client.chat(
                messages,
                purpose=str(kcfg.get("purpose") or "knowledge"),
                project="AlphaEngine:KnowledgePost",
                temperature=float(kcfg.get("temperature", 0.7)),
                max_tokens=int(kcfg.get("max_tokens", 1200) or 1200),
                json_mode=False,
                timeout_seconds=int(kcfg.get("timeout_seconds", 120) or 120),
            )
        except Exception as exc:  # noqa: BLE001 - AI 失败必须可回退
            last_error = f"{type(exc).__name__}: {exc}"
            response = None
        if isinstance(response, dict) and response.get("ok"):
            body = _normalize_body(response.get("content") or "")
            if len(body) >= 40:
                return _truncate_body(body, max_chars), "ai"
            last_error = "AI 返回内容过短"
        elif isinstance(response, dict):
            last_error = str(response.get("error") or "AI 返回失败")
        else:
            last_error = last_error or "AI 返回非字典"
        if attempt + 1 < attempts:
            delay = float(kcfg.get("ai_retry_delay_seconds", 3) or 0)
            if delay > 0:
                sleep_fn(delay)
    print(f"[KnowledgePost] AI 生成失败，使用主题库兜底: {last_error or 'unknown'}")
    return _truncate_body(_fallback_body(topic), max_chars), "fallback"


def _apply_term_replacements(text: str, promo_cfg: dict) -> str:
    rules = promo_cfg.get("term_replacements")
    if not isinstance(rules, list):
        return text
    result = text
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        pattern = rule.get("pattern")
        replacement = rule.get("replacement")
        if not isinstance(pattern, str) or not pattern or not isinstance(replacement, str):
            continue
        try:
            result = re.sub(re.escape(pattern), lambda _m, r=replacement: r,
                            result, flags=re.IGNORECASE)
        except re.error:
            return text
    return result if result.strip() else text


def _build_dingtalk_sender(cfg: dict):
    """按现有 DingTalk 凭证优先级构建发送函数；未配置时返回 None。"""
    from src.notify import DingTalk

    notifier = DingTalk(cfg.get("dingtalk") or {})
    if not notifier.enabled or not notifier.webhook:
        return None
    return notifier.send


def _send_dingtalk(
    cfg: dict,
    content: str,
    *,
    send_fn: Callable[[str], bool] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> bool:
    """推送每日认知到钉钉；失败仅日志，不影响已发布推文。"""
    kcfg = cfg.get("knowledge_post") or {}
    if not bool(kcfg.get("dingtalk_enabled", True)):
        return False
    sender = send_fn
    if sender is None:
        sender = _build_dingtalk_sender(cfg)
        if sender is None:
            print("[KnowledgePost] 钉钉未配置 webhook，跳过推送")
            return False
    retries = max(0, min(3, int(kcfg.get("dingtalk_retries", 1) or 0)))
    delay = max(0.0, float(kcfg.get("dingtalk_retry_delay_seconds", 5) or 0))
    for attempt in range(retries + 1):
        try:
            if sender(content):
                print("[KnowledgePost] 钉钉推送成功")
                return True
        except Exception as exc:  # noqa: BLE001 - 钉钉失败不阻塞主流程
            print(f"[KnowledgePost] 钉钉推送异常: {type(exc).__name__}: {exc}")
        if attempt < retries and delay > 0:
            sleep_fn(delay)
    print("[KnowledgePost] 钉钉推送失败（不影响已发布推文）")
    return False


def _push_promo_event(record: dict) -> bool:
    """与 src.alpha._push_promo_event 同语义（独立实现，便于 cron 单跑）。"""
    import requests

    url = str(os.getenv("PROMO_EVENTS_URL", "") or "").strip()
    if not url:
        print("[KnowledgePost] PROMO_EVENTS_URL 未配置，无法推送")
        return False
    headers = {"Content-Type": "application/json"}
    token = str(os.getenv("PROMO_EVENTS_TOKEN", "") or "").strip()
    if token:
        headers["X-Webhook-Token"] = token
    try:
        resp = requests.post(url, json=record, headers=headers, timeout=15)
    except requests.RequestException as exc:
        print(f"[KnowledgePost] Promo 推送异常: {exc}")
        return False
    if not (200 <= resp.status_code < 300):
        print(f"[KnowledgePost] Promo 推送失败 HTTP {resp.status_code}: {resp.text[:200]}")
        return False
    try:
        body = resp.json()
    except ValueError:
        return True
    return bool(body.get("ok", True))


def publish_post(
    cfg: dict,
    content: str,
    post_no: int,
    *,
    push_fn: Callable[[dict], bool] | None = None,
    now: datetime | None = None,
) -> bool:
    promo_cfg = cfg.get("promo") or {}
    if not isinstance(promo_cfg, dict) or not promo_cfg.get("enabled", False) or not content:
        return False
    payload_text = _apply_term_replacements(content, promo_cfg)
    record = build_event("AlphaEngine", "alpha_post", {
        "ts": _utc_iso(now),
        "post_no": post_no,
        "content": payload_text,
        "valuation": None,
        "valuation_label": "",
    })
    sender = push_fn or _push_promo_event
    return bool(sender(record))


def _commit_state(state_path: str, state: dict, topic_idx: int, topic_count: int,
                  topic: dict, today: str, next_no: int, source: str, content: str,
                  timestamp: datetime, *, dingtalk_sent: bool) -> None:
    state["count"] = next_no
    state["topic_index"] = (topic_idx + 1) % max(1, topic_count)
    state["last_post_date"] = today
    state["last_posted_at"] = _utc_iso(timestamp)
    history = [item for item in state.get("history") or [] if isinstance(item, dict)]
    history.append({
        "date": today,
        "title": topic.get("title", ""),
        "category": topic.get("category", ""),
        "source": source,
        "chars": len(content),
        "posted_at": state["last_posted_at"],
        "dingtalk_sent": bool(dingtalk_sent),
    })
    state["history"] = history[-60:]
    if dingtalk_sent:
        state["last_dingtalk_date"] = today
        state["last_dingtalk_at"] = _utc_iso(timestamp)
    _save_state(state_path, state)


def run_once(
    cfg: dict,
    *,
    now: datetime | None = None,
    force: bool = False,
    dry_run: bool = False,
    client: Any = None,
    topics: list[dict] | None = None,
    push_fn: Callable[[dict], bool] | None = None,
    dingtalk_send_fn: Callable[[str], bool] | None = None,
    state_path: str | None = None,
    data_dir: str | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """执行一次每日知识推文；返回 status/reason/content/source 等。"""
    kcfg = cfg.get("knowledge_post") or {}
    if not bool(kcfg.get("enabled", True)):
        return {"status": "skipped", "reason": "knowledge_post disabled"}
    data_dir = data_dir or resolve_data_dir(cfg)
    state_path = state_path or _state_path(cfg, data_dir)
    state = _load_state(state_path)
    today = beijing_date(now)
    if not force and str(state.get("last_post_date") or "") == today:
        return {"status": "skipped", "reason": f"already posted for {today}"}

    topic_list = topics if topics is not None else TOPICS
    topic_idx, topic = _pick_topic(state, topic_list)
    recent_titles = [str(item.get("title") or "") for item in state.get("history") or []
                     if isinstance(item, dict) and item.get("title")]
    next_no = int(state.get("count") or 0) + 1
    body, source = _generate_body(cfg, topic, today, recent_titles, client=client, sleep_fn=sleep_fn)
    header = f"交易认知 No.{next_no} | {topic.get('title', '')}"
    content = f"{header}\n{body.strip()}".strip()
    max_content = int(kcfg.get("max_content_chars") or 520)
    if max_content > 0 and len(content) > max_content:
        body = _truncate_body(body, max(80, max_content - len(header) - 1))
        content = f"{header}\n{body}".strip()

    if dry_run:
        print(f"[KnowledgePost] DRY-RUN 日期={today} 主题={topic.get('title')} 来源={source} 字数={len(content)}")
        print(content)
        return {"status": "dry_run", "date": today, "topic": topic.get("title"),
                "source": source, "content": content, "next_no": next_no}

    publish_enabled = bool(kcfg.get("publish_enabled", True))
    dingtalk_enabled = bool(kcfg.get("dingtalk_enabled", True))
    timestamp = now or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)

    published = False
    dingtalk_sent = False

    if publish_enabled:
        retries = max(0, min(5, int(kcfg.get("publish_retries", 2) or 0)))
        delay = max(0.0, float(kcfg.get("publish_retry_delay_seconds", 5) or 0))
        for attempt in range(retries + 1):
            try:
                if publish_post(cfg, content, next_no, push_fn=push_fn, now=now):
                    published = True
                    break
            except Exception as exc:  # noqa: BLE001 - Promo 失败不崩
                print(f"[KnowledgePost] 推送异常: {type(exc).__name__}: {exc}")
            if attempt < retries and delay > 0:
                sleep_fn(delay)
        if not published:
            print(f"[KnowledgePost] 推送失败，未推进状态: 日期={today} 主题={topic.get('title')}")
            return {"status": "error", "reason": "publish failed", "date": today,
                    "topic": topic.get("title"), "content": content, "source": source}
        _commit_state(
            state_path, state, topic_idx, len(topic_list), topic, today,
            next_no, source, content, timestamp, dingtalk_sent=False)
        print(f"[KnowledgePost] 已推送 No.{next_no} | {topic.get('title')} | 来源={source} | 字数={len(content)} | 日期={today}")

        if not force and str(state.get("last_dingtalk_date") or "") == today:
            pass
        else:
            dingtalk_sent = _send_dingtalk(
                cfg, content, send_fn=dingtalk_send_fn, sleep_fn=sleep_fn)
            if dingtalk_sent:
                state["last_dingtalk_date"] = today
                state["last_dingtalk_at"] = _utc_iso(timestamp)
                _save_state(state_path, state)
    else:
        # 仅钉钉模式：不发布公开帖子；钉钉是主通道，失败则不推进状态以便重试
        if not dingtalk_enabled:
            return {"status": "error", "reason": "no output channel enabled",
                    "date": today, "topic": topic.get("title"),
                    "content": content, "source": source}
        print("[KnowledgePost] publish_enabled=false，跳过公开平台发布（仅钉钉）")
        dingtalk_sent = _send_dingtalk(
            cfg, content, send_fn=dingtalk_send_fn, sleep_fn=sleep_fn)
        if not dingtalk_sent:
            print(f"[KnowledgePost] 钉钉推送失败，未推进状态: 日期={today} 主题={topic.get('title')}")
            return {"status": "error", "reason": "dingtalk failed", "date": today,
                    "topic": topic.get("title"), "content": content, "source": source}
        _commit_state(
            state_path, state, topic_idx, len(topic_list), topic, today,
            next_no, source, content, timestamp, dingtalk_sent=True)
        print(f"[KnowledgePost] 已推送 No.{next_no} | {topic.get('title')} | 来源={source} | 字数={len(content)} | 日期={today}（钉钉）")

        # 兼容旧状态字段
        if state.get("last_dingtalk_date") != today:
            state["last_dingtalk_date"] = today
            state["last_dingtalk_at"] = _utc_iso(timestamp)
            _save_state(state_path, state)
    return {
        "status": "posted",
        "date": today,
        "post_no": next_no,
        "topic": topic.get("title"),
        "category": topic.get("category"),
        "source": source,
        "chars": len(content),
        "content": content,
        "dingtalk_sent": dingtalk_sent,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AlphaEngine 每日交易认知推文")
    parser.add_argument("--once", action="store_true", help="执行一次（cron 用）")
    parser.add_argument("--force", action="store_true", help="忽略当天已发检查")
    parser.add_argument("--dry-run", action="store_true", help="只生成不推送、不写状态")
    parser.add_argument("--status", action="store_true", help="查看知识推文状态")
    parser.add_argument("--config", default=None, help="配置文件路径")
    args = parser.parse_args(argv)
    load_workspace_env()
    cfg = load_config(args.config)
    data_dir = resolve_data_dir(cfg)
    state_path = _state_path(cfg, data_dir)
    if args.status:
        state = _load_state(state_path)
        next_idx, topic = _pick_topic(state, TOPICS)
        print(json.dumps({
            "count": state.get("count", 0),
            "last_post_date": state.get("last_post_date", ""),
            "last_posted_at": state.get("last_posted_at", ""),
            "next_topic": topic.get("title", ""),
            "next_topic_index": next_idx,
            "history_count": len(state.get("history") or []),
        }, ensure_ascii=False, indent=2))
        return 0
    result = run_once(
        cfg,
        force=args.force,
        dry_run=args.dry_run,
        state_path=state_path,
        data_dir=data_dir,
    )
    return 0 if result.get("status") in ("posted", "skipped", "dry_run") else 1


if __name__ == "__main__":
    raise SystemExit(main())
