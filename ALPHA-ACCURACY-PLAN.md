# Alpha 值准确性 · 框架优化方案

> 状态：2026-12-09，开发分支 `dev/alpha-onchain-v2`｜**不转策略、不下单、不改 live**
> 关联：`research/alpha_onchain/`（数据/锚/回测）｜`src/valuation_anchor.py`（框架实现）

---

## 0. 结论先行

1. **不再把链上研究做成交易策略**（H-OC1/H-OC3 只作为“锚是否有效”的证据，不交易化）。
2. **Alpha 值的准确性瓶颈不是“指标不够”，而是结构问题**：
   - 单一 AI 标量、从推文叙事直接给出 0–1；
   - 没有确定性先验；
   - 置信度与数据质量/分歧脱钩；
   - 没有按“估值应有的周期”做校准（用 30/90 天去评价一个 1–2 年的慢变量）。
3. **升级方向**：在 AI 估值外面加一层 **确定性估值锚（anchor）+ 审计/校准层**：
   - 默认 `mode=audit`：只记录 AI vs anchor，不改变 AI 值；
   - 证据足够后再开 `blend`/`clamp`；
   - 评价 Alpha 值用 **365/730 天** 的排序能力，不用 30/90 天。
4. **历史证据支持这个方向**：估值锚在 730 天 Rank IC **-0.345**（t -25.7）、分桶单调性 **-0.745**；
   30/90/180 天 IC 为正（趋势/动量），说明它**不是短期方向信号**，而是慢周期估值先验。

---

## 1. 当前 Alpha 的结构问题

| # | 问题 | 后果 |
|---|---|---|
| 1 | AI 直接输出 0–1，缺少确定性先验 | 同一市场状态下，不同推文组合可能给出差异较大的值 |
| 2 | 估值每 3 天更新一次，锚数据每天变化 | 两次 AI 评审之间，Alpha 值无法反映最新链上状态 |
| 3 | 置信度主要来自样本一致性/证据维度 | 没有把“数据覆盖/过期/AI-锚分歧”纳入置信度 |
| 4 | 用 30/90 天 forecast 评价估值 | 估值是 1–2 年慢变量，短期评价会得出“无效”的错觉 |
| 5 | 没有结构化审计 AI vs 锚 vs 未来收益 | 无法回答“这次改 prompt 到底提高了多少准确性” |

**关键判断**：Alpha 值要解决的是“当前贵/便宜”的慢周期定位，不是“未来 30 天涨跌”。因此：
- 30/90 天 forecast 保留 AI 叙事判断；
- Alpha 值的校准/验证用 365/730 天；
- 锚只做慢周期先验，不强迫短期 forecast 与它一致。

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

## 3. 升级后的结构

```text
                       ┌─ onchain_anchor（日频，确定性，慢变量）─┐
tweets + external refs ┤                                          ├─> AI valuation（叙事）
                       └─ 5 维证据（盈利/机构/链上/衍生品/宏观）──┘
                                          │
                                          ▼
                       valuation_calibration（audit / blend / clamp）
                                          │
                                          ▼
                       final alpha + confidence + audit（prediction_log）
```

### L1 估值锚（确定性）

- 输入：链上分数、200MA 偏离、AHR999、F&G；
- 输出：0–1 anchor + 分量 + 覆盖率 + stale；
- 每日可算，不依赖推文；**只作为先验/对照**。

### L2 AI 估值（叙事）

- 保留现有 AI 直接输出 0–1、证据评分、forecast；
- 默认不把 anchor 写进 prompt（`prompt_inject=false`），避免改变现有行为；
- 后续可开启 prompt 注入，让 AI 解释“为什么与锚不同”。

### L3 校准层（本方案核心）

| mode | 行为 | 默认 |
|---|---|---|
| `off` | 不计算/不记录 | — |
| **`audit`** | 记录 AI/anchor/分歧，**不改 AI 值/置信** | ✅ 当前 |
| `blend` | `w×AI + (1-w)×anchor`（建议 w=0.7–0.8 起步） | 待证据 |
| `clamp` | AI 限制在 `anchor±band`（建议 band=0.20–0.25） | 待证据 |

