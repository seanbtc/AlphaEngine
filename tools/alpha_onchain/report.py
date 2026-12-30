"""回测报告：指标表 + 年度表 + 规则裁定 + 使用说明。"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import backtest, dataset, rules


def _pct(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(number):
        return "—"
    return f"{number:.2f}%"


def _num(value, digits: int = 2) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if not np.isfinite(number):
        return "—"
    return f"{number:.{digits}f}"


def _oos(result: backtest.BacktestResult, fraction: float = 0.2) -> dict:
    equity = result.equity.dropna()
    if len(equity) < 20:
        return {}
    cut = int(len(equity) * (1.0 - fraction))
    start = equity.index[max(0, cut - 1)]
    window = equity.loc[equity.index >= start]
    if len(window) < 5 or not window.iloc[0]:
        return {}
    total = float(window.iloc[-1] / window.iloc[0] - 1.0) * 100.0
    peak = window.cummax()
    max_dd = float((window / peak - 1.0).min() * 100.0)
    returns = window.pct_change().dropna()
    vol = float(returns.std(ddof=0))
    sharpe = float(returns.mean() / vol * np.sqrt(365.25)) if vol > 0 else np.nan
    return {
        "start": str(window.index[0].date()),
        "end": str(window.index[-1].date()),
        "total_return_pct": total,
        "max_drawdown_pct": max_dd,
        "sharpe": sharpe,
    }


def metrics_table(results: dict[str, backtest.BacktestResult]) -> list[dict]:
    rows = []
    for key, result in results.items():
        metrics = dict(result.metrics)
        metrics["key"] = key
        metrics["name"] = result.name
        metrics["oos"] = _oos(result)
        metrics["notes"] = result.notes
        rows.append(metrics)
    return rows


def yearly_table(results: dict[str, backtest.BacktestResult]) -> pd.DataFrame:
    columns = {}
    for key, result in results.items():
        series = backtest.yearly_returns(result.equity)
        if not series.empty:
            columns[key] = series * 100.0
    return pd.DataFrame(columns).sort_index()


def _gate_summary(results: dict[str, backtest.BacktestResult]) -> list[str]:
    lines: list[str] = []
    bench = results.get("buy_hold")
    oc1 = results.get("h_oc1_goldilocks")
    oc2 = results.get("h_oc2_risk_budget")
    oc3 = results.get("h_oc3_euphoria_short")
    v2 = results.get("three_line_v2")
    only_l = results.get("only_l")
    if bench and oc1:
        if not oc1.metrics.get("trades"):
            lines.append("- H-OC1：无有效信号（SOPR/盈利供应数据不足或条件未触发），暂不评估。")
        else:
            improvement = oc1.metrics.get("max_drawdown_pct", 0) - bench.metrics.get("max_drawdown_pct", 0)
            oc1_oos = (_oos(oc1) or {}).get("total_return_pct")
            lines.append(
                f"- H-OC1：全样本收益 {_pct(oc1.metrics.get('total_return_pct'))} vs B&H "
                f"{_pct(bench.metrics.get('total_return_pct'))}；DD 改善 {improvement:.2f}pp；"
                f"OOS 收益 {_pct(oc1_oos)}。"
            )
    if bench and oc2:
        improvement = oc2.metrics.get("max_drawdown_pct", 0) - bench.metrics.get("max_drawdown_pct", 0)
        oc2_oos = (_oos(oc2) or {}).get("total_return_pct")
        lines.append(
            f"- H-OC2：全样本收益 {_pct(oc2.metrics.get('total_return_pct'))}；DD 改善 "
            f"{improvement:.2f}pp；OOS 收益 {_pct(oc2_oos)}。"
        )
    if oc3:
        if not oc3.metrics.get("trades"):
            lines.append("- H-OC3：无有效空头信号（条件未触发），暂不评估。")
        else:
            lines.append(
                f"- H-OC3：空头独立收益 {_pct(oc3.metrics.get('total_return_pct'))}；"
                f"maxDD {_pct(oc3.metrics.get('max_drawdown_pct'))}；"
                f"是否爆仓：{'是' if oc3.metrics.get('liquidated') else '否'}。"
            )
    if v2 and only_l:
        btc_hold = results.get("btc_hold")
        btc_hold_equity = btc_hold.metrics.get("final_equity") if btc_hold else 1.0
        lines.append(
            f"- 三线 v2：BTC 权益 {_num(v2.metrics.get('final_equity'), 3)} vs 仅 L "
            f"{_num(only_l.metrics.get('final_equity'), 3)} vs BTC 持有 "
            f"{_num(btc_hold_equity, 3)}；maxDD {_pct(v2.metrics.get('max_drawdown_pct'))}；"
            f"是否爆仓：{'是' if v2.metrics.get('liquidated') else '否'}。"
        )
    return lines


def write_outputs(results: dict[str, backtest.BacktestResult], df: pd.DataFrame,
                  out_dir: Path, *, cfg: rules.RuleConfig | None = None) -> dict:
    cfg = cfg or rules.RuleConfig()
    out_dir.mkdir(parents=True, exist_ok=True)
    metrics = metrics_table(results)
    (out_dir / "metrics.json").write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    pd.DataFrame(metrics).to_csv(out_dir / "metrics.csv", index=False)

    equities = pd.DataFrame({key: result.equity for key, result in results.items()})
    equities.index.name = "date"
    equities.to_csv(out_dir / "equity.csv")
    positions = pd.DataFrame({key: result.position for key, result in results.items()})
    positions.index.name = "date"
    positions.to_csv(out_dir / "positions.csv")
    yearly = yearly_table(results)
    yearly.index.name = "year"
    yearly.to_csv(out_dir / "yearly.csv")

    latest = dataset.latest_snapshot(df)
    (out_dir / "latest.json").write_text(
        json.dumps(latest, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    report = render_report(results, df, metrics, yearly, latest, cfg)
    path = out_dir / "REPORT.md"
    path.write_text(report, encoding="utf-8")
    return {
        "dir": str(out_dir),
        "report": str(path),
        "metrics": metrics,
        "latest": latest,
    }


def render_report(results: dict[str, backtest.BacktestResult], df: pd.DataFrame,
                  metrics: list[dict], yearly: pd.DataFrame, latest: dict,
                  cfg: rules.RuleConfig) -> str:
    generated = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    lines: list[str] = []
    lines.append("# Alpha v2 链上回测报告")
    lines.append("")
    lines.append(f"> 生成时间：{generated}｜研究口径，不构成实盘建议")
    lines.append(f"> 数据：{df.index.min().date()} → {df.index.max().date()}（{len(df)} 行）")
    lines.append("")
    lines.append("## 0. 先看结论")
    lines.append("")
    lines.extend(_gate_summary(results))
    lines.append("")
    lines.append("**限制**：BGeometrics 免费档约 4 年历史，H-OC1（Goldilocks）与依赖 SOPR/盈利供应的指标"
                 "只能覆盖最近 4 年；H-OC2/H-OC3/三线 v2 的 MVRV/NUPL 长历史来自 CoinMetrics（2010-07 起）。"
                 "三线 v2 是 BTC 计价近似，不含资金费/强平/基差，不能直接作为实盘参数。")
    def _first_date(column: str) -> str:
        if column not in df.columns:
            return "—"
        index = df[column].first_valid_index()
        return str(index.date()) if index is not None else "—"
    lines.append(f"- 覆盖：MVRV {_first_date('mvrv')} 起｜SOPR {_first_date('sopr')} 起｜"
                 f"盈利供应 {_first_date('supply_profit_pct')} 起｜STH-SOPR {_first_date('sth_sopr')} 起。")
    lines.append("")
    lines.append("## 1. 最新链上快照")
    lines.append("")
    lines.append(f"- 日期：**{latest.get('date', '?')}**")
    lines.append(f"- 价格：{_num(latest.get('price'), 2)}")
    lines.append(f"- MVRV：{_num(latest.get('mvrv'), 4)}｜MVRV Z：{_num(latest.get('mvrv_z'), 3)}")
    lines.append(f"- NUPL：{_num(latest.get('nupl'), 4)}｜SOPR：{_num(latest.get('sopr'), 4)}｜"
                 f"STH-SOPR：{_num(latest.get('sth_sopr'), 4)}")
    lines.append(f"- 盈利供应占比：{_pct(latest.get('supply_profit_pct'))}｜"
                 f"盈利供应 RSI30：{_num(latest.get('profit_rsi30'), 1)}｜"
                 f"STH-SOPR 30日偏离：{_pct((latest.get('sth_sopr_dev30') or 0) * 100)}")
    lines.append(f"- 链上分数：**{_num(latest.get('onchain_score'), 3)}**（0=最便宜，1=最贵）｜"
                 f"状态：**{latest.get('regime') or '?'}**｜Goldilocks："
                 f"**{'是' if latest.get('goldilocks') else '否'}**")
    lines.append("")
    lines.append("## 2. 全样本指标")
    lines.append("")
    lines.append("> **口径**：USD 表 = 美元权益（B&H/H-OC*）；BTC 表 = BTC 数量权益（三线）。"
                 "两张表不可直接比较；三线看“最终 BTC”而不是 USD 收益。")
    lines.append("")

    def _table(items: list[dict], title: str):
        lines.append(f"### {title}")
        lines.append("")
        lines.append("| 策略 | 总收益 | CAGR | maxDD | Sharpe | 暴露 | 换手 | 交易数 | 最终权益 |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for item in items:
            lines.append(
                f"| {item.get('name')} | {_pct(item.get('total_return_pct'))} | "
                f"{_pct(item.get('cagr_pct'))} | {_pct(item.get('max_drawdown_pct'))} | "
                f"{_num(item.get('sharpe'))} | {_pct((item.get('exposure') or 0) * 100)} | "
                f"{_num(item.get('turnover'), 1)} | {int(item.get('trades') or 0)} | "
                f"{_num(item.get('final_equity'), 3)} |"
            )
        lines.append("")

    usd_keys = {"buy_hold", "h_oc1_goldilocks", "h_oc2_risk_budget", "h_oc3_euphoria_short"}
    btc_keys = {"btc_hold", "three_line_v2", "only_l", "three_line_current"}
    _table([item for item in metrics if item.get("key") in usd_keys], "USD 口径")
    _table([item for item in metrics if item.get("key") in btc_keys], "BTC 口径（三线）")
    lines.append("## 3. 最近 20% OOS 片段")
    lines.append("")
    lines.append("| 策略 | OOS 区间 | 收益 | maxDD | Sharpe |")
    lines.append("|---|---|---:|---:|---:|")
    for item in metrics:
        oos = item.get("oos") or {}
        if not oos:
            continue
        lines.append(
            f"| {item.get('name')} | {oos.get('start')} → {oos.get('end')} | "
            f"{_pct(oos.get('total_return_pct'))} | {_pct(oos.get('max_drawdown_pct'))} | "
            f"{_num(oos.get('sharpe'))} |"
        )
    lines.append("")
    lines.append("## 4. 分年度收益（%）")
    lines.append("")
    if yearly.empty:
        lines.append("（样本不足）")
    else:
        header = "| 年份 | " + " | ".join(str(col) for col in yearly.columns) + " |"
        lines.append(header)
        lines.append("|---|" + "---:|" * len(yearly.columns))
        for year, row in yearly.iterrows():
            values = " | ".join(_pct(row[col]) for col in yearly.columns)
            lines.append(f"| {year} | {values} |")
    lines.append("")
    lines.append("## 5. 规则口径")
    lines.append("")
    lines.append(f"- Goldilocks：`profit_rsi30 ∈ [{cfg.goldilocks_profit_rsi_low:g}, "
                 f"{cfg.goldilocks_profit_rsi_high:g}]` 且 `sth_sopr_dev30 ≤ "
                 f"{cfg.goldilocks_sth_dev_max:.0%}`。")
    lines.append(f"- 分数：MVRV/NUPL/盈利 RSI/STH-SOPR 的 4 年滚动百分位加权；"
                 f"权重 {dict(cfg.score_weights)}。")
    lines.append(f"- 风险预算：score≤{cfg.cheap:g} 满仓 / 中间 {cfg.long_exposure_mid:g} / "
                 f"≥{cfg.expensive:g} 空仓。")
    lines.append(f"- 空头：近期 60 日出现过 EUPHORIA/高分 + close<200DMA + 200DMA 下行；"
                 f"{cfg.short_size:g}X，反向 {cfg.short_stop:.0%} 止损；总空 ≤{cfg.short_max_total:g}X。")
    lines.append(f"- regime 确认：{cfg.regime_confirm_days} 日；百分位窗口 "
                 f"{cfg.percentile_window_days} 天（因果）。")
    lines.append("")
    lines.append("## 6. 使用规则（研究）")
    lines.append("")
    lines.append("```bash")
    lines.append("python3 research/cli.py onchain fetch    # 抓取/增量（BGeometrics 免费 10 req/h）")
    lines.append("python3 research/cli.py onchain build    # 合并 + 派生 + QC")
    lines.append("python3 research/cli.py onchain status   # 最新状态")
    lines.append("python3 research/cli.py onchain backtest  # 回测 + 本报告")
    lines.append("```")
    lines.append("")
    lines.append("- **不要**据此直接改 `plans.csv` / 开启 `alpha_L/H/T`；先 shadow 4 周，再过 3-审核。")
    lines.append("- 数据过期（>48h）时所有信号视为不可用；实盘前必须接 stale 告警。")
    lines.append("- 免费源只有约 4 年 SOPR/盈利供应历史；全周期结论需付费源或更长历史。")
    lines.append("")
    lines.append("## 7. 复现与文件")
    lines.append("")
    lines.append("- 数据集：`KlinesData/FACTORS/1d/onchain/btc_onchain.csv.gz`（可再生、不入库）")
    lines.append("- 本报告目录：`metrics.csv` / `equity.csv` / `positions.csv` / `yearly.csv` / `latest.json`")
    lines.append("- 代码：`research/alpha_onchain/`（纯研究，不 import live 服务）")
    lines.append("")
    return "\n".join(lines) + "\n"
