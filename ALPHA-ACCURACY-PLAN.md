# Alpha 值准确性 · 框架优化方案

> 状态：2026-12-09，主分支｜**不转策略、不下单、不改 live**
> 关联：`tools/alpha_onchain/`（数据/锚/回测）｜`src/onchain_context.py`（数据注入）
>
> **2026-12-09 用户裁定（最终实施）**：不启用 anchor/blend/clamp；AlphaEngine 全部由 AI 评估。
> 链上数据以**原始/透明派生指标**注入 prompt（`onchain_context.enabled=true`，
> `prompt_include_scores=false`）；估值锚仅保留在 `tools/alpha_onchain/anchor.py` 做历史研究，
> **不参与估值**。下方 anchor/blend 内容是研究记录与备选方案，不是当前运行逻辑。

---

## 0. 结论先行

1. **不再把链上研究做成交易策略**（H-OC1/H-OC3 只作为“锚是否有效”的证据，不交易化）。
2. **Alpha 值的准确性瓶颈不是“指标不够”，而是结构问题**：
   - 单一 AI 标量、从推文叙事直接给出 0–1；
   - 没有确定性先验；
   - 置信度与数据质量/分歧脱钩；
   - 没有按“估值应有的周期”做校准（用 30/90 天去评价一个 4 年周期慢变量）。
3. **升级方向**：把**扩充的链上原始数据**注入 AI，由 AI 唯一评估；不做非 AI 权重：
   - `onchain_context.enabled=true`，`prompt_include_scores=false`；
   - 只记录 `state.onchain` / `prediction_log.onchain_context` 供审计；
   - 评价 Alpha 值用 **365/730 天** 的排序能力，不用 30/90 天。
4. **历史证据**：研究锚在 730 天 Rank IC **-0.345**（t -25.7）、分桶单调性 **-0.745**；
   30/90/180 天 IC 为正（趋势/动量）。这说明链上慢变量值得作为数据输入，但**不应变成固定权重**。

---

## 1. 当前 Alpha 的结构问题

| # | 问题 | 后果 |
|---|---|---|
| 1 | AI 直接输出 0–1，缺少确定性数据输入 | 同一市场状态下，不同推文组合可能给出差异较大的值 |
| 2 | 估值每 3 天更新一次，锚数据每天变化 | 两次 AI 评审之间，Alpha 值无法反映最新链上状态 |
| 3 | 置信度主要来自样本一致性/证据维度 | 没有把“数据覆盖/过期”纳入置信度 |
| 4 | 用 30/90 天 forecast 评价估值 | 估值是 4 年周期慢变量，短期评价会得出“无效”的错觉 |
| 5 | 没有结构化审计 AI 输入 vs 未来收益 | 无法回答“这次改 prompt 到底提高了多少准确性” |

**关键判断**：Alpha 值要解决的是“当前贵/便宜”的慢周期定位，不是“未来 30 天涨跌”。因此：
- 30/90 天 forecast 保留 AI 叙事判断；
- Alpha 值的校准/验证用 365/730 天；
- 链上原始指标只做输入，不强迫短期 forecast 与它一致。

---

## 2. 证据：估值锚的历史排序能力

锚定义：

```text
anchor = 0.50×链上分数（MVRV/NUPL/盈利供应/STH-SOPR）
       + 0.20×200MA 偏离映射
       + 0.20×AHR999 映射
       + 0.10×F&G/100
```

缺失分量按剩余权重归一化；0=最便宜，1=最贵。历史 2011-07→2026-12：

| Horizon | Rank IC | t | 分桶单调性 | 判读 |
|---:|---:|---:|---:|---|
| 30d | +0.105 | 7.9 | +0.78 | 趋势/动量，不是估值 |
| 90d | +0.128 | 9.6 | +0.77 | 同上 |
| 180d | +0.134 | 10.0 | +0.70 | 同上 |
| 365d | -0.023 | -1.7 | +0.39 | 弱 |
| **730d** | **-0.345** | **-25.7** | **-0.745** | **慢周期估值有效** |

730 天分桶（历史，非未来承诺）：

| anchor 区间 | N | 未来 730d 中位收益 | 胜率 |
|---|---:|---:|---:|
| 0.0–0.2（最便宜） | 877 | +418% | 99% |
| 0.2–0.4 | 891 | +287% | 92% |
| 0.4–0.6 | 1080 | +242% | 86% |
| 0.6–0.8 | 1220 | +143% | 81% |
| 0.8–1.0（最贵） | 824 | +8% | 52% |

> 注意：2011–2026 包含 BTC 早期超高增长，绝对收益不可外推；有意义的是**排序/单调性**。
> 短期（30/90/180 天）IC 为正，说明“贵”在趋势里可以更贵；不要用锚做短期择时。

---

## 3. 当前实际结构（AI 唯一评估）