置信度规则：
- `divergence > 0.25` → low；
- anchor 覆盖率 < 0.5 或 stale → low；
- 其余保持 AI 原置信。

### L4 审计/反馈

- `state.valuation_anchor`：最近一轮 anchor/calibration 摘要；
- `prediction_log`：追加 `valuation_anchor` / `valuation_calibration`；
- 每周/每月：用 365/730 天收益计算 AI、anchor、blend 的 Rank IC / 分桶 / 极端区精度；
- 只有审计证明 blend 优于 AI，才把 mode 从 `audit` 改为 `blend`。

---

## 4. 已实现的代码（主分支）

### AlphaEngine

- `src/valuation_anchor.py`：
  - `compute_anchor(onchain, ma200, market_reference, cfg)`；
  - `calibrate_valuation(ai, anchor, cfg, confidence)`；
  - `summarize_anchor` / `format_anchor_context`。
- `src/alpha.py`：
  - `build_market_state` 增加 `valuation_anchor`；
  - `_apply_valuation_anchor`：audit 只记录，blend/clamp 才改值/置信；
  - `_record_anchor_state`：写入 `state.valuation_anchor`；
  - `print_status` 显示 `[Anchor]`。
- `src/knowledge.py`：`log_prediction` 支持 `anchor`/`calibration` 字段。
- `config.json`：`valuation.anchor`，默认 `enabled=true, mode=audit, prompt_inject=false`。

### Research

- `research/alpha_onchain/anchor.py`：
  - 锚历史构建/评估（Rank IC、分桶、单调性）；
  - CLI：`python3 research/cli.py onchain anchor`。

### 测试

- AlphaEngine：**559 passed, 3 skipped**（含 anchor/calibration 7 项）；
- research：**234 passed**（新增 anchor 5 项）；
- `skeleton_check` exit 0。

---

## 5. 当前值影响（服务器 2026-12-08 状态）

服务器当前 AI 估值 **0.10（深度低估，medium）**，上次更新 2026-12-08 04:25Z。用当时证据计算：

- 锚分量：链上分数 0.029、200MA 偏离 -33.1%（映射 0）、AHR999 0.1704（映射 0.085）、F&G 7（映射 0.07）；
- 全分量 anchor ≈ **0.039**；若服务器没有链上数据集、只用 MA/AHR/F&G，anchor ≈ **0.048**（覆盖率 0.5）。

| 模式 | 值 | 10 档状态 | 4 档状态 | 置信 |
|---|---:|---|---|---|
| **audit（默认）** | **0.10（不变）** | 深度低估 | 极度低估 | medium |
| blend 0.9 AI / 0.1 anchor | 0.0939 | **极端投降** | 极度低估 | medium |
| blend 0.8 / 0.2 | 0.0877 | **极端投降** | 极度低估 | medium |
| blend 0.7 / 0.3 | 0.0816 | **极端投降** | 极度低估 | medium |
| clamp ±0.25 | 0.10（不变） | 深度低估 | 极度低估 | medium |

**判读**：AI 与锚方向一致（都便宜），分歧 0.06 < 0.25，所以 confidence 仍是 medium；但锚更极端。
只要开 blend，即使只给锚 10% 权重，值也会从 0.10 跌到 0.094，**10 档状态跨到“极端投降”**。
因此建议：**先上 audit（值不变）**；blend 至少等 8–12 周审计，确认 365/730 天分桶改善后再开。

## 5.1 分阶段

### Phase A（已完成，零 live 风险）

- 计算 anchor，写入 state/prediction log；
- 默认 `audit`，不改变 AI 值；
- 每日/每轮记录 AI、anchor、分歧、覆盖率、置信度。

### Phase B（2–4 周，只观察）

