#!/usr/bin/env python3
"""刷新 AlphaEngine 的实时定量数据包（免费源，无 API key）.

数据源：
- Binance UM：资金费 / OI / premiumIndex（基差）
- DefiLlama：稳定币总供应与 7d/30d 变化
- FRED CSV：US10Y、实际利率、2s10s、DXY(20d)、SPX(20d)、VIX（无需 key）
- CoinMetrics Community：哈希率/手续费/交易数/活跃地址 90 日 Z-score（无需 key）

输出：``AlphaEngine/data/datapack_live.json``（原子写）。每个源值带真实观测日 as_of；
失败源跳过并在 sources 标记 error，DataPack 会按 as_of / coverage / stale 标注质量。仅只读，不下单。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "data" / "datapack_live.json"
UA = "Mozilla/5.0 (compatible; AlphaEngine/1.0; +datapack)"
COINMETRICS_BASE = "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
COINMETRICS_ACTIVITY = (
    ("hash_z90", "HashRate"),
    ("fees_z90", "FeeTotNtv"),
    ("tx_z90", "TxCnt"),
    ("addr_z90", "AdrActCnt"),
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _get_json(url: str, timeout: float = 15.0):
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _get_text(url: str, timeout: float = 15.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def _num(value, default=None):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def zscore(values: list[float], latest: float | None = None) -> float | None:
    values = [v for v in values if v is not None and math.isfinite(v)]
    if len(values) < 10:
        return None
    latest = values[-1] if latest is None else latest
    mean = statistics.fmean(values)
    stdev = statistics.pstdev(values)
    if stdev <= 1e-12:
        return 0.0
    return round((latest - mean) / stdev, 4)


def pct_change(latest: float | None, previous: float | None) -> float | None:
    if latest is None or previous in (None, 0):
        return None
    return round(latest / previous - 1.0, 6)


def funding_metrics(payload) -> dict:
    rows = payload if isinstance(payload, list) else []
    rates = [_num(row.get("fundingRate")) for row in rows if isinstance(row, dict)]
    rates = [r for r in rates if r is not None]
    if not rates:
        return {}
    latest = rates[-1]
    window30 = rates[-90:] if len(rates) >= 90 else rates
    return {
        "funding_ann": round(latest * 3 * 365 * 100, 4),
        "funding_cum7": round(sum(rates[-21:]), 8),
        "funding_ann_z": zscore(window30, latest),
    }


def oi_metrics(payload) -> dict:
    rows = payload if isinstance(payload, list) else []
    values = [_num(row.get("sumOpenInterestValue")) for row in rows if isinstance(row, dict)]
    values = [v for v in values if v is not None and v > 0]
    if len(values) < 10:
        return {}
    changes = [values[i] / values[i - 1] - 1.0 for i in range(1, len(values)) if values[i - 1]]
    return {
        "oi_level_z30": zscore(values, values[-1]),
        "oi_chg_z30": zscore(changes, changes[-1]) if changes else None,
    }


def basis_bps(payload) -> float | None:
    if not isinstance(payload, dict):
        return None
    mark = _num(payload.get("markPrice"))
    index = _num(payload.get("indexPrice"))
    if mark is None or index in (None, 0):
        return None
    return round((mark - index) / index * 10000.0, 4)


def stablecoin_metrics(payload) -> dict:
    rows = payload if isinstance(payload, list) else []
    values = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        total = row.get("totalCirculatingUSD") or row.get("totalCirculating")
        if isinstance(total, dict):
            total = total.get("peggedUSD")
        value = _num(total)
        if value and value > 0:
            values.append(value)
    if len(values) < 10:
        return {}
    latest = values[-1]
    return {
        "chg7": pct_change(latest, values[-8] if len(values) >= 8 else None),
        "chg30": pct_change(latest, values[-31] if len(values) >= 31 else None),
        "supply_z90": zscore(values[-90:], latest),
    }


def parse_fred_csv(text: str) -> list[tuple[str, float]]:
    """解析 FRED CSV 为按日期排序的 (date, value) 列表；跳过缺失值 '.'。"""
    rows: list[tuple[str, float]] = []
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        if len(row) < 2:
            continue
        date_text = str(row[0]).strip()
        value = _num(row[1])
        if date_text and value is not None:
            rows.append((date_text, value))
    rows.sort(key=lambda item: item[0])
    return rows


def fetch_fred_csv_text(series_id: str, timeout: float = 30.0) -> str:
    """抓取 FRED CSV 文本；服务器 Python TLS 可能超时而 curl 正常，故 curl 优先。"""
    text = None
    last_error = None
    curl = shutil.which("curl")
    if curl:
        for scheme in ("https", "http"):
            url = f"{scheme}://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
            try:
                completed = subprocess.run(
                    [curl, "-sS", "--max-time", str(int(timeout)), url],
                    capture_output=True, text=True, timeout=timeout + 5,
                )
                if completed.returncode == 0 and completed.stdout.strip():
                    text = completed.stdout
                    break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
    if text is None:
        for scheme in ("https", "http"):
            url = f"{scheme}://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
            try:
                text = _get_text(url, timeout=timeout)
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
    if text is None:
        raise last_error or RuntimeError("FRED 不可达")
    return text


def fred_series_points(series_id: str, timeout: float = 30.0) -> list[tuple[str, float]]:
    return parse_fred_csv(fetch_fred_csv_text(series_id, timeout=timeout))


def fred_series_last(series_id: str, timeout: float = 30.0) -> float | None:
    points = fred_series_points(series_id, timeout=timeout)
    return points[-1][1] if points else None


def series_change_pct(points: list[tuple[str, float]], lookback: int = 20) -> float | None:
    """按交易/观测日回看 lookback 期，返回百分比变化（如 -1.23 表示 -1.23%）。"""
    if not points or len(points) < lookback + 1:
        return None
    previous = points[-(lookback + 1)][1]
    latest = points[-1][1]
    if previous in (None, 0) or latest is None:
        return None
    return round((latest / previous - 1.0) * 100.0, 4)


def coinmetrics_activity_metrics(payload, window: int = 90) -> dict:
    """从 CoinMetrics Community 日频数据计算 90 日 z-score 与真实观测日。"""
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {}
    series: dict[str, list[tuple[str, float]]] = {metric: [] for _, metric in COINMETRICS_ACTIVITY}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("time") or "")[:10]
        if not day:
            continue
        for _, metric in COINMETRICS_ACTIVITY:
            value = _num(row.get(metric))
            if value is not None:
                series[metric].append((day, value))
    out: dict[str, dict] = {}
    for key, metric in COINMETRICS_ACTIVITY:
        points = sorted(series[metric], key=lambda item: item[0])
        if len(points) < 10:
            continue
        window_points = points[-max(10, window):]
        values = [value for _, value in window_points]
        z = zscore(values, values[-1])
        if z is None:
            continue
        out[key] = {"value": z, "as_of": window_points[-1][0]}
    return out


def fetch_coinmetrics_activity(days: int = 120, timeout: float = 30.0) -> dict:
    start = (datetime.now(timezone.utc) - timedelta(days=max(30, days))).strftime("%Y-%m-%d")
    metrics = ",".join(metric for _, metric in COINMETRICS_ACTIVITY)
    url = (f"{COINMETRICS_BASE}?assets=btc&metrics={metrics}&frequency=1d"
           f"&page_size=1000&start_time={start}")
    return coinmetrics_activity_metrics(_get_json(url, timeout=timeout))


def collect() -> dict:
    out = {"as_of": _now_iso(), "derivatives": {}, "macro": {},
           "stablecoin": {}, "onchain_supplement": {}, "sources": {}}

    try:
        funding = _get_json(
            "https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&limit=90")
        out["derivatives"].update(funding_metrics(funding))
        out["sources"]["funding"] = "binance"
    except Exception as exc:  # noqa: BLE001
        out["sources"]["funding"] = f"error: {type(exc).__name__}"

    try:
        oi = _get_json(
            "https://fapi.binance.com/futures/data/openInterestHist?symbol=BTCUSDT&period=1d&limit=30")
        out["derivatives"].update(oi_metrics(oi))
        out["sources"]["oi"] = "binance"
    except Exception as exc:  # noqa: BLE001
        out["sources"]["oi"] = f"error: {type(exc).__name__}"

    try:
        premium = _get_json(
            "https://fapi.binance.com/fapi/v1/premiumIndex?symbol=BTCUSDT")
        basis = basis_bps(premium)
        if basis is not None:
            out["derivatives"]["basis_bps"] = basis
        out["sources"]["basis"] = "binance"
    except Exception as exc:  # noqa: BLE001
        out["sources"]["basis"] = f"error: {type(exc).__name__}"

    try:
        stable = _get_json("https://stablecoins.llama.fi/stablecoincharts/all")
        out["stablecoin"].update(stablecoin_metrics(stable))
        out["sources"]["stablecoin"] = "defillama"
    except Exception as exc:  # noqa: BLE001
        out["sources"]["stablecoin"] = f"error: {type(exc).__name__}"

    fred_jobs = (
        ("dgs10", "DGS10", "last"),
        ("real_yield", "DFII10", "last"),
        ("slope_2s10s", "T10Y2Y", "last"),
        ("dxy_chg20", "DTWEXBGS", "chg20"),
        ("spx_ret20", "SP500", "chg20"),
        ("vix", "VIXCLS", "last"),
    )
    for key, series_id, mode in fred_jobs:
        try:
            points = fred_series_points(series_id)
            if not points:
                out["sources"][key] = f"error:empty:{series_id}"
                continue
            obs_date, last_value = points[-1]
            value = series_change_pct(points, 20) if mode == "chg20" else last_value
            if value is not None:
                out["macro"][key] = {"value": value, "as_of": obs_date}
                out["sources"][key] = f"fred:{series_id}"
            else:
                out["sources"][key] = f"error:insufficient:{series_id}"
        except Exception as exc:  # noqa: BLE001
            out["sources"][key] = f"error: {type(exc).__name__}"

    try:
        activity = fetch_coinmetrics_activity()
        out["onchain_supplement"].update(activity)
        out["sources"]["onchain_supplement"] = "coinmetrics" if activity else "error:empty"
    except Exception as exc:  # noqa: BLE001
        out["sources"]["onchain_supplement"] = f"error: {type(exc).__name__}"

    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="刷新 AlphaEngine datapack_live.json")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    data = collect()
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if args.dry_run:
        print(payload)
        return 0
    path = Path(args.out)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        print(f"[datapack] 写入失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"[datapack] wrote {path}")
    _log_health(path, data)
    return 0


def _log_health(path: Path, data: dict) -> None:
    """输出源错误与 DataPack 质量摘要，便于 cron 日志监控过期/缺失。"""
    errors = {key: value for key, value in (data.get("sources") or {}).items()
              if str(value).startswith("error")}
    if errors:
        print(f"[datapack] WARN source errors: {errors}")
    try:
        root = str(ROOT)
        if root not in sys.path:
            sys.path.insert(0, root)
        from src.datapack import collect_datapack
        quality = (collect_datapack({"live_file": str(path)}) or {}).get("quality") or {}
        coverage = float(quality.get("coverage") or 0.0)
        stale = list(quality.get("stale") or [])
        missing = list(quality.get("missing") or [])
        print(f"[datapack] quality coverage={coverage:.0%} "
              f"fresh={quality.get('fresh')}/{quality.get('total')} "
              f"stale={len(stale)} missing={len(missing)}")
        if stale:
            print(f"[datapack] WARN stale: {', '.join(stale[:12])}")
        if missing:
            print(f"[datapack] WARN missing: {', '.join(missing[:12])}")
    except Exception as exc:  # noqa: BLE001 - 监控摘要不影响刷新结果
        print(f"[datapack] quality summary failed: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
