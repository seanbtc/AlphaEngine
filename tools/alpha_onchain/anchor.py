"""估值锚（valuation anchor）研究与历史评估。

定位
----
- **不是交易策略**：不产生入场/出场，只回答“当前市场相对历史贵还是便宜”。
- 输入：链上分数（MVRV/NUPL/盈利供应/STH-SOPR）、200DMA 偏离、AHR999、F&G。
- 输出：0–1 锚值（0=最便宜，1=最贵）+ 分量/覆盖率，供 AlphaEngine 作先验/影子对照。

PIT
---
- 链上/价格数据在 D 日结束后形成，D+1 可用；评估时把锚整体 `shift(1)` 再与远期收益对齐。
- AHR999/F&G 为日频外部数据，本模块按同一日对齐；实盘应再滞后 1 天（与 factors 层一致）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

import numpy as np
import pandas as pd

from . import dataset

ROOT = Path(__file__).resolve().parents[3]
AHR999_PATH = ROOT / "KlinesData" / "FACTORS" / "1d" / "val_ahr999.csv.gz"
FNG_PATH = ROOT / "KlinesData" / "FACTORS" / "raw" / "fear_greed.csv.gz"


@dataclass(frozen=True)
class AnchorConfig:
    weights: Mapping[str, float] = field(default_factory=lambda: {
        "onchain": 0.50,
        "ma": 0.20,
        "ahr999": 0.20,
        "fng": 0.10,
    })
    ma_scale: float = 2.0       # price_to_sma200=+50% → 1.0；-50% → 0.0
    ahr_scale: float = 2.0      # AHR999=2.0 → 1.0
    min_coverage: float = 0.5   # 可用权重低于此值 → 不可用


def _num(series: pd.Series | None, index: pd.Index) -> pd.Series:
    if series is None:
        return pd.Series(np.nan, index=index, dtype="float64")
    return pd.to_numeric(series.reindex(index), errors="coerce")


def load_ahr999() -> pd.Series | None:
    if not AHR999_PATH.exists():
        return None
    try:
        frame = pd.read_csv(AHR999_PATH, index_col=0)
    except (OSError, ValueError):
        return None
    column = "MARKET" if "MARKET" in frame.columns else frame.columns[0]
    series = pd.to_numeric(frame[column], errors="coerce").dropna()
    series.index = pd.to_datetime(series.index).tz_localize(None)
    return series.sort_index()


def load_fng() -> pd.Series | None:
    if not FNG_PATH.exists():
        return None
    try:
        frame = pd.read_csv(FNG_PATH, index_col=0)
    except (OSError, ValueError):
        return None
    column = "fng" if "fng" in frame.columns else frame.columns[0]
    series = pd.to_numeric(frame[column], errors="coerce").dropna()
    series.index = pd.to_datetime(series.index).tz_localize(None)
    return series.sort_index()


def compute_anchor(df: pd.DataFrame, *,
                   ahr999: pd.Series | None = None,
                   fng: pd.Series | None = None,
                   cfg: AnchorConfig | None = None) -> pd.DataFrame:
    """计算每日锚值与分量；缺失分量按剩余权重重新归一化。"""
    cfg = cfg or AnchorConfig()
    index = pd.DatetimeIndex(df.index)
    components = pd.DataFrame(index=index)
    components["onchain"] = _num(df.get("onchain_score"), index).clip(0, 1)
    price_to_sma = _num(df.get("price_to_sma200"), index)
    components["ma"] = (0.5 + price_to_sma * float(cfg.ma_scale)).clip(0, 1)
    ahr = _num(ahr999, index)
    components["ahr999"] = (ahr / float(cfg.ahr_scale)).clip(0, 1)
    fear_greed = _num(fng, index)
    components["fng"] = (fear_greed / 100.0).clip(0, 1)

    values = pd.Series(0.0, index=index, dtype="float64")
    weight_sum = pd.Series(0.0, index=index, dtype="float64")
    for name, weight in cfg.weights.items():
        if name not in components.columns:
            continue
        available = components[name].notna()
        values = values.add(components[name].fillna(0.0) * float(weight), fill_value=0.0)
        weight_sum = weight_sum.add(available.astype(float) * float(weight), fill_value=0.0)
    coverage = weight_sum / max(1e-9, sum(float(v) for v in cfg.weights.values()))
    anchor = (values / weight_sum.replace(0, np.nan)).clip(0, 1)
    anchor = anchor.where(coverage >= float(cfg.min_coverage))
    out = components.copy()
    out["anchor"] = anchor
    out["coverage"] = coverage
    out["available"] = anchor.notna()
    return out


def forward_returns(price: pd.Series, horizon: int) -> pd.Series:
    """D 日收盘 → D+h 收盘的收益（与 anchor.shift(1) 配对使用）。"""
    values = pd.to_numeric(price, errors="coerce")
    return values.shift(-horizon) / values - 1.0


def _rank_ic(anchor: pd.Series, forward: pd.Series) -> dict:
    joined = pd.concat([anchor.rename("anchor"), forward.rename("fwd")], axis=1).dropna()
    n = len(joined)
    if n < 30:
        return {"n": n, "ic": None, "t": None}
    ic = float(joined["anchor"].rank().corr(joined["fwd"].rank()))
    t = None
    if ic is not None and abs(ic) < 1.0:
        t = float(ic * np.sqrt((n - 2) / max(1e-12, 1.0 - ic * ic)))
    return {"n": int(n), "ic": ic, "t": t}


def decile_table(anchor: pd.Series, forward: pd.Series, buckets: int = 10) -> pd.DataFrame:
    joined = pd.concat([anchor.rename("anchor"), forward.rename("fwd")], axis=1).dropna()
    if len(joined) < buckets * 10:
        return pd.DataFrame()
    try:
        joined["bucket"] = pd.qcut(joined["anchor"], buckets, labels=False, duplicates="drop")
    except ValueError:
        return pd.DataFrame()
    grouped = joined.groupby("bucket")["fwd"]
    table = pd.DataFrame({
        "n": grouped.size(),
        "mean_fwd": grouped.mean(),
        "median_fwd": grouped.median(),
        "win_rate": grouped.apply(lambda values: float((values > 0).mean())),
    })
    table["mean_fwd_pct"] = table["mean_fwd"] * 100.0
    return table


def evaluate_anchor(df: pd.DataFrame, *,
                    ahr999: pd.Series | None = None,
                    fng: pd.Series | None = None,
                    cfg: AnchorConfig | None = None,
                    horizons: tuple[int, ...] = (30, 90, 180, 365, 730)) -> dict:
    """评估锚的排序能力：rank IC、分桶收益、单调性。

    预期符号：anchor 越高（越贵）→ 未来收益越低，因此 IC 应为负。
    """
    cfg = cfg or AnchorConfig()
    anchor_frame = compute_anchor(df, ahr999=ahr999, fng=fng, cfg=cfg)
    anchor_pit = anchor_frame["anchor"].shift(1)
    price = pd.to_numeric(df.get("price"), errors="coerce")
    results: dict = {"horizons": {}, "config": cfg.__dict__, "components": {}}
    for horizon in horizons:
        forward = forward_returns(price, horizon)
        stats = _rank_ic(anchor_pit, forward)
        table = decile_table(anchor_pit, forward)
        monotonic = None
        top_bottom = None
        if not table.empty:
            bucket_rank = pd.Series(table.index, index=table.index, dtype="float64")
            monotonic = float(bucket_rank.rank().corr(table["mean_fwd"].rank()))
            top_bottom = float(table["mean_fwd"].iloc[-1] - table["mean_fwd"].iloc[0])
        results["horizons"][horizon] = {
            **stats,
            "decile_monotonicity": monotonic,
            "top_minus_bottom_pct": (top_bottom * 100.0) if top_bottom is not None else None,
            "deciles": table.reset_index().to_dict(orient="records") if not table.empty else [],
        }
    for name in ("onchain", "ma", "ahr999", "fng"):
        series = anchor_frame[name].dropna()
        results["components"][name] = {
            "n": int(len(series)),
            "start": str(series.index.min().date()) if len(series) else None,
            "end": str(series.index.max().date()) if len(series) else None,
        }
    results["anchor"] = {
        "n": int(anchor_frame["anchor"].notna().sum()),
        "start": str(anchor_frame["anchor"].first_valid_index().date())
        if anchor_frame["anchor"].first_valid_index() is not None else None,
        "end": str(anchor_frame["anchor"].last_valid_index().date())
        if anchor_frame["anchor"].last_valid_index() is not None else None,
    }
    results["frame"] = anchor_frame
    return results


def render_report(results: dict) -> str:
    lines = ["# 估值锚（Valuation Anchor）历史评估", ""]
    lines.append(f"> 生成：{datetime.now(timezone.utc).replace(microsecond=0).isoformat()}｜研究口径，不构成投资建议")
    lines.append("")
    lines.append("## 锚定义")
    lines.append("")
    lines.append("`anchor = 0.50×onchain_score + 0.20×MA200偏离映射 + 0.20×AHR999映射 + 0.10×F&G/100`；"
                 "缺失分量按剩余权重归一化。0=最便宜，1=最贵。")
    lines.append("")
    lines.append("## 排序能力（anchor 越高 → 未来收益应越低，IC 应为负）")
    lines.append("")
    lines.append("| Horizon | N | Rank IC | t | 分桶单调性 | Top-Bottom |")
    lines.append("|---:|---:|---:|---:|---:|---:|")
    for horizon, item in results["horizons"].items():
        lines.append(
            f"| {horizon}d | {item.get('n')} | {_fmt(item.get('ic'))} | {_fmt(item.get('t'))} | "
            f"{_fmt(item.get('decile_monotonicity'))} | "
            f"{_fmt(item.get('top_minus_bottom_pct'))}% |"
        )
    lines.append("")
    lines.append("## 分量覆盖")
    lines.append("")
    lines.append("| 分量 | N | 起点 | 终点 |")
    lines.append("|---|---:|---|---|")
    for name, item in results["components"].items():
        lines.append(f"| {name} | {item.get('n')} | {item.get('start')} | {item.get('end')} |")
    lines.append("")
    lines.append("## 判读")
    lines.append("")
    lines.append("- 若 IC 为负且 |IC| 稳定、分桶收益随 anchor 上升而下降，说明锚有“估值排序”能力；")
    lines.append("- 若 IC 接近 0 或符号不稳定，锚只能作弱先验/一致性检查，不能用来改估值；")
    lines.append("- 本报告是历史研究，不保证未来；实盘先 shadow，不直接改 AI 估值。")
    lines.append("")
    return "\n".join(lines) + "\n"


def _fmt(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(number):
        return "—"
    return f"{number:.4f}"


def run_anchor_evaluation(*, start: str | None = None, end: str | None = None) -> tuple[dict, Path]:
    df = dataset.load_dataset()
    if start:
        df = df[df.index >= pd.Timestamp(start)]
    if end:
        df = df[df.index <= pd.Timestamp(end)]
    results = evaluate_anchor(df, ahr999=load_ahr999(), fng=load_fng())
    out_dir = ROOT / "research" / "runs" / "alpha-onchain" / (
        "anchor-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    out_dir.mkdir(parents=True, exist_ok=True)
    report = render_report(results)
    (out_dir / "ANCHOR_REPORT.md").write_text(report, encoding="utf-8")
    frame = results.pop("frame")
    frame.to_csv(out_dir / "anchor_history.csv")
    (out_dir / "anchor_metrics.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return results, out_dir / "ANCHOR_REPORT.md"
