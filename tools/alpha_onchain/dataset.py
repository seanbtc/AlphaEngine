"""链上日频数据集：合并源 → 派生因子 → 保存/加载 → QC。"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import catalog, rules, sources

DEFAULT_START = "2011-01-01"
DATASET_NAME = "btc_onchain.csv.gz"
MANIFEST_NAME = "manifest.json"

REGIME_CODES = {name: index for index, name in enumerate(rules.REGIMES)}


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _binance_daily_close() -> pd.Series | None:
    """可选：用本地 Binance 日线补价格（仅当 CoinMetrics 价格缺失时）。"""
    try:
        from research.factors import common as factor_common

        frame = factor_common.load_kline_frame("BTCUSDT", "1d")
        if frame is None or frame.empty or "close" not in frame.columns:
            return None
        series = frame["close"].astype(float)
        series.index = pd.to_datetime(series.index).tz_localize(None)
        return series.sort_index()
    except Exception:  # noqa: BLE001 - 可选依赖/数据，不影响主流程
        return None


def _merge_sources(coinmetrics: pd.DataFrame | None,
                   bgeometrics: dict[str, pd.Series]) -> pd.DataFrame:
    indexes = []
    if coinmetrics is not None and not coinmetrics.empty:
        indexes.append(coinmetrics.index)
    for series in bgeometrics.values():
        if series is not None and not series.empty:
            indexes.append(series.index)
    if not indexes:
        raise ValueError("没有可用数据源；请先运行 fetch")
    index = indexes[0]
    for extra in indexes[1:]:
        index = index.union(extra)
    frame = pd.DataFrame(index=pd.DatetimeIndex(index, name="date").sort_values())

    if coinmetrics is not None and not coinmetrics.empty:
        for column in coinmetrics.columns:
            frame[column] = coinmetrics[column].reindex(frame.index)

    for metric in catalog.BGEOMETRICS_METRICS:
        series = bgeometrics.get(metric.id)
        if series is not None and not series.empty:
            frame[metric.column] = series.reindex(frame.index)

    return frame


def _numeric(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame.columns:
        return pd.Series(np.nan, index=frame.index, dtype="float64")
    return pd.to_numeric(frame[column], errors="coerce")


def _derive(frame: pd.DataFrame, cfg: rules.RuleConfig) -> pd.DataFrame:
    out = frame.copy()
    out.index = pd.to_datetime(out.index).tz_localize(None)

    # 价格：优先已有 price 列（研究/合成数据）；其次 CoinMetrics 市值/供应；
    # 再次 realized_price × mvrv；最后 Binance 日线
    price = None
    if "price" in out.columns and _numeric(out, "price").dropna().notna().any():
        price = _numeric(out, "price")
    if price is None and {"market_cap_usd", "supply_btc"}.issubset(out.columns):
        supply = _numeric(out, "supply_btc").replace(0, np.nan)
        price = _numeric(out, "market_cap_usd") / supply
    mvrv = _numeric(out, "mvrv")
    if "mvrv_bg" in out.columns:
        mvrv = mvrv.fillna(_numeric(out, "mvrv_bg"))
    if price is None or price.dropna().empty:
        realized = _numeric(out, "realized_price")
        price = realized * mvrv
    if price is None or price.dropna().empty:
        binance_close = _binance_daily_close()
        if binance_close is not None:
            price = binance_close.reindex(out.index)
    out["price"] = pd.to_numeric(price, errors="coerce") if price is not None else np.nan
    out["mvrv"] = mvrv

    # MVRV Z：主口径用扩展窗口 z（因果、全历史一致）；供应商 4 年 z 仅作对照
    expand_mean = out["mvrv"].expanding(min_periods=365).mean()
    expand_std = out["mvrv"].expanding(min_periods=365).std()
    calc_z = (out["mvrv"] - expand_mean) / expand_std.replace(0, np.nan)
    out["mvrv_z_calc"] = calc_z
    out["mvrv_z_bg"] = _numeric(out, "mvrv_z_bg")
    out["mvrv_z"] = calc_z.fillna(out["mvrv_z_bg"])

    nupl = _numeric(out, "nupl")
    if "nupl_bg" in out.columns:
        nupl = nupl.fillna(_numeric(out, "nupl_bg"))
    nupl = nupl.fillna(1.0 - 1.0 / out["mvrv"].replace(0, np.nan))
    out["nupl"] = nupl

    if "realized_cap_usd" not in out.columns and "market_cap_usd" in out.columns:
        out["realized_cap_usd"] = _numeric(out, "market_cap_usd") / out["mvrv"].replace(0, np.nan)
    if {"exchange_inflow_usd", "exchange_outflow_usd"}.issubset(out.columns):
        out["exchange_netflow_usd"] = (
            _numeric(out, "exchange_inflow_usd") - _numeric(out, "exchange_outflow_usd")
        )

    # 盈利供应占比：优先 supply_profit / 流通供应；不要用 profit-loss（后者是 Profit/Loss Ratio）
    profit = pd.Series(np.nan, index=out.index, dtype="float64")
    if "supply_profit" in out.columns and "supply_btc" in out.columns:
        profit = (
            _numeric(out, "supply_profit")
            / _numeric(out, "supply_btc").replace(0, np.nan) * 100.0
        )
    elif "supply_profit_pct" in out.columns:
        # 兼容外部正确口径的 0-100/0-1 列；本仓默认不写入该列
        profit = _numeric(out, "supply_profit_pct")
    if profit.dropna().any() and float(profit.dropna().max()) <= 1.5:
        profit = profit * 100.0
    out["supply_profit_pct"] = profit
    utxo_profit = _numeric(out, "utxo_profit_pct")
    if utxo_profit.dropna().any() and float(utxo_profit.dropna().max()) <= 1.5:
        utxo_profit = utxo_profit * 100.0
    out["utxo_profit_pct"] = utxo_profit

    # 趋势/波动
    out["sma200"] = out["price"].rolling(200, min_periods=200).mean()
    out["price_to_sma200"] = out["price"] / out["sma200"] - 1.0
    out["sma200_slope_30d"] = out["sma200"].diff(30) / 30.0
    out["profit_rsi30"] = rules.rsi(out["supply_profit_pct"], cfg.rsi_window)
    sth = _numeric(out, "sth_sopr")
    sth_mean = sth.rolling(cfg.sth_dev_window, min_periods=max(5, cfg.sth_dev_window // 3)).mean()
    sth_std = sth.rolling(cfg.sth_dev_window, min_periods=max(5, cfg.sth_dev_window // 3)).std()
    out["sth_sopr_dev30"] = (sth / sth_mean.replace(0, np.nan) - 1.0).abs()
    out["sth_sopr_z30"] = (sth - sth_mean) / sth_std.replace(0, np.nan)
    out["sth_sopr_vol30"] = sth_std
    out["nupl_vol30"] = out["nupl"].rolling(
        cfg.nupl_vol_window, min_periods=max(5, cfg.nupl_vol_window // 3)).std()

    # 百分位（滚动、因果）
    for source_col, pct_col in (
        ("mvrv", "mvrv_pct"),
        ("nupl", "nupl_pct"),
        ("profit_rsi30", "profit_rsi30_pct"),
        ("sth_sopr", "sth_sopr_pct"),
    ):
        if source_col in out.columns:
            out[pct_col] = rules.rolling_percentile(
                out[source_col], cfg.percentile_window_days, cfg.percentile_min_periods)

    # 分数/regime/goldilocks
    out["onchain_score"] = out.apply(lambda row: rules.score_row(row, cfg), axis=1)
    out["goldilocks"] = rules.goldilocks_mask(out, cfg)
    raw_regime = out.apply(lambda row: rules.raw_regime_row(row, cfg), axis=1)
    out["regime"] = rules.apply_regime_hysteresis(raw_regime, cfg)
    out["regime_code"] = out["regime"].map(REGIME_CODES).astype("Int64")

    # 数据质量标记
    out["has_price"] = out["price"].notna()
    out["has_mvrv"] = out["mvrv"].notna()
    out["has_profit"] = out["supply_profit_pct"].notna()
    out["has_sth_sopr"] = _numeric(out, "sth_sopr").notna()
    return out.sort_index()


def build_dataset(
    *,
    bgeometrics_metrics: list[str] | None = None,
    start: str | None = None,
    end: str | None = None,
    cfg: rules.RuleConfig | None = None,
) -> pd.DataFrame:
    """从本地缓存构建数据集（不联网）。"""
    coinmetrics = sources.load_coinmetrics()
    metric_ids = bgeometrics_metrics or [m.id for m in catalog.BGEOMETRICS_METRICS]
    bgeometrics = {metric_id: sources.load_bgeometrics(metric_id) for metric_id in metric_ids}
    frame = _merge_sources(coinmetrics, bgeometrics)
    frame = _derive(frame, cfg or rules.RuleConfig())
    if start:
        frame = frame[frame.index >= pd.Timestamp(start)]
    if end:
        frame = frame[frame.index <= pd.Timestamp(end)]
    return frame.sort_index()


def save_dataset(frame: pd.DataFrame, *, extra_manifest: dict | None = None) -> tuple[Path, Path]:
    sources.OUT_DIR.mkdir(parents=True, exist_ok=True)
    data_path = sources.OUT_DIR / DATASET_NAME
    manifest_path = sources.OUT_DIR / MANIFEST_NAME
    tmp = data_path.with_name(data_path.name + ".tmp")
    out = frame.copy()
    out.index = pd.to_datetime(out.index)
    out.index.name = "date"
    out.to_csv(tmp, compression="gzip")
    os.replace(tmp, data_path)

    manifest = {
        "built_at": _now_iso(),
        "rows": int(len(out)),
        "start": str(out.index.min().date()) if len(out) else None,
        "end": str(out.index.max().date()) if len(out) else None,
        "columns": list(out.columns),
        "qc": qc(out),
        "sources": {
            "bgeometrics": "https://bitcoin-data.com/api/v1 (free tier: last 4 years)",
            "coinmetrics": "https://community-api.coinmetrics.io/v4 (community)",
        },
        "notes": [
            "日频指标在 D 日结束后形成，回测/实盘统一 D+1 使用。",
            "MVRV 长历史来自 CoinMetrics；SOPR/STH-SOPR/盈利供应来自 BGeometrics 免费档（约最近 4 年）。",
            "NUPL 缺失时用 1 - 1/MVRV 派生。",
            "盈利供应占比 = BGeometrics supply_profit / CoinMetrics supply_btc × 100；profit-loss 是 Profit/Loss Ratio，不用于此列。",
            "regime 使用 2 日确认滞后；百分位为 4 年滚动，避免全样本未来函数。",
        ],
    }
    if extra_manifest:
        manifest.update(extra_manifest)
    tmp_manifest = manifest_path.with_name(manifest_path.name + ".tmp")
    tmp_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_manifest, manifest_path)
    return data_path, manifest_path


def load_dataset(path: Path | str | None = None) -> pd.DataFrame:
    target = Path(path) if path else sources.OUT_DIR / DATASET_NAME
    if not target.exists():
        raise FileNotFoundError(f"链上数据集不存在: {target}（先运行 fetch/build）")
    frame = pd.read_csv(target)
    if "date" in frame.columns:
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        frame = frame.dropna(subset=["date"]).set_index("date")
    frame.index = pd.to_datetime(frame.index).tz_localize(None)
    return frame.sort_index()


def qc(frame: pd.DataFrame) -> dict:
    if frame.empty:
        return {"rows": 0}
    latest = frame.iloc[-1]
    missing = {column: int(frame[column].isna().sum()) for column in frame.columns}
    return {
        "rows": int(len(frame)),
        "start": str(frame.index.min().date()),
        "end": str(frame.index.max().date()),
        "duplicate_dates": int(frame.index.duplicated().sum()),
        "missing": missing,
        "latest": {
            "date": str(frame.index.max().date()),
            "price": _float_or_none(latest.get("price")),
            "mvrv": _float_or_none(latest.get("mvrv")),
            "mvrv_z": _float_or_none(latest.get("mvrv_z")),
            "nupl": _float_or_none(latest.get("nupl")),
            "sopr": _float_or_none(latest.get("sopr")),
            "sth_sopr": _float_or_none(latest.get("sth_sopr")),
            "supply_profit_pct": _float_or_none(latest.get("supply_profit_pct")),
            "onchain_score": _float_or_none(latest.get("onchain_score")),
            "regime": str(latest.get("regime") or ""),
            "goldilocks": bool(latest.get("goldilocks")) if pd.notna(latest.get("goldilocks")) else None,
        },
    }


def _float_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if np.isfinite(number) else None


def latest_snapshot(frame: pd.DataFrame | None = None) -> dict:
    data = frame if frame is not None else load_dataset()
    if data.empty:
        return {"available": False, "error": "数据集为空"}
    row = data.iloc[-1]
    return {
        "available": True,
        "date": str(data.index.max().date()),
        "price": _float_or_none(row.get("price")),
        "mvrv": _float_or_none(row.get("mvrv")),
        "mvrv_z": _float_or_none(row.get("mvrv_z")),
        "nupl": _float_or_none(row.get("nupl")),
        "sopr": _float_or_none(row.get("sopr")),
        "sth_sopr": _float_or_none(row.get("sth_sopr")),
        "supply_profit_pct": _float_or_none(row.get("supply_profit_pct")),
        "profit_rsi30": _float_or_none(row.get("profit_rsi30")),
        "sth_sopr_dev30": _float_or_none(row.get("sth_sopr_dev30")),
        "onchain_score": _float_or_none(row.get("onchain_score")),
        "regime": str(row.get("regime") or ""),
        "goldilocks": bool(row.get("goldilocks")) if pd.notna(row.get("goldilocks")) else False,
        "raw": {key: _float_or_none(row.get(key)) for key in data.columns
                if key not in ("regime", "goldilocks")},
    }