- 收集 ≥10 轮 audit（覆盖至少 1 个完整月/一次急跌）；
- 计算：
  - AI vs anchor 的相关/分歧分布；
  - 365/730 天分桶：AI、anchor、0.7AI+0.3anchor、0.8AI+0.2anchor；
  - 极端区（AI<0.2 / >0.8）的 730 天中位收益与胜率；
  - 置信度校准（low/medium/high 的实际误差）。
- 如果 anchor 的 730 天 IC 稳定为负，且 blend 在极端区改善精度 → 进入 Phase C。

### Phase C（2–3 周，shadow blend）

- 先 `mode=blend`、`blend_ai_weight=0.8`（只给锚 20% 权重），`prompt_inject=false`；
- 观察 4–8 周，比较 blend vs AI 的 365/730 天分桶；
- 若改善，逐步降到 0.7；若恶化，回 `audit`。

### Phase D（部署/治理）

- 服务器每日数据任务（anchor 数据新鲜度/告警）；
- 3-审核；
- 用户批准后部署；保留回滚（`mode=audit` 即回退）。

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
- 锚 **0.039–0.048 → 极端投降**；
- 市场证据：BTC $47.1K、200MA $70.4K（-33.1%）、距 ATH -62.2%；F&G 7、AHR999 0.1704；
  MVRV 0.923、NUPL -0.083、盈利供应 43.5%、链上分数 0.029、regime CAPITULATION、Goldilocks 否。
- 解释：这是**深度熊市/投降区**，不是“Goldilocks 买点”。AI 因 LTH 转入交易所 99K BTC、ETF 净流出 $1.83B
  等风险，没有给到 0.1 以下；锚只看确定性估值分量，认为已到极端投降。两者方向一致，程度不同。
- 若开 blend，0.10→0.094，10 档会从“深度低估”跨到“极端投降”；这不是小幅变化，需要用户明确同意。

## 7. 使用规则

```bash
# 研究层：锚的历史评估
python3 research/cli.py onchain anchor

# AlphaEngine：默认 audit（只记录，不改值）
# config.json -> valuation.anchor.mode = "audit"

# 只有经过 Phase B/C 证据，才改为：
# "mode": "blend", "blend_ai_weight": 0.8
```

**红线**：

- 不把 anchor 当交易信号；不启用 `alpha_L/H/T`；
- 不改 30/90 天 forecast 的口径；Alpha 值校准用 365/730 天；
- 不在没有 audit 证据时开 `blend`/`clamp`；
- 服务器部署、重启、改配置必须用户明确要求。

---

## 8. 风险与边界

| 风险 | 说明 | 应对 |
|---|---|---|
| 锚是慢变量 | 30/90/180 天 IC 为正，短期会“越贵越涨” | 只用于 365/730 天校准；不改短期 forecast |
| 样本少/周期少 | 2011–2026 只有 3–4 个周期 | 分桶/IC + 跨周期分段；不追求精确点位 |
| 免费数据延迟 | BGeometrics 实时值延迟 7 天 | audit 可用；实盘 blend 前换付费源或接受延迟 |
| AI 估值历史短 | 本地 prediction_log 只有少量样本 | 先 audit 8–12 周；不在小样本上拟合权重 |
| 锚分量相关 | 链上/200MA/AHR/F&G 有相关性 | 固定透明权重，不做全样本优化；季度复盘 |
| 过度校准 | 把 AI 拉向锚会削弱叙事信息 | 先 20% 权重；极端分歧只降置信，不强制改值 |

---

## 9. 决策点

1. 是否接受 **Phase A 默认 audit**（只记录、不改值）？→ 已实现，可随时回滚 `enabled=false`。
2. Phase B 的观察期是否按 8–12 周？建议至少覆盖一次 30%+ 回撤/反弹。
3. blend 初始权重：建议 **0.8 AI / 0.2 anchor**，而不是 50/50。
4. 是否把 anchor 注入 prompt（`prompt_inject=true`）？建议先不注入，等 audit 证明锚有增量。
5. 服务器每日数据任务由谁负责（ops 定时 vs systemd）？部署前定。
