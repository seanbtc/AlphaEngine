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

# 自算投降指数（透明 proxy，0–100，越高越接近投降/卖方耗尽）。
# 权重合计 100；缺失项按可用权重归一，不引入未来数据。
CAPITULATION_WEIGHTS = {
    "mvrv_z": 25,
    "nupl": 20,
    "supply_profit_pct": 20,
    "price_to_sma200": 15,
    "sth_sopr": 10,
    "profit_rsi30": 10,
}


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def compute_capitulation_index(metrics: dict | None) -> dict[str, Any]:
    """基于当前链上原始指标的透明投降压力代理（0–100）。

    仅作为 AI 评审的辅助数据，不直接改 valuation，不作硬闸门。
    每个组件映射为 0–1（越 1 越接近投降），按固定权重合成并按可用项归一。
    """
    m = metrics or {}

    def _value(key: str) -> float | None:
        raw = m.get(key)
        if raw is None:
            return None
        value = _num(raw)
        return value

    components: dict[str, float] = {}
    details: dict[str, dict[str, float | None]] = {}

    def add(name: str, raw_value: float | None, score: float | None, weight: int) -> None:
        if raw_value is None or score is None or not math.isfinite(score):
            return
        components[name] = round(score * weight, 4)
        details[name] = {"weight": float(weight), "raw": round(raw_value, 6),
                         "score": round(score, 4)}

    mvrv_z = _value("mvrv_z")
    if mvrv_z is not None:
        add("mvrv_z", mvrv_z, _clamp01((1.0 - mvrv_z) / 2.0), 25)
    nupl = _value("nupl")
    if nupl is not None:
        add("nupl", nupl, _clamp01((0.1 - nupl) / 0.3), 20)
    supply_profit = _value("supply_profit_pct")
    if supply_profit is not None:
        add("supply_profit_pct", supply_profit,
            _clamp01((70.0 - supply_profit) / 50.0), 20)
    price_to_sma = _value("price_to_sma200")
    if price_to_sma is not None:
        add("price_to_sma200", price_to_sma, _clamp01(-price_to_sma / 0.35), 15)
    sth_sopr = _value("sth_sopr")
    if sth_sopr is not None:
        add("sth_sopr", sth_sopr, _clamp01((1.0 - sth_sopr) / 0.10), 10)
    profit_rsi = _value("profit_rsi30")
    if profit_rsi is not None:
        add("profit_rsi30", profit_rsi, _clamp01((55.0 - profit_rsi) / 25.0), 10)

    available_weight = sum(float(details[name]["weight"]) for name in details)
    if available_weight <= 0:
        return {"index": None, "label": "", "components": {}}
    weighted = sum(components[name] for name in components)
    index = round(100.0 * weighted / available_weight, 2)
    if index >= 80:
        label = "极高"
    elif index >= 60:
        label = "高"
    elif index >= 40:
        label = "中等"
    else:
        label = "低"
    return {
        "index": index,
        "label": label,
        "weight_used": int(round(available_weight)),
        "components": details,
    }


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
    capitulation = compute_capitulation_index(metrics)
    score = metrics.get("onchain_score")
    regime = str(row.get("regime") or "").strip().upper()
    return {
        "available": score is not None and bool(regime),
        "prompt_include_scores": bool((cfg or {}).get("prompt_include_scores", False)),
        "as_of": as_of_text,
        "age_hours": round(age_hours, 2),
        "stale": age_hours > stale_hours,
        "source": str(path),
        "metrics": metrics,
        "capitulation_index": capitulation.get("index"),
        "capitulation_label": capitulation.get("label") or "",
        "capitulation_components": capitulation.get("components") or {},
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
    """渲染为 prompt 的紧凑段落；不可用/未提供时返回空串。

    默认只给 **原始指标/透明派生指标**，不注入综合评分、regime、Goldilocks 或权重；
    这些研究标签仍保存在 state/审计中，但不参与 AI 判断。
    """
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

    def _money(key: str) -> str:
        value = metrics.get(key)
        if value is None:
            return "?"
        sign = "-" if value < 0 else ""
        amount = abs(value)
        if amount >= 1e9:
            return f"{sign}${amount / 1e9:.2f}B"
        if amount >= 1e6:
            return f"{sign}${amount / 1e6:.1f}M"
        return f"{sign}${amount:,.0f}"

    stale = " | **数据已过期**" if context.get("stale") else ""
    lines = [
        "## 链上日频数据（原始指标，供 AI 独立评估）",
        f"- as_of: {context.get('as_of')}{stale}",
        f"- MVRV: {_fmt('mvrv')} | MVRV Z: {_fmt('mvrv_z', 3)} | NUPL: {_fmt('nupl', 3)} | "
        f"SOPR: {_fmt('sopr')} | STH-SOPR: {_fmt('sth_sopr')} | LTH-SOPR: {_fmt('lth_sopr')}",
        f"- Realized Price: {_money('realized_price')} | 盈利供应占比: {_fmt('supply_profit_pct', 4)}% | "
        f"UTXO 盈利占比: {_fmt('utxo_profit_pct', 4)}% | 交易所净流: {_money('exchange_netflow_usd')}",
        f"- 盈利供应 RSI30: {_fmt('profit_rsi30', 3)} | STH-SOPR 30日偏离: {_pct('sth_sopr_dev30')} | "
        f"STH-SOPR z30: {_fmt('sth_sopr_z30', 3)} | NUPL 30日波动: {_fmt('nupl_vol30', 3)}",
        f"- 价格/200MA 偏离: {_pct('price_to_sma200')}",
    ]
    cap_index = context.get("capitulation_index")
    if cap_index is not None:
        lines.append(
            f"- 投降指数（自算 proxy，0–100，越高越接近投降/卖方耗尽）: "
            f"{float(cap_index):.1f} · {context.get('capitulation_label') or '—'}"
            "（权重：MVRV-Z 25 / NUPL 20 / 盈利供应 20 / 200MA偏离 15 / "
            "STH-SOPR 10 / 盈利RSI30 10；缺失项按可用权重归一；仅辅助参考）"
        )
    lines.append(
        "- 说明：以上为原始或透明派生指标与自算投降 proxy；本块不提供研究综合评分/regime/Goldilocks 标签，"
        "由 AI 结合推文与外部参考独立判断（投降指数不直接决定估值/不作用于交易闸门）。"
    )
    if cap_index is not None:
        lines.append(
            "- 投降指数历史解读：≥80 极端投降（历史多接近周期底）；60–80 高位压力"
            "（可能钝化或二次探底）；40–60 中等；<40 低。不同平台口径不可直接比较，"
            "高分表示卖方接近耗尽但不代表立即反转。"
        )
    if context.get("prompt_include_scores"):
        gold = "是" if context.get("goldilocks") else "否"
        lines.append(
            f"- 研究标签（非 AI 权重，仅参考）：链上分数 {_fmt('onchain_score', 3)} | "
            f"regime {context.get('regime') or '?'} | Goldilocks {gold}"
        )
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
        "capitulation_index": context.get("capitulation_index"),
        "capitulation_label": context.get("capitulation_label"),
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
    try:
        from src.config_loader import load_config
        cfg = dict(load_config().get("onchain_context") or {})
    except Exception:  # noqa: BLE001 - CLI 无配置时回退默认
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
