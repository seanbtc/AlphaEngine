# Alpha v2 链上策略 · 开发总结（2026-12-09）

> 状态：研究开发完成（P0/P1/P2 原型）；**未部署、未改 live、未启用 alpha_L/H/T**
> 代码：`tools/alpha_onchain/`｜AlphaEngine：`src/onchain_context.py`（默认关闭）
> 详细报告：`research/runs/alpha-onchain/<UTC>/REPORT.md`（可再生，不入库）

## 1. 做了什么

| 层 | 产物 | 状态 |
|---|---|---|
| 数据 | BGeometrics 免费档 + CoinMetrics Community → 日频链上数据集/QC/manifest | ✅ 可回填/增量 |
| 规则 | `onchain_score`、regime、Goldilocks 代理、三线 v2 目标 | ✅ 纯函数/可测试 |
| 回测 | H-OC1 Goldilocks / H-OC2 风险预算 / H-OC3 空头 / 三线 v2 | ✅ 日频/OOS/分年度 |
| AlphaEngine | `onchain_context` 只读注入 prompt/state；默认 `enabled=false`；估值锚默认 `mode=audit` | ✅ 559 passed |
| AutoDCA | 仅研究近似；未改 runner / plans.csv | ⏸ 未接入 |

## 2. 关键结论（2026-12-09 最新回测）

> 数据：CoinMetrics 2010-07→2026-12-07（6,004 行）；BGeometrics SOPR/STH-SOPR/盈利供应 2022-12-08→2026-12-07。
> 详情：`research/runs/alpha-onchain/final-4y/REPORT.md`（4 年）与 `final-2019/REPORT.md`（2019+）。

### 2.1 Goldilocks 多头（H-OC1）是本次最好的研究结果

4 年窗口（2022-12→2026-12）：

| 策略 | 收益 | maxDD | Sharpe | 最近 20% OOS |
|---|---:|---:|---:|---:|
| H-OC1 Goldilocks | **+111.75%** | **-33.89%** | **0.83** | **+10.15%**（maxDD -11.76%） |
| Buy & Hold（USD） | +181.12% | -65.68% | 0.78 | -30.64% |
| H-OC2 风险预算 | +41.41% | -56.68% | 0.44 | -31.92% |
| H-OC3 空头 | -2.60% | -2.97% | -0.58 | 0.00% |

- 2026 年：H-OC1 **+6.34%** vs B&H **-45.52%**；2023 +49.4%、2024 +28.6%、2025 +3.7%。
- 代价：牛市明显跑输（2024 B&H +121% vs H-OC1 +28.6%），不是收益引擎，是**防守型多头**。
- 结论：**Goldilocks 比“分数 ≤0.30 就加 L”更靠谱**；值得做 shadow。

### 2.2 现行 Alpha 三线单阈值风险最高

BTC 口径（1 BTC 起，2022-12→2026-12）：

| 策略 | 最终 BTC | maxDD | 最近 20% OOS |
|---|---:|---:|---:|
| BTC 持有 | 1.000 | 0% | 0% |
| 仅 L（对照） | **1.874** | -26.70% | -11.02% |
| 三线 v2（含 H/T） | 1.822 | -27.54% | -11.30% |
| 现行三线（0.30/0.60/0.70） | **0.942** | -51.01% | -24.00% |

- 2019+ 窗口：仅 L 2.545 BTC、v2 2.401 BTC、现行 0.465 BTC（-53.5%）。
- **H/T 空头拖累**：v2 比仅 L 少约 0.05–0.14 BTC；H-OC3 独立也为负。
- 结论：**不要重新启用现行 alpha_L/H/T**；若恢复，只恢复 L，且用 Goldilocks 入场；H/T 保持 disabled。

### 2.3 估值锚：Alpha 值准确性框架（不是策略）

用同样的链上数据 + 200MA + AHR999 + F&G 构造确定性 0–1 估值锚：

```text
anchor = 0.50×onchain_score + 0.20×200MA偏离映射 + 0.20×AHR999映射 + 0.10×F&G/100
```

历史评估（2011-07→2026-12）：

| Horizon | Rank IC | t | 分桶单调性 | 解读 |
|---:|---:|---:|---:|---|
| 30d | +0.105 | 7.9 | +0.78 | 趋势/动量，非估值 |
| 90d | +0.128 | 9.6 | +0.77 | 同上 |
| 180d | +0.134 | 10.0 | +0.70 | 同上 |
| 365d | -0.023 | -1.7 | +0.39 | 弱 |
| **730d** | **-0.345** | **-25.7** | **-0.745** | **慢周期估值有效** |

- **结论**：锚是 **4 年周期估值先验**，不是 30/90 天方向信号；不要用它改短期 forecast。
- **AlphaEngine 当前不启用 anchor/blend**：只把原始链上指标交给 AI，由 AI 唯一评估；
  锚仅用于研究/对照，不参与估值。
- 当前链上状态（2026-12-07）：MVRV 0.923、NUPL -0.083、盈利供应 43.5%、分数 0.029、
  regime CAPITULATION、Goldilocks 否；锚分量偏便宜，但短期没有 Goldilocks 买点。

### 2.4 其他结论

1. **链上慢变量适合风险预算，不适合 4h 方向。** H-OC2 降低回撤但 OOS 仍负，不能单独用。
2. **Glassnode 的 Goldilocks 逻辑值得复刻，但免费数据只有约 4 年 SOPR/盈利供应历史。**
   全周期结论不足；需要付费源或更长历史才能验证 2018/2022。
3. **当前链上状态（2026-12-07）**：MVRV 0.923、NUPL -0.083、盈利供应 43.5%、分数 0.029、
   regime CAPITULATION、Goldilocks 否；属于低估/投降区，但没有 Goldilocks 买点。

## 3. 使用规则（研究）

```bash
# 抓取（BGeometrics 免费 10 请求/小时；幂等缓存）
python3 -m tools.alpha_onchain.cli fetch

# 构建数据集（不联网）
python3 -m tools.alpha_onchain.cli build

# 最新状态
python3 -m tools.alpha_onchain.cli status
python3 -m tools.alpha_onchain.cli status --json

# 回测 + 报告
python3 -m tools.alpha_onchain.cli backtest
python3 -m tools.alpha_onchain.cli backtest --start 2019-01-01 --out research/runs/alpha-onchain/2019

# 估值锚评估（不产生交易信号）
python3 -m tools.alpha_onchain.cli anchor
```

**AlphaEngine（可选）**：

```json
"onchain_context": {
  "enabled": true,
  "source_path": "KlinesData/FACTORS/1d/onchain/btc_onchain.csv.gz",
  "stale_hours": 48
}
```

- 默认 `false`；开启后只读、不联网、不下单；
- 数据过期/缺失 fail-open；
- 只作为 prompt 定量锚点，不直接改 valuation。

## 4. 红线

- 不修改 `AutoDCA/plans.csv`，不启用 `alpha_L/H/T`；
- 不部署服务器、不重启服务；
- 实盘前必须：shadow 4 周 → 3-审核 → 用户批准；
- 不用回测数字宣称“未来收益”。

## 5. 遗留

- BGeometrics 免费档约 4 年历史（SOPR/盈利供应）；全周期需付费源；
- CoinMetrics `flash` 初值可能修订；
- 三线 v2 是日频近似，未计资金费/强平/基差；
- P3 AutoDCA 接入未做；
- P2 AlphaEngine 仅默认关闭的原型，未做 shadow 观察表。
