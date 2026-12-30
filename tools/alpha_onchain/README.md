# alpha_onchain — Alpha v2 链上研究层

> 状态：研究原型（2026-12-09）｜**不 import live 服务、不下单、不改 plans.csv**
> 计划文档：`AlphaEngine/ALPHA-V2-ONCHAIN-PLAN.md`｜开发总结：`SUMMARY.md`

## 1. 它做什么

把 Glassnode 公开的“链上成本/盈利指标 → 日频可解释规则”方法论，落到我们自己的免费数据上：

- **数据层**：BGeometrics 免费档（MVRV-SOPR-STH/LTH-SOPR-NUPL-Realized Price-盈利供应占比）+ CoinMetrics Community（MVRV/市值/供应/交易所流，长历史）；
- **规则层**：链上分数（0=最便宜，1=最贵）、regime（CAPITULATION/GOLDILOCKS/NEUTRAL/EUPHORIA）、Goldilocks 代理、三线 v2 目标；
- **回测层**：H-OC1 Goldilocks 多头、H-OC2 链上风险预算、H-OC3 极端贪婪空头、Alpha 三线 v2 近似；
- **报告层**：`REPORT.md` + `metrics.csv/equity.csv/positions.csv/yearly.csv/latest.json`。

**它不是**：不是 Glassnode 官方模型复刻，不是实盘策略，不是 4h 方向信号。精确变换/参数未公开，复刻只做“逻辑假设”。

## 2. 快速开始

```bash
# 1) 抓取（幂等缓存；BGeometrics 免费档 10 请求/小时）
python3 -m tools.alpha_onchain.cli fetch

# 2) 合并 + 派生 + QC（不联网）
python3 -m tools.alpha_onchain.cli build

# 3) 最新状态（人读/JSON）
python3 -m tools.alpha_onchain.cli status
python3 -m tools.alpha_onchain.cli status --json

# 4) 回测 + 报告（默认全样本；可指定区间）
python3 -m tools.alpha_onchain.cli backtest
python3 -m tools.alpha_onchain.cli backtest --start 2019-01-01 --out research/runs/alpha-onchain/2019

# 5) 估值锚评估（不产生交易信号）
python3 -m tools.alpha_onchain.cli anchor
```

也可以直接跑脚本：

```bash
python3 AlphaEngine/tools/alpha_onchain/cli.py fetch
python3 AlphaEngine/tools/alpha_onchain/cli.py build
```

## 3. 数据与产物

| 路径 | 内容 | 是否入库 |
|---|---|---|
| `KlinesData/FACTORS/raw/onchain/bgeometrics/*.csv.gz` | BGeometrics 原始缓存 | 否（`FACTORS/` 已忽略） |
| `KlinesData/FACTORS/raw/onchain/coinmetrics/btc_daily.csv.gz` | CoinMetrics 原始缓存 | 否 |
| `KlinesData/FACTORS/1d/onchain/btc_onchain.csv.gz` | 合并 + 派生后的日频数据集 | 否 |
| `KlinesData/FACTORS/1d/onchain/manifest.json` | 构建时间/覆盖/缺失/QC/来源 | 否 |
| `research/runs/alpha-onchain/<UTC>/` | 回测报告与明细 | 否（`research/runs/` 已忽略） |

### 主要列

- 价格/估值：`price`、`market_cap_usd`、`realized_cap_usd`、`mvrv`、`mvrv_z`、`mvrv_z_calc`、`mvrv_z_bg`、`nupl`、`realized_price`
- 行为：`sopr`、`sth_sopr`、`lth_sopr`、`supply_profit_pct`、`utxo_profit_pct`、`exchange_netflow_usd`
- 趋势：`sma200`、`price_to_sma200`、`sma200_slope_30d`
- 派生：`profit_rsi30`、`sth_sopr_dev30`、`sth_sopr_z30`、`sth_sopr_vol30`、`nupl_vol30`
- 百分位：`mvrv_pct`、`nupl_pct`、`profit_rsi30_pct`、`sth_sopr_pct`
- 信号：`onchain_score`、`regime`、`regime_code`、`goldilocks`

## 4. PIT（点时）约定

1. 日频指标在 **D 日结束后** 形成，最早 **D+1** 使用；回测统一 `signal.shift(1)`。
2. 百分位用 **4 年滚动窗口**（`percentile_window_days=1460`，`min_periods=365`），只回看，不做全样本标准化。
3. regime 使用 **2 日确认 + 滞回**；首日从 `NEUTRAL` 开始。
4. 数据供应商可能修订历史（CoinMetrics `flash`）；缓存保留 `fetched_at`，回测用当时快照。
5. 免费 BGeometrics 的实时值延迟 7 天；用于研究/影子可以，用于实盘前必须换付费源或接受延迟。

## 5. 规则口径（第一版，可配置）

### 链上分数

`score = 0.35×pct(MVRV) + 0.25×pct(NUPL) + 0.20×pct(profit_rsi30) + 0.20×pct(STH-SOPR)`；
缺失分量按剩余权重归一化。0=最便宜，1=最贵。

### regime

优先级：`CAPITULATION > EUPHORIA > GOLDILOCKS > NEUTRAL`

