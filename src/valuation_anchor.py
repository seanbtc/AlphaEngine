"""估值锚 + 校准（AlphaEngine 框架层，不产生交易信号）.

定位
----
- 当前 AlphaEngine 由 AI 直接输出 0–1 估值；本模块用确定性链上/价格/情绪数据
  计算一个 **慢周期估值先验**（anchor），用于：
  1) 影子对照：记录 AI vs anchor 的分歧，不改变 AI 估值；
  2) 校准（可选）：blend/clamp，默认关闭（mode=shadow）；
  3) 置信度：数据覆盖不足/分歧过大时把 confidence 降为 low。
- 不是策略：没有入场/出场/仓位，不读订单，不下单。

口径
----
- 0 = 最便宜，1 = 最贵；与 AlphaEngine 估值方向一致。
- 各分量缺失时按剩余权重归一化；覆盖率 < min_coverage → 不可用。
"""
from __future__ import annotations

import math
from typing import Any

DEFAULT_WEIGHTS = {
    "onchain": 0.50,
    "ma": 0.20,
    "ahr999": 0.20,
    "fng": 0.10,
}


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _cfg_weights(cfg: dict) -> dict[str, float]:
    raw = (cfg or {}).get("weights")
    if not isinstance(raw, dict):
        return dict(DEFAULT_WEIGHTS)
    weights = {}
    for key, value in raw.items():
        number = _num(value)
        if number is not None and number > 0:
            weights[str(key)] = number
    return weights or dict(DEFAULT_WEIGHTS)


def compute_anchor(*, onchain: dict | None = None,
                   ma200: dict | None = None,
                   market_reference: dict | None = None,
                   cfg: dict | None = None) -> dict[str, Any]:
    """计算 0–1 估值锚；失败/覆盖不足返回 available=False，不抛出。"""
    cfg = cfg or {}
    weights = _cfg_weights(cfg)
    components: dict[str, dict[str, Any]] = {}

    onchain = onchain or {}
    if onchain.get("available") and _num(onchain.get("score")) is not None:
        components["onchain"] = {
            "value": _clamp(float(_num(onchain.get("score")))),
            "weight": weights.get("onchain", 0.0),
            "as_of": onchain.get("as_of"),
            "stale": bool(onchain.get("stale")),
        }

    ma200 = ma200 or {}
    ma_dist = _num(ma200.get("dist_pct"))
    if ma_dist is not None:
        scale = _num(cfg.get("ma_scale")) or 2.0
        components["ma"] = {
            "value": _clamp(0.5 + (ma_dist / 100.0) * float(scale)),
            "weight": weights.get("ma", 0.0),
            "as_of": ma200.get("as_of"),
            "stale": False,
        }

    reference = market_reference or {}
    ahr = reference.get("ahr999") or {}
    ahr_value = _num(ahr.get("value")) if ahr.get("available") else None
    if ahr_value is not None:
        scale = _num(cfg.get("ahr_scale")) or 2.0
        components["ahr999"] = {
            "value": _clamp(ahr_value / max(1e-9, float(scale))),
            "weight": weights.get("ahr999", 0.0),
            "as_of": ahr.get("as_of"),
            "stale": bool(ahr.get("stale")),
        }

    fng = reference.get("fear_greed") or {}
    fng_value = _num(fng.get("value")) if fng.get("available") else None
    if fng_value is not None:
        components["fng"] = {
            "value": _clamp(fng_value / 100.0),
            "weight": weights.get("fng", 0.0),
            "as_of": fng.get("as_of"),
            "stale": bool(fng.get("stale")),
        }

    total_weight = sum(float(item["weight"]) for item in components.values())
    total_possible = sum(float(value) for value in weights.values()) or 1.0
    coverage = total_weight / total_possible if total_possible else 0.0
    coverage = _clamp(coverage)
    if total_weight <= 0:
        return {
            "available": False,
            "error": "没有可用的锚分量",
            "components": {},
            "coverage": 0.0,
        }
    anchor = sum(float(item["value"]) * float(item["weight"]) for item in components.values())
    anchor = _clamp(anchor / total_weight)
    min_coverage = _num(cfg.get("min_coverage")) or 0.5
    available = coverage >= float(min_coverage)
    stale = any(item.get("stale") for item in components.values())
    as_of = next((item.get("as_of") for item in components.values()
                  if item.get("as_of")), None)
    return {
        "available": available,
        "value": round(anchor, 4) if available else None,
        "coverage": round(coverage, 4),
        "stale": bool(stale),
        "as_of": as_of,
        "components": components,
        "weights": weights,
        "min_coverage": float(min_coverage),
    }