```text
tweets + external refs + 链上原始指标 + 5 维证据
                    │
                    ▼
             AI valuation（0–1，唯一评估者）
                    │
                    ▼
       state.onchain / prediction_log.onchain_context
       （记录本轮输入与输出，供事后审计）
```

### L1 链上数据（原始指标）

- `onchain_context.enabled=true`；
- 注入 MVRV/MVRV-Z/NUPL/SOPR/STH-SOPR/LTH-SOPR/Realized Price/盈利供应/UTXO 盈利/交易所净流/
  盈利供应 RSI30/STH-SOPR 偏离/价格-200MA 偏离；
- `prompt_include_scores=false`：**不提供**综合评分、regime、Goldilocks、权重；
- 数据缺失/过期 fail-open，不阻塞主流程。

### L2 AI 估值（唯一评估者）

- AI 直接输出 0–1、证据评分、forecast；
- 本地不做混合/限幅/非 AI 权重；
- 置信度来自 AI 自身 + cross_check + 数据质量标记。

### L3 审计（不是校准）

- `state.onchain`：本轮链上输入摘要；
- `prediction_log.onchain_context`：每轮预测记录当时输入，便于事后复盘；
- 估值锚只保留在 `tools/alpha_onchain/anchor.py` 做历史研究，**不参与估值**。

> 备选研究（未启用）：anchor/blend/clamp；只有在未来有足够审计证据且用户明确批准时才考虑。

---

## 4. 已实现的代码（主分支）

### AlphaEngine

- `src/onchain_context.py`：
  - 读取日频数据集，注入**原始/透明派生指标**；
  - `prompt_include_scores=false`：不提供综合评分/regime/Goldilocks/权重；
  - 失败/过期 fail-open。
- `src/alpha.py`：
  - `build_market_state` 注入 `state.onchain`；
  - `print_status` 显示原始链上指标；
  - 已移除 anchor/blend/clamp 与 `_apply_onchain_conflict`。
- `src/knowledge.py`：`log_prediction` 支持 `onchain_context` 记录。
- `config.json`：`onchain_context.enabled=true`，`prompt_include_scores=false`；
  无 `valuation.anchor`。

### Research

- `tools/alpha_onchain/anchor.py`：锚历史构建/评估（Rank IC、分桶、单调性），
  **仅研究，不参与估值**；
- CLI：`python3 -m tools.alpha_onchain.cli anchor`。

### 测试

- AlphaEngine：**552 passed, 3 skipped**；
- research：**234 passed**；
- `skeleton_check` exit 0。

---

## 5. 当前值影响（服务器 2026-12-08 状态；anchor 仅研究，未启用）

服务器当前 AI 估值 **0.10（深度低估，medium）**，上次更新 2026-12-08 04:25Z。

**当前实际**：AI 是唯一评估者，值保持 0.10；下表 blend/clamp 只是研究假设，**未启用**。
用当时证据计算锚分量：链上分数 0.029、200MA 偏离 -33.1%（映射 0）、AHR999 0.1704（映射 0.085）、
F&G 7（映射 0.07）；全分量 anchor ≈ **0.039**，无链上数据集时 ≈ **0.048**。

| 模式 | 值 | 10 档状态 | 4 档状态 | 说明 |
|---|---:|---|---|---|
| **当前实际（AI-only）** | **0.10** | 深度低估 | 极度低估 | AI 唯一评估 |
| 研究假设：blend 0.9 AI / 0.1 anchor | 0.0939 | 极端投降 | 极度低估 | 未启用 |
| 研究假设：blend 0.8 / 0.2 | 0.0877 | 极端投降 | 极度低估 | 未启用 |
| 研究假设：clamp ±0.25 | 0.10 | 深度低估 | 极度低估 | 未启用 |

> 这些 blend 数字只用于说明“如果引入非 AI 权重会怎样”；当前代码不包含该逻辑。

## 5.1 当前实施与验证

### Phase A（已完成，零 live 风险）

- 链上原始指标注入 prompt（`onchain_context.enabled=true`）；
- 每轮记录 `state.onchain` / `prediction_log.onchain_context`；
- 不引入 anchor/blend/clamp，AI 是唯一评估者。

### Phase B（8–12 周，AI 审计）

- 收集每轮 AI 估值 + 当时链上输入 + 未来 365/730 天收益；
- 指标：
  - AI 估值的 365/730 天 Rank IC / 分桶单调性；
  - 极端区（AI<0.2 / >0.8）的 730 天中位收益/胜率；
  - 置信度校准（low/medium/high 的实际误差）；
  - 与“未注入链上数据”的旧轮次对比（prompt_hash 区分）。
- 如果注入链上数据后 365/730 天分桶改善，保留；如果无改善，回退 `onchain_context.enabled=false`。

### Phase C（可选，未来）

