"""链上定量上下文（只读，失败不阻塞主流程）.

数据由 ``research/alpha_onchain`` 生成：
``KlinesData/FACTORS/1d/onchain/btc_onchain.csv.gz``。
本模块只用标准库读取最后一行，避免给 AlphaEngine 增加 pandas 依赖。

用途：把 MVRV/SOPR/NUPL/盈利供应占比等日频链上指标作为 AI 的
“定量锚点”，而不是让 AI 从推文里猜。默认 ``enabled=false``；
关闭时不影响任何现有行为。
"""
from __future__ import annotations

import csv
import gzip
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]  # investment/（AlphaEngine 的上一级）
_DEFAULT_PATH = _REPO_ROOT / "KlinesData" / "FACTORS" / "1d" / "onchain" / "btc_onchain.csv.gz"

_FLOAT_FIELDS = (
    "price", "mvrv", "mvrv_z", "nupl", "sopr", "sth_sopr", "lth_sopr",
    "supply_profit_pct", "utxo_profit_pct", "realized_price",
    "exchange_netflow_usd", "profit_rsi30", "sth_sopr_dev30",
    "sth_sopr_z30", "nupl_vol30", "onchain_score", "sma200",
    "price_to_sma200", "sma200_slope_30d",
)


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _bool(value) -> bool:
    return str(value or "").strip().lower() in ("true", "1", "yes", "y")


def _resolve_path(cfg: dict | None) -> Path:
    raw = (cfg or {}).get("source_path")
    if not raw:
        return _DEFAULT_PATH
    path = Path(str(raw)).expanduser()
    if path.is_absolute():
        return path
    return (_REPO_ROOT / path).resolve()


def read_last_row(path: Path) -> dict[str, str] | None:
    """读取 gzip CSV 的最后一行（只保留一行内存，适合服务周期调用）。"""
    try:
        with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
            reader = csv.DictReader(handle)
            last = None
            for row in reader:
                last = row
            return last
    except (OSError, EOFError, ValueError):
        return None


def load_onchain_context(cfg: dict | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    """读取最新链上快照；失败/缺失/非法返回 available=False，绝不抛出。"""
    cfg = cfg or {}
    path = _resolve_path(cfg)
    row = read_last_row(path)
    if not row:
        return {"available": False, "error": f"链上数据不可用: {path}", "source": str(path)}
    as_of_text = str(row.get("date") or "").strip()
    try:
        as_of = datetime.fromisoformat(as_of_text).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return {"available": False, "error": "链上数据 date 非法", "source": str(path)}

    stale_hours = float(cfg.get("stale_hours", 48) or 48)
    current = now or datetime.now(timezone.utc)
    age_hours = max(0.0, (current - as_of).total_seconds() / 3600.0)
    metrics = {field: _num(row.get(field)) for field in _FLOAT_FIELDS}
    score = metrics.get("onchain_score")
    regime = str(row.get("regime") or "").strip().upper()
    return {
        "available": score is not None and bool(regime),
        "as_of": as_of_text,
        "age_hours": round(age_hours, 2),
        "stale": age_hours > stale_hours,
        "source": str(path),
        "metrics": metrics,
        "score": score,
        "regime": regime,
        "goldilocks": _bool(row.get("goldilocks")),
        "score_band": _score_band(score, cfg),
        "error": None,
    }


def _score_band(score: float | None, cfg: dict) -> str:
    if score is None:
        return ""
    cheap = float(cfg.get("score_cheap", 0.25) or 0.25)
    expensive = float(cfg.get("score_expensive", 0.75) or 0.75)
    if score <= cheap:
        return "cheap"
    if score >= expensive:
        return "expensive"
    return "neutral"


def format_onchain_context(context: dict | None) -> str:
    """渲染为 prompt 的紧凑段落；不可用/未提供时返回空串。"""
    if not context or not context.get("available"):
        return ""
    metrics = context.get("metrics") or {}

    def _fmt(key: str, digits: int = 4) -> str:
        value = metrics.get(key)
        if value is None:
            return "?"
        return f"{value:.{digits}g}"

    def _pct(key: str, digits: int = 2) -> str:
        value = metrics.get(key)
        if value is None:
            return "?"
        return f"{value * 100.0:.{digits}f}%"

    stale = " | **数据已过期**" if context.get("stale") else ""
    gold = "是" if context.get("goldilocks") else "否"
    lines = [
        "## 链上定量锚点（日频，辅助参考，不单独构成结论）",
        f"- as_of: {context.get('as_of')} | 状态: {context.get('regime') or '?'} | "
        f"Goldilocks: {gold}{stale}",
        f"- MVRV: {_fmt('mvrv')} | MVRV Z: {_fmt('mvrv_z', 3)} | NUPL: {_fmt('nupl', 3)} | "
        f"SOPR: {_fmt('sopr')} | STH-SOPR: {_fmt('sth_sopr')}",
        f"- 盈利供应占比: {_fmt('supply_profit_pct', 4)}% | 盈利供应 RSI30: "
        f"{_fmt('profit_rsi30', 3)} | STH-SOPR 30日偏离: {_pct('sth_sopr_dev30')} | "
        f"链上分数: {_fmt('onchain_score', 3)}（0=最便宜，1=最贵）",
        "- 使用规则: 链上分数/状态是量化参考；若 AI 估值与链上分数方向明显冲突"
        "（>0.25），必须在 valuation_evidence 说明原因，并把 valuation_confidence 降为 low。"
        "不要仅凭链上数据给出 <0.20 / >0.80 的极端值，仍需多维证据。",
    ]
    return "\n".join(lines) + "\n"


def summarize_for_state(context: dict | None) -> dict:
    """给 state.json / Web 展示的紧凑摘要。"""
    if not context or not context.get("available"):
        return {"available": False, "error": (context or {}).get("error")}
    metrics = context.get("metrics") or {}
    return {
        "available": True,
        "as_of": context.get("as_of"),
        "stale": bool(context.get("stale")),
        "regime": context.get("regime"),
        "score": context.get("score"),
        "score_band": context.get("score_band"),
        "goldilocks": bool(context.get("goldilocks")),
        "mvrv_z": metrics.get("mvrv_z"),
        "nupl": metrics.get("nupl"),
        "sopr": metrics.get("sopr"),
        "sth_sopr": metrics.get("sth_sopr"),
        "supply_profit_pct": metrics.get("supply_profit_pct"),
    }


def collect_onchain_context(*, now: datetime | None = None, cfg: dict | None = None) -> dict:
    """供 alpha.py 注入的 provider（签名兼容 market_reference 风格）。"""
    return load_onchain_context(cfg, now=now)


def main(argv=None) -> int:
    """`python3 -m src.onchain_context [--json]`：只读打印最新链上上下文。"""
    import argparse
    import json

    parser = argparse.ArgumentParser(description="AlphaEngine 链上上下文（只读）")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--stale-hours", type=float, default=None)
    args = parser.parse_args(argv)
    cfg = {}
    if args.stale_hours is not None:
        cfg["stale_hours"] = args.stale_hours
    context = load_onchain_context(cfg)
    if args.json:
        print(json.dumps(context, ensure_ascii=False, indent=2, default=str))
    else:
        text = format_onchain_context(context)
        print(text.strip() if text else f"链上上下文不可用: {context.get('error')}")
    return 0 if context.get("available") else 1


if __name__ == "__main__":
    raise SystemExit(main())
