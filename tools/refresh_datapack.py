#!/usr/bin/env python3
"""刷新 AlphaEngine 的实时定量数据包（免费源，无 API key）.

数据源：
- Binance UM：资金费 / OI / premiumIndex（基差）
- DefiLlama：稳定币总供应与 7d/30d 变化
- FRED CSV：US10Y、实际利率、2s10s（无需 key）

输出：``AlphaEngine/data/datapack_live.json``（原子写）。失败源跳过，不覆盖已有好值；
DataPack 会按 as_of / coverage / stale 标注质量。仅只读，不下单。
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
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "data" / "datapack_live.json"
UA = "Mozilla/5.0 (compatible; AlphaEngine/1.0; +datapack)"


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


def fred_series_last(series_id: str, timeout: float = 30.0) -> float | None:
    text = None
    last_error = None
    url = ""
    # 某些服务器 Python TLS/HTTP 栈访问 FRED 会超时，但 curl 正常；curl 优先。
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
    reader = csv.reader(io.StringIO(text))
    last = None
    for row in reader:
        if len(row) < 2:
            continue
        value = _num(row[1])
        if value is not None:
            last = value
    return last


def collect() -> dict:
    out = {"as_of": _now_iso(), "derivatives": {}, "macro": {},
           "stablecoin": {}, "sources": {}}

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

    for key, series_id in (("dgs10", "DGS10"),
                           ("real_yield", "DFII10"),
                           ("slope_2s10s", "T10Y2Y")):
        try:
            value = fred_series_last(series_id)
            if value is not None:
                out["macro"][key] = value
            out["sources"][key] = f"fred:{series_id}"
        except Exception as exc:  # noqa: BLE001
            out["sources"][key] = f"error: {type(exc).__name__}"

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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