- 只有 AI 审计显示“锚作为独立审计指标有增量”时，才考虑研究层对照；
- 不引入非 AI 估值权重；任何混合/限幅都需要用户明确批准。

### 频率决定（2026-12-09）

- **AI 评估不增加**：维持周二/周四/周六 12:25 北京；估值是 4 年周期慢变量，日频 AI 会增加噪声与成本。
- **数据刷新每日一次**：服务器 03:30 UTC 运行 `AlphaEngine/tools/alpha_onchain_daily.sh`，在 04:25 UTC 评估前刷新；
- 这样既保证 AI 看到较新的链上数据，又不让估值每天漂移。

---

## 6. 值对应的市场状态

AlphaEngine 的 10 档（`src/valuation.py`）：

| 区间 | 状态 | 含义 |
|---|---|---|
| 0.0–0.1 | 极端投降 | 历史级投降底（2018-12 / 2022-06 类）：多维极值共振向下，价格远低于全网成本 |
| 0.1–0.2 | 深度低估 | 深度恐慌底（2020-03 / 2022-11 类）：投降/亏损兑现/机构撤离到极致 |
| 0.2–0.3 | 低估 | 历史底部区域：多数维度偏便宜 |
| 0.3–0.4 | 偏低估 | 普通周期低点 / 早期积累 |
| 0.4–0.5 | 中性偏下 | 观察区 |
| 0.5–0.6 | 中性偏上 | 不追区 |
| 0.6–0.7 | 偏贵 | 减少新买 |
| 0.7–0.8 | 高估 | 派发区 |
| 0.8–0.9 | 极度高估 | 牛市后段 |
| 0.9–1.0 | 泡沫/狂热 | 历史级泡沫顶 |

**当前（2026-12-08）**：
- AI **0.10 → 深度低估**（4 档：极度低估）；
- 研究锚 **0.039–0.048 → 极端投降**（仅研究，不参与估值）；
- 市场证据：BTC $47.1K、200MA $70.4K（-33.1%）、距 ATH -62.2%；F&G 7、AHR999 0.1704；
  MVRV 0.923、NUPL -0.083、盈利供应 43.5%、链上分数 0.029、regime CAPITULATION、Goldilocks 否。
- 解释：这是**深度熊市/投降区**，不是“Goldilocks 买点”。AI 因 LTH 转入交易所 99K BTC、ETF 净流出 $1.83B
  等风险，没有给到 0.1 以下；研究锚只看确定性估值分量，认为已到极端投降。两者方向一致，程度不同。
- 研究假设：如果引入非 AI 权重（blend 0.9），0.10→0.094，10 档会跨到“极端投降”；
  该逻辑**未启用**，仅用于说明差异。

## 7. 使用规则

```bash
# 研究层：估值锚历史评估（仅研究，不参与估值）
python3 -m tools.alpha_onchain.cli anchor

# AlphaEngine：AI 唯一评估 + 链上原始数据注入
# config.json -> onchain_context.enabled = true
#              -> onchain_context.prompt_include_scores = false
# 无 valuation.anchor、无 blend/clamp
```

**红线**：

- 不把 anchor 当交易信号或估值权重；不启用 `alpha_L/H/T`；
- 不改 30/90 天 forecast 的口径；Alpha 值校准看 365/730 天；
- 不在没有审计证据时引入非 AI 权重；
- 服务器部署、重启、改配置必须用户明确要求。

---

## 8. 风险与边界

| 风险 | 说明 | 应对 |
|---|---|---|
| 链上数据延迟 | BGeometrics 实时值延迟 7 天 | 只作输入；`stale` 标记；实盘前接付费源/每日任务 |
| AI 估值历史短 | prediction_log 样本有限 | 先审计 8–12 周；不在小样本上拟合 prompt/权重 |
| 数据注入改变行为 | 开启 `onchain_context` 会改变 prompt | 用 `prompt_hash` 区分新旧轮次；可回退 `enabled=false` |
| 短期评价误导 | 30/90 天不是估值的正确尺度 | 用 365/730 天分桶/IC；不改 30/90 forecast |
| 数据质量 | 供应商字段/口径可能变化 | `onchain_context` 解析容错；QC + stale 告警 |
| 过度解读 | 0.10 与 0.094 只差一个标签边界 | 看 4 档“极度低估”，不纠结 10 档标签 |

---

## 9. 决策点

1. **当前实施**：AI 唯一评估 + 链上原始数据注入；已实现。
2. **审计期**：建议 8–12 周，至少覆盖一次 30%+ 回撤/反弹。
3. **评价尺度**：365/730 天；不改 30/90 forecast。
4. **不引入非 AI 权重**：anchor/blend/clamp 仅研究，不参与估值。
5. **部署**：服务器每日数据任务、3-审核、用户明确批准后再动。
