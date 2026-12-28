"""周期锚（AHR999 → Alpha 参考值）与周期阶段/偏离检查。

用途：
- 给 AI 一个可复核的长期周期坐标（软锚，不是硬覆盖）：AHR999 与 Alpha 参考值对照；
- 给核心桶交易规则提供「AI raw valuation 与周期锚偏差」审计字段；
- 与 `cycle_alpha`（慢变量，见 valuation.smooth_cycle_alpha）一起构成周期概念的两层参考。

换算公式（2026-12-28 校准）：
    alpha_ref = 1 / (1 + (0.85 / AHR999) ** 2.3)
锚点：AHR999 0.30 → 0.08；0.45 → 0.19；0.85 → 0.50；1.20 → 0.69；1.50 → 0.79；2.00 → 0.88。
"""
from __future__ import annotations

import math
from typing import Any

ALPHA_REF_A0 = 0.85
ALPHA_REF_K = 2.3
ANCHOR_WITHIN_GAP = 0.10

CYCLE_PHASES = ("accumulation", "early_bull", "late_bull", "distribution", "bear", "unknown")

# 历史周期锚（AHR999 → alpha_ref；数据：Binance BTC 日线 2017-08 起，200 日均线预热后 2018-03 起）
HISTORICAL_CYCLE_ANCHORS = (
    {"label": "2018-12 熊底", "date": "2018-12-15", "ahr999": 0.27},
    {"label": "2020-03 新冠底", "date": "2020-03-13", "ahr999": 0.30},
    {"label": "2021-04 顶", "date": "2021-04-14", "ahr999": 6.93},
    {"label": "2021-11 顶", "date": "2021-11-10", "ahr999": 3.49},
    {"label": "2022-06 底", "date": "2022-06-18", "ahr999": 0.26},
    {"label": "2022-11 底", "date": "2022-11-21", "ahr999": 0.27},
    {"label": "2024-03 阶段顶", "date": "2024-03-14", "ahr999": 1.85},
    {"label": "2025-01 阶段顶", "date": "2025-01-20", "ahr999": 1.44},
    {"label": "2026-12 底", "date": "2026-12-22", "ahr999": 0.18},
)

_PHASE_CODE_MAP = {
    4: "bear",
    3: "distribution",
    2: "early_bull",
    1: "early_bull",
    0: "unknown",
}


