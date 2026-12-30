"""Alpha v2 链上数据目录。

约定
----
- 所有指标均为 **日频、UTC 日收盘口径**；在 D 日结束后形成，最早 D+1 可用。
- 原始缓存放 ``KlinesData/FACTORS/raw/onchain/``；成品放
  ``KlinesData/FACTORS/1d/onchain/btc_onchain.csv.gz``（均被 KlinesData/.gitignore 的
  ``FACTORS/`` 覆盖，不入库）。
- 供应商定义可能不同，主源/备源在 :data:`METRICS` 里显式标注。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    id: str
    source: str
    endpoint: str
    column: str
    description: str
    required: bool = False
    min_history: str = ""


# BGeometrics 免费接口（2026-12 实测）：https://bitcoin-data.com/api/v1/<endpoint>
# 返回 JSON list[dict]，通常含 d/unixTs + 一个指标字段；解析时按“非时间字段”识别。
BGEOMETRICS_METRICS: tuple[Metric, ...] = (
    Metric("mvrv_z", "bgeometrics", "mvrv-zscore", "mvrv_z_bg",
           "MVRV Z-Score（供应商口径，4 年免费窗口；仅作对照）", required=False, min_history="2010-07"),
    Metric("mvrv", "bgeometrics", "mvrv", "mvrv_bg",
           "MVRV（供应商口径，备用交叉校验）", required=False, min_history="2010-07"),
    Metric("sopr", "bgeometrics", "sopr", "sopr",
           "SOPR（全市场已实现盈亏比）", required=False, min_history="2022-12"),
    Metric("sth_sopr", "bgeometrics", "sth-sopr", "sth_sopr",
           "STH-SOPR（短期持有者 SOPR）", required=False, min_history="2022-12"),
    Metric("lth_sopr", "bgeometrics", "lth-sopr", "lth_sopr",
           "LTH-SOPR（长期持有者 SOPR）", required=False, min_history="2022-12"),
    Metric("nupl", "bgeometrics", "nupl", "nupl_bg",
           "NUPL（供应商口径）", required=False, min_history="2022-12"),
    Metric("realized_price", "bgeometrics", "realized-price", "realized_price",
           "Realized Price（全网实现价格）", required=False, min_history="2010-07"),
    Metric("supply_profit", "bgeometrics", "supply-profit", "supply_profit",
           "BTC supply in profit（盈利 BTC 数量；除以流通供应得到 %）", required=False,
           min_history="2022-12"),
    Metric("profit_loss_ratio", "bgeometrics", "profit-loss", "profit_loss_ratio",
           "Profit/Loss Ratio（供应商口径；注意：不是 % supply in profit）", required=False,
           min_history="2022-12"),
    Metric("utxo_profit_pct", "bgeometrics", "utxos-in-profit-pct", "utxo_profit_pct",
           "% of UTXOs in profit（盈利 UTXO 占比，0-100）", required=False,
           min_history="2022-12"),
)

# CoinMetrics Community（无需 key）：https://community-api.coinmetrics.io/v4
COINMETRICS_METRICS: tuple[Metric, ...] = (
    Metric("cm_mvrv", "coinmetrics", "CapMVRVCur", "mvrv",
           "MVRV（CoinMetrics，2010-07 起，长历史主源）", required=True,
           min_history="2010-07"),
    Metric("cm_market_cap", "coinmetrics", "CapMrktCurUSD", "market_cap_usd",
           "市值 USD", required=True, min_history="2010-07"),
    Metric("cm_supply", "coinmetrics", "SplyCur", "supply_btc",
           "流通供应 BTC", required=True, min_history="2010-07"),
    Metric("cm_flow_in", "coinmetrics", "FlowInExUSD", "exchange_inflow_usd",
           "交易所流入 USD", required=False, min_history="2010-07"),
    Metric("cm_flow_out", "coinmetrics", "FlowOutExUSD", "exchange_outflow_usd",
           "交易所流出 USD", required=False, min_history="2010-07"),
)

# 默认抓取集合：7 个核心指标，留出免费档 10 req/h 的重试余量
DEFAULT_BGEOMETRICS_IDS: tuple[str, ...] = (
    "mvrv_z", "sopr", "sth_sopr", "lth_sopr", "nupl",
    "realized_price", "supply_profit",
)

# 免费/付费源的历史深度（2026-12 实测/供应商文档）
SOURCE_LIMITS: dict[str, str] = {
    "bgeometrics_free": "免费档按供应商文档返回最近 4 年；startday 更早时可能被截断",
    "coinmetrics_community": "MVRV/市值/供应自 2010-07；交易所流 2010-07 起",
}

# 需要进入 prompt/报告的核心展示字段
DISPLAY_FIELDS: tuple[tuple[str, str], ...] = (
    ("price", "BTC 价格"),
    ("mvrv", "MVRV"),
    ("mvrv_z", "MVRV Z"),
    ("nupl", "NUPL"),
    ("sopr", "SOPR"),
    ("sth_sopr", "STH-SOPR"),
    ("supply_profit_pct", "盈利供应占比%"),
    ("exchange_netflow_usd", "交易所净流 USD"),
    ("profit_rsi30", "盈利供应 RSI30"),
    ("sth_sopr_dev30", "STH-SOPR 30日偏离"),
    ("onchain_score", "链上分数 0-1"),
    ("regime", "链上状态"),
    ("goldilocks", "Goldilocks"),
)


def by_id(metric_id: str) -> Metric:
    for metric in (*BGEOMETRICS_METRICS, *COINMETRICS_METRICS):
        if metric.id == metric_id:
            return metric
    raise KeyError(f"未知链上指标: {metric_id}")


def bgeometrics_by_column(column: str) -> Metric | None:
    for metric in BGEOMETRICS_METRICS:
        if metric.column == column:
            return metric
    return None