| 状态 | 条件（任一命中） |
|---|---|
| CAPITULATION | `MVRV Z ≤ 0` / `NUPL ≤ 0` / 盈利供应 ≤50% / `SOPR < 0.98` |
| EUPHORIA | `MVRV Z ≥ 7` / `NUPL ≥ 0.75` / 盈利供应 ≥95% / `SOPR ≥ 1.05` |
| GOLDILOCKS | `profit_rsi30 ∈ [52,65]` 且 `sth_sopr_dev30 ≤ 4%` |
| NEUTRAL | 其余 |

### 三线 v2（研究近似）

- L 目标 1X：`regime ∈ {CAPITULATION, GOLDILOCKS}` 或 `score ≤ 0.25`；
- H/T 目标：**近期 60 日出现过 EUPHORIA/高分** 且 `close < 200DMA` 且 `200DMA` 下行；
- H/T 单腿 0.25X、总空 ≤0.5X、反向 15% 止损；
- 回测为 BTC 计价近似，不含资金费/强平/基差。

> 这些都是**待验证假设**，不是实盘参数。第一版报告已经显示：H/T 空头在 2019–2026 没有正边际，保持 disabled 是合理的。

## 6. 估值锚（Alpha 值准确性框架）

`python3 -m tools.alpha_onchain.cli anchor` 计算并评估 0–1 估值锚：

```text
anchor = 0.50×onchain_score + 0.20×200MA偏离映射 + 0.20×AHR999映射 + 0.10×F&G/100
```

- **不是策略**：不产生入场/出场，只回答“当前市场相对历史贵/便宜”；
- 历史结果（2011-07→2026-12）：**730 天 Rank IC -0.345**（t -25.7）、分桶单调性 -0.745；
  365 天 IC -0.023；30/90/180 天 IC 为正（趋势/动量）。
- 解释：它是 **4 年周期估值先验**，不是 30/90 天方向信号；AlphaEngine 的 30/90 天 forecast
  不应被它强行约束。校准/评估应看 365/730 天。
- **AlphaEngine 当前不启用 anchor/blend**：只把原始链上指标交给 AI，由 AI 唯一评估；
  锚仅用于研究/对照，不参与估值。
- 接入：`AlphaEngine/config.json` → `onchain_context.enabled=true`，
  `prompt_include_scores=false`；无 `valuation.anchor`。

## 7. 如何读报告

> **口径**：报告分两张表——USD 口径（B&H / H-OC1/2/3）与 BTC 口径（三线 / 仅 L / BTC 持有）。
> 三线策略的目标是“BTC 数量增加”，看 BTC 表；不要拿 USD 收益去比较。

1. **先看“0. 先看结论”**：H-OC1/2/3 与三线 v2 的机械结果；
2. **看“2. 全样本指标”**：总收益/maxDD/Sharpe/暴露/换手；
3. **看“3. 最近 20% OOS”**：样本外是否仍有边际；
4. **看“4. 分年度”**：是否只靠单一年份；
5. **看限制**：免费源只有约 4 年 SOPR/盈利供应历史；H-OC1 不能覆盖 2018/2022 全周期。

**不要**只看总收益。链上策略是慢变量，重点看：
- maxDD 是否下降；
- 2022/2026 回撤是否改善；
- 是否只是“少赚 beta”；
- 空头腿是否在牛市爆仓。

## 7. 与 AlphaEngine 的接入（P2，默认关闭）

`AlphaEngine/config.json` 已新增：

```json
"onchain_context": {
  "enabled": false,
  "source_path": "KlinesData/FACTORS/1d/onchain/btc_onchain.csv.gz",
  "stale_hours": 48,
  "score_cheap": 0.25,
  "score_expensive": 0.75
}
```

- `enabled=false`（默认）→ 行为与现在完全一致；
- 开启后，AlphaEngine 只读最后一行，注入 prompt/state，**不直接改 valuation、不下单**；
- 失败/缺失/过期 → fail-open，主流程继续；
- 建议先 shadow 4 周，对比 AI 估值 vs 链上分数 vs 未来收益，再决定是否提高权重。

## 8. 安全边界

- 本包**不 import** `AutoDCA` / `TradeSync` / `BStrategy` / `Web`；
- 不修改 `plans.csv`、不启用 `alpha_L/H/T`、不写服务器；
- 回测/报告只是研究证据；实盘改动必须走 3-审核 + shadow + 用户批准；
- 免费数据源有许可/限速限制；商业使用/对外发布前先确认供应商条款。

## 9. 已知限制

- BGeometrics 免费档约 4 年历史（SOPR/STH-SOPR/盈利供应），全周期结论不足；
- CoinMetrics 部分数据是 `flash` 初值，可能修订；
- `NUPL` 在缺失时由 `1 - 1/MVRV` 派生，与供应商口径可能有小差异；
- `% supply in profit` 由 BGeometrics `supply_profit / 流通供应` 派生；`profit-loss` 端点返回的是
  Profit/Loss Ratio（可能极大），**不能**当盈利供应占比使用；
- `MVRV Z` 主口径用扩展窗口 z（因果、全历史一致），BGeometrics 4 年 z 仅作对照；
- 三线回测是日频近似，未建模资金费、强平、基差、下单滑点；
- 样本只有 3–4 个周期，任何“显著”都要打折看。