def calibrate_valuation(ai_value, *, anchor: dict | None,
                        cfg: dict | None = None,
                        ai_confidence: str = "low") -> dict[str, Any]:
    """按 mode 校准 AI 估值；shadow 只记录不改变 value。"""
    cfg = cfg or {}
    mode = str(cfg.get("mode") or "audit").strip().lower()
    raw_conf = str(ai_confidence or "low").strip().lower()
    if raw_conf not in ("high", "medium", "low"):
        raw_conf = "low"
    try:
        ai = float(ai_value)
    except (TypeError, ValueError):
        return {"available": False, "error": "AI 估值非法", "mode": mode}
    anchor_value = _num((anchor or {}).get("value"))
    if not anchor or not anchor.get("available") or anchor_value is None:
        return {
            "available": False,
            "error": "锚不可用",
            "mode": mode,
            "ai": round(ai, 4),
            "value": round(ai, 4),
            "confidence": raw_conf,
        }

    divergence = abs(ai - anchor_value)
    threshold = _num(cfg.get("divergence_threshold")) or 0.25
    ai_weight = _num(cfg.get("blend_ai_weight"))
    ai_weight = 0.6 if ai_weight is None else _clamp(float(ai_weight))
    band = _num(cfg.get("clamp_band"))
    band = 0.25 if band is None else max(0.0, float(band))
    blend = _clamp(ai_weight * ai + (1.0 - ai_weight) * anchor_value)
    clamp_value = _clamp(ai, anchor_value - band, anchor_value + band)

    if mode == "blend":
        final = blend
        status = "applied"
    elif mode == "clamp":
        final = clamp_value
        status = "applied"
    elif mode == "off":
        final = ai
        status = "off"
    else:
        mode = "audit"
        final = ai
        status = "audit"

    low_quality = bool((anchor or {}).get("stale")) or float((anchor or {}).get("coverage") or 0) < float(
        (anchor or {}).get("min_coverage") or 0.5)
    confidence = "low" if (divergence > float(threshold) or low_quality) else raw_conf
    return {
        "available": True,
        "mode": mode,
        "status": status,
        "ai": round(ai, 4),
        "anchor": round(anchor_value, 4),
        "blend": round(blend, 4),
        "clamp": round(clamp_value, 4),
        "value": round(final, 4),
        "divergence": round(divergence, 4),
        "divergence_threshold": float(threshold),
        "confidence": confidence,
        "anchor_coverage": (anchor or {}).get("coverage"),
        "anchor_stale": bool((anchor or {}).get("stale")),
    }


def summarize_anchor(anchor: dict | None) -> dict:
    if not anchor:
        return {"available": False}
    return {
        "available": bool(anchor.get("available")),
        "value": anchor.get("value"),
        "coverage": anchor.get("coverage"),
        "stale": bool(anchor.get("stale")),
        "as_of": anchor.get("as_of"),
        "components": {
            key: {"value": item.get("value"), "weight": item.get("weight")}
            for key, item in (anchor.get("components") or {}).items()
        },
    }


def format_anchor_context(anchor: dict | None) -> str:
    """仅当 prompt_inject=true 时使用；默认不注入，避免改变现有 AI 行为。"""
    if not anchor or not anchor.get("available"):
        return ""
    components = anchor.get("components") or {}

    def _fmt(key: str) -> str:
        item = components.get(key) or {}
        value = _num(item.get("value"))
        return "?" if value is None else f"{value:.2f}"

    return (
        "## 估值锚（慢周期先验，辅助参考）\n"
        f"- anchor: {anchor.get('value')}（0=最便宜，1=最贵）｜覆盖 {anchor.get('coverage')}｜"
        f"as_of {anchor.get('as_of') or '?'}\n"
        f"- 分量：链上 {_fmt('onchain')}｜200MA {_fmt('ma')}｜AHR999 {_fmt('ahr999')}｜"
        f"F&G {_fmt('fng')}\n"
        "- 该锚是 1–2 年慢周期估值先验，不构成短期方向；与 AI 估值分歧大时在 evidence 说明。\n"
    )