def alpha_from_ahr999(value: Any, *, a0: float = ALPHA_REF_A0, k: float = ALPHA_REF_K) -> float | None:
    """AHR999 → Alpha 参考值（0~1，越小越低估）；非法/非正值返回 None。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    try:
        exponent = float(k) * math.log(number / float(a0))
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if exponent >= 60:
        return 1.0
    if exponent <= -60:
        return 0.0
    return round(1.0 / (1.0 + math.exp(-exponent)), 4)


def phase_hint_from_cycle_context(cycle_context: Any) -> dict[str, Any] | None:
    """从日线周期上下文 phase 取周期阶段提示（确定性，不依赖 AI）。"""
    if not isinstance(cycle_context, dict):
        return None
    phase = cycle_context.get("phase")
    if not isinstance(phase, dict):
        return None
    try:
        code = int(phase.get("code"))
    except (TypeError, ValueError):
        code = 0
    label = str(phase.get("label") or "")
    mapped = _PHASE_CODE_MAP.get(code, "unknown")
    if code == 1 and "顶部" in label:
        mapped = "late_bull"
    if code == 2:
        mapped = "early_bull"
    return {"code": code, "label": label, "phase": mapped}


def build_cycle_anchor(market_state: Any, *, a0: float = ALPHA_REF_A0, k: float = ALPHA_REF_K) -> dict[str, Any]:
    """根据 market_state 里的 AHR999（market_reference）与 cycle_context 生成周期锚块。"""
    state = market_state if isinstance(market_state, dict) else {}
    ref = (state.get("market_reference") or {}).get("ahr999") or {}
    available = bool(ref.get("available"))
    raw_value = ref.get("value") if available else None
    alpha_ref = alpha_from_ahr999(raw_value, a0=a0, k=k) if available else None
    anchors = []
    for item in HISTORICAL_CYCLE_ANCHORS:
        computed = alpha_from_ahr999(item["ahr999"], a0=a0, k=k)
        anchors.append({
            "label": item["label"],
            "date": item["date"],
            "ahr999": item["ahr999"],
            "alpha_ref": computed,
        })
    phase_hint = phase_hint_from_cycle_context(state.get("cycle_context"))
    anchor: dict[str, Any] = {
        "available": bool(available and alpha_ref is not None),
        "alpha_ref": alpha_ref,
        "ahr999": raw_value,
        "as_of": ref.get("as_of"),
        "stale": bool(ref.get("stale")),
        "method": f"alpha_ref = sigmoid({k:g} * ln(AHR999 / {a0:g}))",
        "cycle_phase_hint": phase_hint,
        "historical_anchors": anchors,
    }
    if not available:
        anchor["error"] = str(ref.get("error") or "AHR999 不可用")
    return anchor


def compare_to_anchor(alpha_value: Any, alpha_ref: Any, *, within_gap: float = ANCHOR_WITHIN_GAP) -> dict[str, Any] | None:
    """计算 raw valuation 与周期锚的偏差/检查结果（below/within/above）。"""
    try:
        alpha = float(alpha_value)
        ref = float(alpha_ref)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(alpha) and math.isfinite(ref)):
        return None
    gap = round(alpha - ref, 4)
    if gap < -within_gap:
        check = "below"
    elif gap > within_gap:
        check = "above"
    else:
        check = "within"
    return {"alpha": round(alpha, 4), "alpha_ref": round(ref, 4), "gap": gap, "check": check}


def normalize_cycle_phase(value: Any) -> str:
    """归一 AI 输出的 cycle_phase；未知/缺失 → unknown。"""
    text = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "accumulate": "accumulation",
        "accumulating": "accumulation",
        "bull": "early_bull",
        "earlybull": "early_bull",
        "latebull": "late_bull",
        "distribution": "distribution",
        "distribute": "distribution",
        "bear": "bear",
        "bearish": "bear",
        "unknown": "unknown",
    }
    text = aliases.get(text, text)
    return text if text in CYCLE_PHASES else "unknown"


def format_cycle_anchor(anchor: Any) -> str:
    """渲染周期锚 prompt 小节；不可用时返回空字符串。"""
    if not isinstance(anchor, dict) or not anchor:
        return ""
    lines = ["## 周期锚 (AHR999 → Alpha 参考，只作软锚/交叉验证)"]
    if anchor.get("available"):
        ref_text = f"{float(anchor['alpha_ref']):.2f}" if anchor.get("alpha_ref") is not None else "?"
        ahr_text = f"{float(anchor['ahr999']):.3f}" if anchor.get("ahr999") is not None else "?"
        stale_text = " | 数据可能过期" if anchor.get("stale") else ""
        lines.append(
            f"- 本轮周期参考 Alpha≈**{ref_text}**（AHR999={ahr_text}，as_of {anchor.get('as_of') or '?'}{stale_text}）；"
            f"换算：{anchor.get('method') or 'n/a'}"
        )
    else:
        lines.append(f"- 周期锚不可用（{anchor.get('error') or 'AHR999 缺失'}），本轮仅参考其它证据")
    hint = anchor.get("cycle_phase_hint")
    if isinstance(hint, dict):
        lines.append(
            f"- 日线周期阶段提示：{hint.get('label') or '?'} (code={hint.get('code')}, 映射={hint.get('phase') or 'unknown'})"
        )
    anchors = anchor.get("historical_anchors") or []
    if anchors:
        parts = []
        for item in anchors:
            val = item.get("alpha_ref")
            parts.append(f"{item.get('label')} AHR={item.get('ahr999')}→α={val:.2f}" if val is not None else str(item.get("label")))
        lines.append("- 历史锚: " + "；".join(parts))
    lines.append(
        "- 用法：参考锚是**软锚**，不是硬覆盖；若你的 valuation 与参考锚偏离超过 0.10（或跨档），"
        "必须在 valuation_evidence 与 confidence_reason 说明依据；证据中性时不要为了贴近参考锚强行改分。"
    )
    lines.append(
        "- 输出要求：在 JSON 中给出 `cycle_phase`（accumulation|early_bull|late_bull|distribution|bear|unknown）"
        "与 `cycle_anchor_check`（{alpha_ref, check: below|within|above, reason}）。"
    )
    return "\n".join(lines) + "\n"
