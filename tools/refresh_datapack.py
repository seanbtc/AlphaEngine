#!/usr/bin/env python3
"""刷新 AlphaEngine 的实时定量数据包（免费源，无 API key）.

只保留经历史增量验证的核心数据（2026-12 研究后精简）：
- Binance UM：资金费年化 / OI 水平 z30 / 顶级交易员持仓多空比
- FRED CSV：实际利率、DXY(20d)、VIX（无需 key）

输出：``AlphaEngine/data/datapack_live.json``（原子写）。每个映射值带真实观测日 as_of；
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
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "data" / "datapack_live.json"
UA = "Mozilla/5.0 (compatible; AlphaEngine/1.0; +datapack)"
HALVING_BLOCK = 840000
NEXT_HALVING_BLOCK = 1050000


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


def _ts_date(ms) -> str:
    try:
        return datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError, OverflowError):
        return ""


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


def funding_metrics(payload) -> dict:
    rows = payload if isinstance(payload, list) else []
    rates = [_num(row.get("fundingRate")) for row in rows if isinstance(row, dict)]
    rates = [r for r in rates if r is not None]
    if not rates:
        return {}
    latest = rates[-1]
    return {"funding_ann": round(latest * 3 * 365 * 100, 4)}


def funding_as_of(payload) -> str:
    rows = payload if isinstance(payload, list) else []
    stamps = [_num(row.get("fundingTime")) for row in rows if isinstance(row, dict)]
    stamps = [s for s in stamps if s is not None]
    return _ts_date(max(stamps)) if stamps else ""


def oi_metrics(payload) -> dict:
    rows = payload if isinstance(payload, list) else []
    values = [_num(row.get("sumOpenInterestValue")) for row in rows if isinstance(row, dict)]
    values = [v for v in values if v is not None and v > 0]
    if len(values) < 10:
        return {}
    return {"oi_level_z30": zscore(values, values[-1])}


def oi_as_of(payload) -> str:
    rows = payload if isinstance(payload, list) else []
    stamps = [_num(row.get("timestamp")) for row in rows if isinstance(row, dict)]
    stamps = [s for s in stamps if s is not None]
    return _ts_date(max(stamps)) if stamps else ""


def positioning_metrics(payload) -> dict:
    """Binance 顶级交易员持仓多空比：最新值 + 30d 分位/变化（输入为 30d 日频数组）。"""
    rows = payload if isinstance(payload, list) else []
    points: list[tuple[str, float]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ratio = _num(row.get("longShortRatio"))
        day = _ts_date(row.get("timestamp"))
        if ratio is None or not day:
            continue
        points.append((day, ratio))
    if not points:
        return {}
    points.sort(key=lambda item: item[0])
    latest_day, latest = points[-1]
    window = [value for _, value in points[-30:]]
    pct_30d = sum(1 for value in window if value <= latest) / len(window)
    chg_30d = latest - window[0] if len(window) >= 2 else 0.0
    return {
        "top_pos_ls": {
            "value": round(latest, 4),
            "as_of": latest_day,
            "pct_30d": round(pct_30d, 3),
            "chg_30d": round(chg_30d, 4),
            "n_30d": len(window),
        }
    }


def parse_block_height(text: str) -> int | None:
    try:
        height = int(str(text or "").strip())
    except (TypeError, ValueError):
        return None
    return height if height > 0 else None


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


def series_change_pct(points: list[tuple[str, float]], lookback: int = 20) -> float | None:
    """按交易/观测日回看 lookback 期，返回百分比变化（如 -1.23 表示 -1.23%）。"""
    if not points or len(points) < lookback + 1:
        return None
    previous = points[-(lookback + 1)][1]
    latest = points[-1][1]
    if previous in (None, 0) or latest is None:
        return None
    return round((latest / previous - 1.0) * 100.0, 4)


def collect() -> dict:
    out = {"as_of": _now_iso(), "derivatives": {}, "macro": {}, "halving": {},
           "sources": {}}

    try:
        funding = _get_json(
            "https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&limit=90")
        value = funding_metrics(funding).get("funding_ann")
        if value is not None:
            out["derivatives"]["funding_ann"] = {
                "value": value, "as_of": funding_as_of(funding) or out["as_of"][:10]}
            out["sources"]["funding"] = "binance"
        else:
            out["sources"]["funding"] = "error:empty"
    except Exception as exc:  # noqa: BLE001
        out["sources"]["funding"] = f"error: {type(exc).__name__}"

    try:
        oi = _get_json(
            "https://fapi.binance.com/futures/data/openInterestHist?symbol=BTCUSDT&period=1d&limit=30")
        value = oi_metrics(oi).get("oi_level_z30")
        if value is not None:
            out["derivatives"]["oi_level_z30"] = {
                "value": value, "as_of": oi_as_of(oi) or out["as_of"][:10]}
            out["sources"]["oi"] = "binance"
        else:
            out["sources"]["oi"] = "error:empty"
    except Exception as exc:  # noqa: BLE001
        out["sources"]["oi"] = f"error: {type(exc).__name__}"

    try:
        pos = _get_json(
            "https://fapi.binance.com/futures/data/topLongShortPositionRatio"
            "?symbol=BTCUSDT&period=1d&limit=30")
        metrics = positioning_metrics(pos)
        if metrics:
            out["derivatives"].update(metrics)
            out["sources"]["positioning"] = "binance"
        else:
            out["sources"]["positioning"] = "error:empty"
    except Exception as exc:  # noqa: BLE001
        out["sources"]["positioning"] = f"error: {type(exc).__name__}"

    fred_jobs = (
        ("real_yield", "DFII10", "last"),
        ("dxy_chg20", "DTWEXBGS", "chg20"),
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
        height = parse_block_height(
            _get_text("https://blockchain.info/q/getblockcount", timeout=10))
        if height is not None:
            out["halving"] = {
                "block_height": height,
                "as_of": str(out["as_of"])[:10],
                "halving_block": HALVING_BLOCK,
                "next_halving_block": NEXT_HALVING_BLOCK,
            }
            out["sources"]["halving"] = "blockchain.info"
        else:
            out["sources"]["halving"] = "error:empty"
    except Exception as exc:  # noqa: BLE001
        out["sources"]["halving"] = f"error: {type(exc).__name__}"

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
