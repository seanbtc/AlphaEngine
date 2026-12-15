"""Alpha 估值验证计分卡（只读）.

两个口径分开：
1) proxy：研究侧 onchain_score（0=便宜, 1=贵）与 BTC 日线，评估 90/180/365/730d
   的 Rank IC、分桶中位收益/胜率/单调性；这是“概念”的长期证据。
2) live：AlphaEngine prediction_log 的 AI valuation 与未来 BTC 价格；365/730d
   到期后逐条结算，样本不足时明确标记 pending。

只写 data/validation_report.json，不下单、不改 state。
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_ONCHAIN = _REPO_ROOT / "KlinesData" / "FACTORS" / "1d" / "onchain" / "btc_onchain.csv.gz"
_DEFAULT_PREDICTIONS = _REPO_ROOT / "AlphaEngine" / "data" / "prediction_log.jsonl"
_DEFAULT_OUT = _REPO_ROOT / "AlphaEngine" / "data" / "validation_report.json"
_HORIZONS = (90, 180, 365, 730)
_BUCKETS = ((0.0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.0001))


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _parse_date(value) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text[:19]).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def load_onchain(path: Path) -> list[dict]:
    rows: list[dict] = []
    try:
        with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                stamp = _parse_date(row.get("date"))
                price = _num(row.get("price"))
                score = _num(row.get("onchain_score"))
                if stamp is None or price is None or price <= 0 or score is None:
                    continue
                rows.append({"date": stamp, "price": price, "score": score})
    except (OSError, EOFError, ValueError):
        return []
    rows.sort(key=lambda item: item["date"])
    return rows


def _rank(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = rank
        i = j + 1
    return ranks


def spearman(a: list[float], b: list[float]) -> float | None:
    if len(a) != len(b) or len(a) < 5:
        return None
    ra, rb = _rank(a), _rank(b)
    mean_a = statistics.fmean(ra)
    mean_b = statistics.fmean(rb)
    cov = sum((x - mean_a) * (y - mean_b) for x, y in zip(ra, rb))
    var_a = sum((x - mean_a) ** 2 for x in ra)
    var_b = sum((y - mean_b) ** 2 for y in rb)
    if var_a <= 0 or var_b <= 0:
        return None
    return round(cov / math.sqrt(var_a * var_b), 4)


def _forward(rows: list[dict], index: int, horizon: int) -> dict | None:
    target = index + horizon
    if target >= len(rows):
        return None
    entry = rows[index]
    exit_price = rows[target]["price"]
    window = [row["price"] for row in rows[index:target + 1]]
    peak = entry["price"]
    max_dd = 0.0
    for price in window:
        peak = max(peak, price)
        max_dd = min(max_dd, price / peak - 1.0)
    return {
        "forward_return": exit_price / entry["price"] - 1.0,
        "max_drawdown": max_dd,
    }


def bucket_stats(pairs: list[tuple[float, float]]) -> list[dict]:
    out = []
    for low, high in _BUCKETS:
        values = [ret for score, ret in pairs if low <= score < high]
        if not values:
            out.append({"range": [low, high], "n": 0, "median": None,
                        "win_rate": None})
            continue
        out.append({
            "range": [low, high],
            "n": len(values),
            "median": round(statistics.median(values), 4),
            "win_rate": round(sum(1 for v in values if v > 0) / len(values), 4),
        })
    return out


def horizon_stats(rows: list[dict], horizon: int, *, score_key: str = "score") -> dict:
    pairs = []
    for index, row in enumerate(rows):
        forward = _forward(rows, index, horizon)
        if forward is not None:
            pairs.append((row[score_key], forward["forward_return"]))
    if not pairs:
        return {"n": 0, "rank_ic": None, "buckets": [], "pending": True}
    buckets = bucket_stats(pairs)
    medians = [item["median"] for item in buckets if item["median"] is not None]
    monotonic = spearman(list(range(len(medians))), medians) if len(medians) >= 3 else None
    returns = [ret for _, ret in pairs]
    dds = []
    for index, row in enumerate(rows):
        forward = _forward(rows, index, horizon)
        if forward is not None:
            dds.append(forward["max_drawdown"])
    return {
        "n": len(pairs),
        "rank_ic": spearman([s for s, _ in pairs], returns),
        "bucket_monotonicity": monotonic,
        "median_return": round(statistics.median(returns), 4),
        "median_max_drawdown": round(statistics.median(dds), 4) if dds else None,
        "buckets": buckets,
        "pending": False,
    }


def load_predictions(path: Path, prices: list[dict]) -> list[dict]:
    rows = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        stamp = _parse_date(item.get("ts"))
        valuation = _num(item.get("valuation"))
        price = _num(item.get("btc_price"))
        if stamp is None or valuation is None:
            continue
        if price is None:
            # 用最近日线价格补齐，便于后续结算
            nearest = min(prices, key=lambda row: abs((row["date"] - stamp).total_seconds())) if prices else None
            price = nearest["price"] if nearest else None
        rows.append({"date": stamp, "score": valuation, "price": price})
    rows.sort(key=lambda item: item["date"])
    return rows


def _nearest_index(prices: list[dict], stamp: datetime) -> int | None:
    if not prices:
        return None
    return min(range(len(prices)), key=lambda i: abs((prices[i]["date"] - stamp).total_seconds()))


def live_horizon_stats(predictions: list[dict], prices: list[dict], horizon: int) -> dict:
    pairs = []
    pending = 0
    for item in predictions:
        index = _nearest_index(prices, item["date"])
        if index is None:
            pending += 1
            continue
        target = index + horizon
        if target >= len(prices) or item.get("price") is None:
            pending += 1
            continue
        ret = prices[target]["price"] / item["price"] - 1.0
        pairs.append((item["score"], ret))
    if not pairs:
        return {"n": 0, "pending": pending, "rank_ic": None, "buckets": []}
    return {
        "n": len(pairs),
        "pending": pending,
        "rank_ic": spearman([s for s, _ in pairs], [r for _, r in pairs]),
        "median_return": round(statistics.median([r for _, r in pairs]), 4),
        "buckets": bucket_stats(pairs),
    }


def build_report(onchain_path: Path = _DEFAULT_ONCHAIN,
                 predictions_path: Path = _DEFAULT_PREDICTIONS) -> dict:
    prices = load_onchain(onchain_path)
    proxy = {str(h): horizon_stats(prices, h) for h in _HORIZONS} if prices else {}
    predictions = load_predictions(predictions_path, prices)
    live = {str(h): live_horizon_stats(predictions, prices, h) for h in _HORIZONS}
    return {
        "as_of": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "proxy": {
            "source": str(onchain_path),
            "rows": len(prices),
            "horizons": proxy,
            "note": "proxy=研究侧 onchain_score，不是 live AI Alpha；2011–2026 含早期高增长，只看排序/单调性",
        },
        "live": {
            "source": str(predictions_path),
            "predictions": len(predictions),
            "horizons": live,
            "note": "live=AI valuation；365/730d 需要真实未来样本，pending 为未到期",
        },
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Alpha 估值验证计分卡（只读）")
    parser.add_argument("--onchain", default=str(_DEFAULT_ONCHAIN))
    parser.add_argument("--predictions", default=str(_DEFAULT_PREDICTIONS))
    parser.add_argument("--out", default=str(_DEFAULT_OUT))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    report = build_report(Path(args.onchain), Path(args.predictions))
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.dry_run:
        print(payload)
        return 0
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(path)
    print(f"[validation] wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
