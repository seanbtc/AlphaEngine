#!/usr/bin/env python3
"""Alpha v2 链上数据/回测 CLI。

用法::

    python3 -m tools.alpha_onchain.cli fetch
    python3 -m tools.alpha_onchain.cli build
    python3 -m tools.alpha_onchain.cli status
    python3 -m tools.alpha_onchain.cli backtest
    python3 -m tools.alpha_onchain.cli all
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

_ALPHA_ROOT = Path(__file__).resolve().parents[2]
if str(_ALPHA_ROOT) not in sys.path:
    sys.path.insert(0, str(_ALPHA_ROOT))
_ROOT = Path(__file__).resolve().parents[3]

from tools.alpha_onchain import backtest, dataset, report, rules, sources  # noqa: E402
from tools.alpha_onchain import anchor as anchor_mod  # noqa: E402


def _timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _parse_metrics(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    return [item.strip() for item in raw.split(",") if item.strip()]


def cmd_fetch(args: argparse.Namespace) -> int:
    result = sources.fetch_all(
        start=args.start,
        end=args.end,
        refresh=args.refresh,
        bgeometrics_metrics=_parse_metrics(args.metrics),
        include_coinmetrics=not args.no_coinmetrics,
        sleep_seconds=args.sleep,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("sources") else 1


def cmd_build(args: argparse.Namespace) -> int:
    frame = dataset.build_dataset(
        bgeometrics_metrics=_parse_metrics(args.metrics),
        start=args.start,
        end=args.end,
    )
    data_path, manifest_path = dataset.save_dataset(frame)
    print(json.dumps({
        "data": str(data_path),
        "manifest": str(manifest_path),
        "qc": dataset.qc(frame),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    try:
        frame = dataset.load_dataset(args.data)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    snapshot = dataset.latest_snapshot(frame)
    if args.json:
        print(json.dumps(snapshot, ensure_ascii=False, indent=2, default=str))
    else:
        print(rules.format_state({**snapshot, "date": snapshot.get("date")}))
        print(f"   数据区间: {frame.index.min().date()} → {frame.index.max().date()} | 行数 {len(frame)}")
    return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    try:
        frame = dataset.load_dataset(args.data)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if getattr(args, "start", None):
        frame = frame[frame.index >= pd.Timestamp(args.start)]
    if getattr(args, "end", None):
        frame = frame[frame.index <= pd.Timestamp(args.end)]
    if frame.empty:
        print("回测区间内没有数据", file=sys.stderr)
        return 2
    cfg = rules.RuleConfig()
    results = backtest.run_all(frame, cfg, fee_bps=args.fee_bps)
    out_dir = Path(args.out) if args.out else (
        _ROOT / "research" / "runs" / "alpha-onchain" / _timestamp())
    outputs = report.write_outputs(results, frame, out_dir, cfg=cfg)
    print(json.dumps({
        "report": outputs["report"],
        "dir": outputs["dir"],
        "latest": outputs["latest"],
        "metrics": [
            {
                "name": item.get("name"),
                "total_return_pct": item.get("total_return_pct"),
                "max_drawdown_pct": item.get("max_drawdown_pct"),
                "sharpe": item.get("sharpe"),
                "final_equity": item.get("final_equity"),
                "oos": item.get("oos"),
            }
            for item in outputs["metrics"]
        ],
    }, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_all(args: argparse.Namespace) -> int:
    code = cmd_fetch(args)
    if code != 0:
        print("fetch 未取得任何数据；停止", file=sys.stderr)
        return code
    code = cmd_build(args)
    if code != 0:
        return code
    return cmd_backtest(args)


def cmd_anchor(args: argparse.Namespace) -> int:
    results, report_path = anchor_mod.run_anchor_evaluation(start=args.start, end=args.end)
    summary = {
        "report": str(report_path),
        "anchor": results["anchor"],
        "horizons": {
            str(key): {
                "n": value.get("n"),
                "ic": value.get("ic"),
                "t": value.get("t"),
                "decile_monotonicity": value.get("decile_monotonicity"),
                "top_minus_bottom_pct": value.get("top_minus_bottom_pct"),
            }
            for key, value in results["horizons"].items()
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Alpha v2 链上数据/回测")
    parser.add_argument("--data", default=None, help="数据集路径（默认 KlinesData/FACTORS/1d/onchain/btc_onchain.csv.gz）")
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser("fetch", help="抓取 BGeometrics + CoinMetrics（幂等缓存）")
    fetch.add_argument("--start", default="2010-07-01")
    fetch.add_argument("--end", default=None)
    fetch.add_argument("--refresh", action="store_true")
    fetch.add_argument("--metrics", default=None, help="逗号分隔的 BGeometrics 指标 id")
    fetch.add_argument("--no-coinmetrics", action="store_true")
    fetch.add_argument("--sleep", type=float, default=1.0, help="BGeometrics 指标间 sleep 秒数")
    fetch.set_defaults(func=cmd_fetch)

    build = sub.add_parser("build", help="合并 + 派生 + 保存 + QC（不联网）")
    build.add_argument("--start", default=None)
    build.add_argument("--end", default=None)
    build.add_argument("--metrics", default=None)
    build.set_defaults(func=cmd_build)

    status = sub.add_parser("status", help="打印最新链上状态")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)

    bt = sub.add_parser("backtest", help="跑 H-OC1/2/3 + 三线 v2 并生成报告")
    bt.add_argument("--out", default=None)
    bt.add_argument("--fee-bps", type=float, default=10.0)
    bt.add_argument("--start", default=None)
    bt.add_argument("--end", default=None)
    bt.set_defaults(func=cmd_backtest)

    anchor = sub.add_parser("anchor", help="估值锚的历史 IC/分桶评估（不产生交易信号）")
    anchor.add_argument("--start", default=None)
    anchor.add_argument("--end", default=None)
    anchor.set_defaults(func=cmd_anchor)

    all_cmd = sub.add_parser("all", help="fetch + build + backtest")
    all_cmd.add_argument("--start", default="2010-07-01")
    all_cmd.add_argument("--end", default=None)
    all_cmd.add_argument("--refresh", action="store_true")
    all_cmd.add_argument("--metrics", default=None)
    all_cmd.add_argument("--no-coinmetrics", action="store_true")
    all_cmd.add_argument("--sleep", type=float, default=1.0)
    all_cmd.add_argument("--out", default=None)
    all_cmd.add_argument("--fee-bps", type=float, default=10.0)
    all_cmd.set_defaults(func=cmd_all)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
