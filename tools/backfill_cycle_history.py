#!/usr/bin/env python3
"""历史口径统一 + 回填（cycle_alpha / alpha_ref / anchor audit）。

做两件事（只读历史、备份后写回）：
1. `data/valuation_history.json`：为旧条目补 `tactical_alpha` / `cycle_alpha`（按 0.10 步长逐条平滑）/
   `alpha_ref`（若本地 BTC 日线可算 AHR999）与 `schema_version=2`；
2. `data/prediction_log.jsonl`：同样补 `tactical_alpha` / `cycle_alpha` / `alpha_ref` / `alpha_gap` /
   `cycle_anchor_check` / `schema_version=2`；
3. 输出 `data/cycle_history_audit.json`：统计旧口径条数、日期范围、置信度分布；
   `alpha_history.json` 是旧 regime 口径（alpha/target_alpha），保留原样并在审计中标记 `legacy_v1`（不可与 0-1 估值直接对比）。

用法：
    python3 tools/backfill_cycle_history.py --dry-run
    python3 tools/backfill_cycle_history.py
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import shutil
import sys
from datetime import date, datetime, timezone
from pathlib import Path

ALPHA_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ALPHA_ROOT.parent
if str(ALPHA_ROOT) not in sys.path:
    sys.path.insert(0, str(ALPHA_ROOT))

from src.cycle_anchor import alpha_from_ahr999, compare_to_anchor  # noqa: E402
from src.valuation import CYCLE_ALPHA_MAX_STEP, is_valid, smooth_cycle_alpha  # noqa: E402

GENESIS = date(2009, 1, 3)
_DAILY_CANDIDATES = (
    "KlinesData/FACTORS/1d/onchain/btc_onchain.csv.gz",
    "KlinesData/BTCUSDT_spot_monthly_1d/backtest_data_BTCUSDT_1d_monthly_201708-202610.csv.gz",
    "KlinesData/BTCUSDT_futures_monthly_1d/backtest_data_BTCUSDT_1d_monthly_201909-202612.csv.gz",
)


def _load_daily_prices(workspace_root: Path) -> list[tuple[date, float]]:
    merged: dict[date, float] = {}
    for rel in _DAILY_CANDIDATES:
        path = workspace_root / rel
        if not path.is_file():
            continue
        try:
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    stamp = str(row.get("timestamp") or row.get("date") or "").strip()
                    raw_close = row.get("close") if row.get("close") not in (None, "") else row.get("price")
                    try:
                        close = float(raw_close)
                    except (TypeError, ValueError):
                        continue
                    if not stamp or close <= 0:
                        continue
                    try:
                        day = datetime.fromisoformat(stamp.replace("Z", "+00:00")).date()
                    except ValueError:
                        try:
                            day = date.fromisoformat(stamp[:10])
                        except ValueError:
                            continue
                    merged[day] = close
        except OSError:
            continue
    return sorted(merged.items())


def compute_ahr999_history(prices: list[tuple[date, float]]) -> dict[date, float]:
    """AHR999 日线（需要 200 日窗口）；返回 {date: ahr999}。"""
    closes: list[float] = []
    result: dict[date, float] = {}
    for day, price in prices:
        closes.append(price)
        if len(closes) < 200:
            continue
        window = closes[-200:]
        gmean = math.exp(sum(math.log(value) for value in window) / len(window))
        age_days = max(1, (day - GENESIS).days)
        fitted = 10 ** (5.84 * math.log10(age_days) - 17.01)
        if gmean > 0 and fitted > 0:
            result[day] = (price / gmean) * (price / fitted)
    return result


def _parse_day(value) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None


def _nearest_alpha_ref(day: date | None, ref_by_day: dict[date, float], max_gap_days: int = 3) -> float | None:
    if day is None or not ref_by_day:
        return None
    best = min(ref_by_day, key=lambda candidate: abs((candidate - day).days))
    if abs((best - day).days) > max_gap_days:
        return None
    return alpha_from_ahr999(ref_by_day[best])


def _backup(path: Path, suffix: str) -> Path | None:
    if not path.is_file():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.name}.bak-{stamp}-{suffix}")
    shutil.copy2(path, target)
    return target


def backfill_data(data_dir: Path, workspace_root: Path, *, dry_run: bool = False) -> dict:
    data_dir = Path(data_dir)
    workspace_root = Path(workspace_root)
    prices = _load_daily_prices(workspace_root)
    ahr_history = compute_ahr999_history(prices)
    ref_by_day = {day: value for day, value in ahr_history.items()}
    report: dict = {
        "dry_run": bool(dry_run),
        "workspace_root": str(workspace_root),
        "prices_loaded": len(prices),
        "ahr999_days": len(ahr_history),
        "backups": [],
        "valuation_history": {"total": 0, "updated": 0, "with_alpha_ref": 0},
        "prediction_log": {"total": 0, "updated": 0, "with_alpha_ref": 0},
    }

    # ---- valuation_history.json ----
    vh_path = data_dir / "valuation_history.json"
    if vh_path.is_file():
        rows = json.loads(vh_path.read_text(encoding="utf-8"))
        if isinstance(rows, list):
            report["valuation_history"]["total"] = len(rows)
            prev_cycle = None
            changed = False
            for row in rows:
                if not isinstance(row, dict) or not is_valid(row.get("valuation")):
                    continue
                raw = float(row["valuation"])
                if "tactical_alpha" not in row:
                    row["tactical_alpha"] = round(raw, 4)
                    changed = True
                cycle = row.get("cycle_alpha")
                if not is_valid(cycle):
                    cycle, _ = smooth_cycle_alpha(prev_cycle, raw, max_step=CYCLE_ALPHA_MAX_STEP)
                    row["cycle_alpha"] = cycle
                    changed = True
                    report["valuation_history"]["updated"] += 1
                prev_cycle = cycle
                if "alpha_ref" not in row:
                    ref = _nearest_alpha_ref(_parse_day(row.get("date")), ref_by_day)
                    if ref is not None:
                        row["alpha_ref"] = ref
                        report["valuation_history"]["with_alpha_ref"] += 1
                        changed = True
                if row.get("schema_version") != 2:
                    row["schema_version"] = 2
                    changed = True
            if changed and not dry_run:
                backup = _backup(vh_path, "pre-cycle-backfill")
                if backup:
                    report["backups"].append(str(backup))
                vh_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # ---- prediction_log.jsonl ----
    pl_path = data_dir / "prediction_log.jsonl"
    if pl_path.is_file():
        lines = [line for line in pl_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        report["prediction_log"]["total"] = len(lines)
        prev_cycle = None
        changed = False
        out_lines = []
        for line in lines:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                out_lines.append(line)
                continue
            if not isinstance(row, dict) or not is_valid(row.get("valuation")):
                out_lines.append(line)
                continue
            raw = float(row["valuation"])
            if "tactical_alpha" not in row:
                row["tactical_alpha"] = round(raw, 4)
                changed = True
            cycle = row.get("cycle_alpha")
            if not is_valid(cycle):
                cycle, _ = smooth_cycle_alpha(prev_cycle, raw, max_step=CYCLE_ALPHA_MAX_STEP)
                row["cycle_alpha"] = cycle
                changed = True
                report["prediction_log"]["updated"] += 1
            prev_cycle = cycle
            ref = row.get("alpha_ref")
            if not is_valid(ref):
                ref = _nearest_alpha_ref(_parse_day(row.get("ts")), ref_by_day)
                if ref is not None:
                    row["alpha_ref"] = ref
                    report["prediction_log"]["with_alpha_ref"] += 1
                    changed = True
            if is_valid(ref):
                cmp = compare_to_anchor(raw, ref)
                if cmp:
                    row.setdefault("alpha_gap", cmp["gap"])
                    row.setdefault("cycle_anchor_check", cmp["check"])
            if row.get("schema_version") != 2:
                row["schema_version"] = 2
                changed = True
            out_lines.append(json.dumps(row, ensure_ascii=False))
        if changed and not dry_run:
            backup = _backup(pl_path, "pre-cycle-backfill")
            if backup:
                report["backups"].append(str(backup))
            pl_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

    # 旧 alpha_history.json 标记说明（保留原样）
    legacy_path = data_dir / "alpha_history.json"
    if legacy_path.is_file():
        try:
            legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
            report["alpha_history_legacy"] = {
                "entries": len(legacy) if isinstance(legacy, list) else None,
                "schema": "alpha_v1_regime (alpha/target_alpha/regime) — 不可与 0–1 valuation 直接比较，保留原样",
            }
        except (OSError, json.JSONDecodeError):
            pass

    audit_path = data_dir / "cycle_history_audit.json"
    if not dry_run:
        audit_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=str(ALPHA_ROOT / "data"))
    parser.add_argument("--workspace-root", default=str(REPO_ROOT))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    report = backfill_data(Path(args.data_dir), Path(args.workspace_root), dry_run=bool(args.dry_run))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
