# Alpha v2 · 链上策略升级计划

> 状态：**计划稿，待用户确认**（2026-12-09，2-开发 起草）
> 范围：`AlphaEngine`（估值/信号）+ `AutoDCA` Alpha 三线（L/H/T，执行）+ `research/factors`（数据/验证）
> 红线：本计划**不改 live、不下单、不部署**；所有新逻辑先影子/回测，过 gate 后再谈实盘。
>
> **2026-12-09 最终裁定**：不转策略、不启用 `alpha_L/H/T`；AlphaEngine 采用 **AI 唯一评估**，
> 链上数据以原始/透明派生指标注入 prompt（`onchain_context.enabled=true`、`prompt_include_scores=false`）；
> **不启用 anchor/blend/clamp**，估值的 anchor 仅保留在 `research/alpha_onchain` 做历史研究。

---

## 开发状态（2026-12-09，dev 分支）

- **P0 数据层已落地**：`research/alpha_onchain/`（BGeometrics + CoinMetrics → 日频数据集/QC/manifest），
  `python3 research/cli.py onchain fetch|build|status`；CoinMetrics 实测 2010-07→2026-12-07 共 6004 行。
- **P1 研究原型已落地**：H-OC1/2/3 + 三线 v2 日频回测与报告（`onchain backtest`）；
  Goldilocks/SOPR 依赖 BGeometrics 免费档（约 4 年），长历史 H-OC2/3 用 CoinMetrics MVRV/NUPL。
- **P2 AlphaEngine 已落地**：`src/onchain_context.py` + `config.json` `onchain_context`
  （`enabled=true`、`prompt_include_scores=false`）：只注入原始/透明派生指标，AI 唯一评估；
  不直接改估值/下单；AlphaEngine 测试 552 passed / 3 skipped。
- **P3 仅研究近似**：三线 v2 在 `research/alpha_onchain/backtest.py` 模拟；**未改 AutoDCA runner/plans.csv**，
  `alpha_L/H/T` 仍 disabled。
- **首轮结果（2022-12→2026-12，BGeometrics 4 年）**：
  - H-OC1 Goldilocks 多头 **+111.75%**，maxDD **-33.89%**，Sharpe **0.83**；最近 20% OOS **+10.15%**
    vs B&H **-30.64%**；2026 **+6.34%** vs B&H **-45.52%**（防守型多头，牛市跑输）。
  - H-OC2 风险预算 +41.41% / maxDD -56.68% / OOS -31.92% → 单独使用不合格。
  - H-OC3 空头 -2.60% → 负边际，停止。
  - BTC 口径：仅 L **1.874 BTC**、三线 v2 1.822 BTC、现行单阈值 **0.942 BTC**（1 BTC 起）；
    H/T 空头拖累，**保持 disabled**。
- **研究结论（不执行）**：不要重新启用现行 `alpha_L/H/T`；H/T 无正边际。该策略线已按用户决定放弃。
- **未做**：服务器部署、live 启用、付费数据、全周期 SOPR/盈利供应历史、3-审核。

### 2026-12-09 最终实施：AI 唯一评估 + 链上原始数据

用户决定**放弃以策略方式改造**，并选择 **audit / AI 唯一评估**：

- `onchain_context.enabled=true`：把 MVRV/MVRV-Z/NUPL/SOPR/STH-SOPR/LTH-SOPR/Realized Price/
  盈利供应/UTXO 盈利/交易所净流/盈利供应RSI30/STH-SOPR偏离/价格-200MA偏离注入 prompt；
- `prompt_include_scores=false`：不注入综合评分、regime、Goldilocks、权重；
- **不启用 anchor/blend/clamp**；`src/valuation_anchor.py` 已移除；
- 审计：`state.onchain` + `prediction_log.onchain_context` 记录每轮输入，供事后复盘；
- 研究锚（`research/alpha_onchain/anchor.py`）只做历史研究，不参与估值；
- 评价 Alpha 值用 **365/730 天** 的排序能力，不用 30/90 天。

---

## 0. 一句话结论

Glassnode 的链上策略不是“看指标猜涨跌”，而是把 **链上成本/盈利指标** 做成 **日频、可解释、可回测的风险收益区间过滤器**：在“多数人小幅盈利、短期持有者不恐慌”的 Goldilocks 区间做多，在极端贪婪/派发区降风险，并用 walk-forward + OOS + 成本后净值验证。

我们应当用它升级 **AlphaEngine 的估值输入**和 **Alpha 三线的执行规则**，而不是在 4h OHLCV 上再加一套方向信号。

---

## 1. Glassnode 策略拆解

### 1.1 两条产品线，一套方法论

| 产品 | 时间 | 定位 | 公开程度 |
|---|---|---|---|
| **Bitcoin Sharpe Signal（BSS）** | 2024-02 公开 | 链上 ML 多头入场信号，0–1 置信分，>0.5 做多 | 披露核心输入 + Goldilocks 阈值；变换/参数未公开 |
| **Alpha Lab** | 2026-09 beta | 用 ML 搜索“1–2 个条件”的可读启发式规则 | 披露方法论 + 示例规则；具体搜索空间/参数未公开 |

两者共享同一条研究链：**链上指标 → 变换（RSI/z-score/波动率/百分位）→ 浅层决策树/随机森林 → 可读规则 → walk-forward/OOS/实盘跟踪**。

### 1.2 BSS 的基本逻辑

官方文档披露：

- **目标**：long-only BTC 入场信号，设计目标是“最小化下行风险、捕捉上涨趋势、提高风险调整后收益”。
- **输出**：0–1 置信分；**>0.5 历史上对应更好的风险调整后表现**。
- **频率**：每天 04:00 UTC 刷新，标准版有 **1 天滞后**（PiT 版本可同日）。
- **核心输入**（4 个 Indicator）：
  - **I**：entities' profit momentum（实体盈利动量，基于“盈利实体占比”的变换）
  - **II**：refined MVRV（MVRV 的统计强化版）
  - **III**：recent STH-SOPR steadiness（短期持有者 SOPR 的稳定性/平稳度）
  - **IV**：momentum of % circulating supply in profit（盈利供应占比的动量）
- **Goldilocks 规则（公开）**：
  - `Indicator I ∈ [52, 65]`
  - `Indicator III < 4%`
  - 两个条件同时满足 → “prime area to improve risk-adjusted return”。
- **短方向**：另有 BSS Short（>0.5 对应下跌风险）和 Goldilocks Short，说明同一套链上特征也用于风险/做空，但公开细节更少。
- **回测口径**：公开图表按 0.1% 手续费计，对比 buy-and-hold；官方强调保守、控回撤，不是追求最高收益。

**经济逻辑**：链上成本基础（realized cap / cost basis）决定持有者的盈亏位置；当多数人处于“小幅盈利”、短期持有者没有恐慌抛售时，卖压有限、上行不对称；当盈利极端（>90% 供应盈利、MVRV Z 极高）时，派发风险上升；当深度亏损/投降时，长期赔率改善但趋势可能仍向下，所以 BSS 选择“Goldilocks”而不是“越便宜越买”。

### 1.3 Alpha Lab 的方法论（更接近我们能复刻的部分）

官方文章披露的流程：

1. **先定投资问题**：例如“哪些指标历史上能识别 BTC 的好买点？”
2. **给每一天打标签**：按未来市场实际走势标记“好买点/非好买点”（label 定义 truth）。
3. **特征扩展**：每个基础指标展开为多种变换（z-score、RSI、均线、波动率、百分位等）。
4. **浅层树搜索**：随机森林，**树深上限 2**，固定 trial budget；每条从根到“yes”的路径就是一条 1–2 个条件的规则。
5. **按交易结果评分**：不是按分类准确率，而是按规则实际策略的收益/Sharpe/回撤/命中率/频率评分。
6. **验证三件套**：
   - walk-forward（只用更早数据训练，评估更晚时期）；
   - **最近 20% 历史作为 OOS holdout**，不参与搜索；
   - 规则入库后 **live evaluation**，用新数据持续跟踪。
7. **报告净值**：收益和 Sharpe 都扣 slippage；并做参数敏感性检查（阈值/窗口附近是否稳定）。

**公开示例**（说明“可读规则”长什么样）：

- `Percent Entities in Profit RSI(30) > 51.8 AND NUPL Volatility(30) ≤ 1.71`
- 另一条 30 日 RSI 规则：自 2023-07 回测约 +19%，跑赢同期买入持有；最大回撤约 20% vs BTC 约 53%（公开报道，未经独立审计，仅作方向参考）。

### 1.4 我们不能直接照搬的部分

- 精确的变换公式、窗口、阈值、特征权重、训练集/标签定义均未公开；
- BSS 的 4 个 Indicator 是 Glassnode 加工后的专有序列，不是原始 MVRV/SOPR；
- Alpha Lab 的随机森林搜索空间和评分函数未公开；
- 公开业绩是 vendor backtest / live track record，存在选择偏差与生存偏差。

**正确做法**：把公开规则当作**可证伪的假设**，用我们自己的免费数据复刻“逻辑”，不追求复刻“数字”；复刻结果只用于判断方向，不当作 Glassnode 官方业绩。

---

## 2. 我们自身的资产与缺口

### 2.1 AlphaEngine（信号源）

现状：

- 抓取 @glassnode 推文 → AI 分析 → 输出 **0–1 估值**（10 档）+ 证据评分 + 预测；
- 外部参考只有 **F&G / AHR999 / 200MA / 周期上下文**；
- 更新频率 **周二/周四/周六 12:25（北京）**；
- 无仓位、无发单；`state.json` v2 只有 `valuation`，没有确定性链上块；
- 估值本质是 **AI 对推文叙事的解读**，不是可回测的链上因子。

缺口：

- 没有 MVRV / SOPR / NUPL / STH-SOPR / 盈利供应占比等确定性指标；
- 没有“估值 → 未来收益”的校准回测；
- 没有把“贵/便宜”拆成“风险区间/机会区间”的状态机；
- AI 可能漏读推文、被单条叙事带偏，估值缺少量化锚。

### 2.2 Alpha 三线（执行端）

现状（`AutoDCA/ALPHA-THREE-LINE.md`）：

- L/H/T 三条线，每条目标 1X = UM 账户 BTC 数量 B；
- 单一 Alpha 阈值：`L 加 ≤0.30`、`L 减 ≥0.60`、`H/T 加 ≥0.70`、`H 减 ≤0.30`、`T 减 ≤0.40`；
- 日频检查，Alpha 过期 **>96h** 拒绝下单；
- 当前 `alpha_L/H/T` 均 `enabled=0`；现有 BTCUSD1 LONG 约 0.23 BTC 保留。

已知问题（6 年代理回测，`ALPHA-CURVE-BACKTEST.md`）：

- **1X H/T 空头在 2020 牛市爆仓**（2020-11-30 权益转负）；
- 仅 L：最终 1.192 BTC（+19.2%），DD 30.6%；
- 三线 + 200SMA 趋势过滤 + 空头 0.25X：2.847 BTC（+184.7%），DD 39.5%；
- 结论：**空头结构风险是主因，曲线微调不能解决**；H/T 必须有趋势过滤、仓位上限、止损。

### 2.3 研究/数据层

已有：

- `research/factors`：171 因子 / 17 族，含 4 个 BTC 链上因子（blockchain.com：tx/addr/fees/hash，日频 +1D 对齐）；
- 回测/验证基建：`prereg`、`pbo`、`tail_gate`、`multistart`、`dd_stress`、`neighbors`、`review_pack`、`negative_results`；
- 日频外部数据对齐约定（`--daily-lag 1D`），PIT 已验证；
- `KlinesData` 有 BTC 日线全历史，可直接做 2011–2026 日频回测。

缺口：

- 没有 MVRV/SOPR/NUPL/STH-SOPR/盈利供应占比；
- `onchain` 族只有 4 个“网络活跃度”代理，且 4h IC 全负、未入选；
- 没有“链上估值 → Alpha 三线”的回测。

### 2.4 数据源可行性（本机 2026-12-09 实测）

| 源 | 内容 | 历史 | 限制 | 结论 |
|---|---|---|---|---|
| **BGeometrics / bitcoin-data.com** | MVRV Z、MVRV、SOPR、STH-SOPR、LTH-SOPR、NUPL、Realized Price、Supply in Profit/Loss、交易所净流、UTXO 盈利占比、CDD 等 248+ | vendor 称 2009 起；实测 2024 序列可取，起点待 P0 核验 | 免费 **10 req/h**；实时值 **延迟 7 天**；历史可回填 | **P0 首选**，一次回填 + 每日增量 |
| **CoinMetrics Community** | `CapMVRVCur`、`CapMrktCurUSD`、`SplyCur`、交易所流入/流出 | 2010-07 起 | 指标少；部分数据 `status=flash`（初值会修订） | **交叉校验/备源** |
| **blockchain.com** | tx/addr/fees/hash/transfer/mempool | 2009 起 | 仅网络活跃度，不是估值 | 已有，保留 |
| **DefiLlama** | 稳定币供应、TVL | 2017 起 | 非 BTC 专属 | 已有，保留 |
| **Glassnode API** | 全套 BSS/Alpha Lab 指标 | 长 | Advanced $49/月（年付）仅 Light API：14 天历史、50 calls/day；Professional $584/月（年付） | **暂不购买**；只在免费源不足/需要官方 BSS 实盘确认时评估 |

> BGeometrics 付费档：$18/月（200 req/h）或 $25/月（500 req/h），可去掉 7 天延迟；如果 P3 要上实盘，优先这档，而不是 Glassnode Professional。

---

## 3. 升级总设计：三层，慢变量，先影子

```text
┌──────────────────────────────────────────────────────────────┐
│ L1 数据层（research/factors/onchain）                          │
│  BGeometrics + CoinMetrics + blockchain.com                   │
│  日频、PIT +1D、QC、manifest、可回填/增量                       │
└──────────────────────────────┬───────────────────────────────┘
                               │
┌──────────────────────────────▼───────────────────────────────┐
│ L2 信号层（AlphaEngine/src/onchain_context.py）                │
│  onchain_score (0-1) + regime + goldilocks + 分量解释          │
│  透明规则/固定权重，不做黑箱 ML；AI 负责解释与冲突说明           │
└──────────────────────────────┬───────────────────────────────┘
                               │
┌──────────────────────────────▼───────────────────────────────┐
│ L3 执行层（AutoDCA/spotdca/alpha_targets.py）                  │
│  Alpha 三线 v2：L 机会区加、H/T 仅在 euphoria+趋势确认+上限     │
│  默认 enabled=0；shadow → paper → 小仓 live                    │
└──────────────────────────────────────────────────────────────┘
```

设计原则：

1. **慢变量**：所有链上指标日频；只在日频做 regime/仓位，不做 4h 方向。
2. **可解释**：第一版不用 ML，只用固定分位/固定阈值/固定权重；每条规则可手算。
3. **先影子**：新分数先进 `state.json` 的 `onchain` 块和 shadow 日志，不直接改估值/下单。
4. **只降风险，不放大风险**：任何 overlay 先证明“回撤下降”，再谈“收益提升”。
5. **失败即停**：每个假设预注册，Gate 不过写负结果，不“再调一版”。

---

## 4. 分阶段路线图

### P0 · 数据底座（第 1 周，3–5 人日）

**目标**：把链上日频数据做成和现有因子层同构、可回测、可增量的资产。

**任务**：

1. `research/factors/sources.py` 新增：
   - `fetch_bgeometrics(metrics, start, end)`：分页/限速/重试/缓存到 `KlinesData/FACTORS/raw/onchain/`；
   - `fetch_coinmetrics(metrics, start, end)`：交叉校验 + 备源；
   - 统一返回 `DataFrame(index=UTC date, columns=metric)`，带 `source/as_of/fetched_at`。
2. `research/factors/onchain.py`（或 `compute.py` 新函数）计算派生因子：
   - `oc_mvrv`、`oc_mvrv_z`、`oc_realized_price`、`oc_sopr`、`oc_sth_sopr`、`oc_lth_sopr`、`oc_nupl`；
   - `oc_supply_profit`（% 供应盈利）、`oc_utxo_profit`（% UTXO 盈利）、`oc_exchange_netflow`；
   - `oc_profit_rsi30`（盈利供应占比的 RSI30）、`oc_nupl_vol30`（NUPL 30 日波动率）、`oc_sth_sopr_z30`（STH-SOPR 30 日 z-score/稳定度代理）；
   - `oc_mvrv_pct`、`oc_nupl_pct`（全历史百分位，因果滚动或扩展窗口，禁止全样本标准化）。
3. `catalog.py` 增加元数据（族 `onchain`、来源、warmup、PIT）。
4. 产物：`KlinesData/FACTORS/1d/onchain/*.csv.gz` + `manifest.json`（含数据版本 sha256、覆盖、缺口、源 QC）。
5. 测试（新增 ≥6 项）：
   - 解析/字段映射/时区；
   - 日频 +1D 对齐无未来函数；
   - 缺失/重复/乱序处理；
   - 交叉源 MVRV 一致性；
   - stale 标记；
   - 限速/重试失败降级。

**验收**：

- 2011→2026 日频覆盖 ≥95%；MVRV/SOPR/NUPL 无全空；
- BGeometrics vs CoinMetrics 的 MVRV 重叠期相关性 ≥0.99（或中位绝对差 <1%）；
- `py_compile` + `research/tests` 全过；
- 不触碰 live、不写 AlphaEngine 运行态。

---

### P1 · 规则复刻与事件研究（第 2–3 周，5–8 人日）

**目标**：用我们自己的数据回答“Glassnode 公开逻辑在 BTC 上是否有可用的边际”，而不是先改实盘。

**预注册假设（每个都写 `prereg`）**：

| ID | 假设 | 规则（第一版） | 主要 Gate |
|---|---|---|---|
| **H-OC1** | Goldilocks 多头 | `RSI30(% supply in profit) ∈ [52,65]` 且 `STH-SOPR 稳定度 < 4%` → 次日做多/持有；条件失效或 10 日退出 | OOS 净收益 > B&H 或 maxDD 降低 ≥10pp；跨 2013/2017/2021/2025 周期方向一致 |
| **H-OC2** | 链上风险预算 | 用 MVRV Z / NUPL / 盈利供应占比的滚动百分位合成 `risk_score`；`risk_score` 高 → L 仓位 0/0.5/1 | OOS 收益 ≥ B&H×0.9 且 maxDD 降低 ≥10pp；2022/2026 回撤改善 |
| **H-OC3** | 极端贪婪做空 | `MVRV Z > 7` 或 `NUPL > 0.75` 或 `% supply profit > 95%` **且** `close < 200DMA` → H/T 小仓做空；硬止损 | 2020 牛市不爆仓；2021/2025 顶部有正收益；maxDD < 25% |

> 注：Glassnode 的 Indicator I/III 是加工后的专有序列，精确变换未公开。H-OC1 第一版用 `RSI30(% supply in profit)` 作为 I 的代理、用 STH-SOPR 的 30 日 z-score/波动率/均值偏离作为 III 的代理；最多 3 个变体，全部预注册，不追求复刻官方数字。

**方法**：

- 数据：BTC 日线 2011–2026；`+1D` 对齐；成本 0.1%/边 + 资金费（永续）/滑点；
- 训练/验证：2011–2020 训练，2021–2023 验证，**2024–2026 OOS**（或按 prereg 固定）；
- walk-forward：每年滚动训练/下一年评估；
- 稳健性：参数 ±1 步、阈值附近平台、block bootstrap（30/90 天块）、PBO/DSR；
- 多起点：不同起始日；压力窗口：2020-03、2020-11 牛市、2021-11 顶、2022 熊、2026 瀑布；
- 负结果入库：`research/negative_results`。

**产物**：

- `research/alpha-onchain/`：`DATA.md`、`H-OC1.md`、`H-OC2.md`、`H-OC3.md`、`RESULTS.md`；
- 一条“可执行规则”的伪代码 + 净值曲线 + 分年度表 + 压力测试；
- `research/registry` prereg/negative 记录。

**决策门**：

- 至少 1 条假设通过 OOS + 压力 + 参数稳健性 → 进入 P2/P3；
- 全部失败 → 停止，Alpha 三线维持现状（继续 disabled），写负结果；
- 不允许“再调一版试试”。

---

### P2 · AlphaEngine v2（第 3–4 周，4–6 人日）

**目标**：把确定性链上分数注入 AlphaEngine，但不立刻改变 AI 估值。

**新增 `src/onchain_context.py`**：

- 读取 P0 产物（只读，不发网络请求）；
- 计算：
  - `onchain_score` 0–1（0=最便宜，1=最贵）：第一版用固定权重/固定分位，例如
    `0.35×pct(MVRV Z) + 0.25×pct(NUPL) + 0.20×pct(profit_rsi30) + 0.20×pct(STH-SOPR)`；
  - `regime`：`CAPITULATION / GOLDILOCKS / NEUTRAL / EUPHORIA / DISTRIBUTION`（固定阈值 + 2 日确认 + 滞回）；
  - `goldilocks`：bool + 条件明细；
  - `components`：每个指标的原值/分位/方向，便于审计。
- 失败/过期 → `available=false`，主流程继续（fail-open），打印 `[Onchain]` 日志。

**AlphaEngine 接入**：

- `config.json` 新增 `onchain_context`（`enabled=false` 默认；`source_path`、`stale_hours`、`weights`、`regime` 阈值）；
- `build_market_state()` 增加 `onchain` 块；
- prompt 增加“链上定量锚点”小节（≤15 行）：MVRV Z / NUPL / SOPR / STH-SOPR / 盈利供应 / 交易所净流 / regime / goldilocks；
- prompt 要求：AI 必须解释“AI 估值 vs onchain_score”的分歧；分歧 >0.25 时 `valuation.confidence=low`；
- `state.json` 增加 `onchain` 与 `valuation.cross_check.onchain`（保留旧字段兼容）；
- `--status`、钉钉分析帖、Web 面板增加一行链上摘要；
- 测试 ≥8 项：stale/缺失、分数边界、regime 滞回、prompt 渲染、state 迁移、confidence 降级、无未来函数。

**影子模式（4–8 周）**：

- 每轮记录：`ai_valuation`、`onchain_score`、`regime`、`goldilocks`、未来 30/90 天收益；
- 产出校准表：AI vs 链上 vs 等权 vs 未来收益；计算 Brier/方向命中/分档收益；
- **不改变现有估值输出、不改变 Alpha 三线阈值**。

**验收**：

- 无 Traceback；prompt 增量 <10% tokens；数据过期不阻塞；
- shadow 4 周内至少覆盖 8 轮；分歧/命中率有报告；
- 是否把 `onchain_score` 纳入 `alpha_effective` 由 shadow 结果决定（默认权重 0）。

---

### P3 · Alpha 三线 v2（第 4–6 周，8–12 人日）

**目标**：把“单一 Alpha 阈值”升级为“链上 regime + 趋势确认 + 空头限速”，先回测、再 shadow、最后小仓。

**接口改动**：

- `AutoDCA/spotdca/alpha_state.py`：
  - 读 `state.onchain`；返回 `onchain_available/score/regime/goldilocks`；
  - 新增 `alpha_effective`：`w_onchain×onchain_score + (1-w_onchain)×ai_valuation`；`w_onchain` 默认 0（兼容旧行为）；
  - stale 规则：AI valuation >96h 或 onchain >48h → 不可用（可分别配置）。
- `AutoDCA/spotdca/alpha_targets.py`：
  - `ThreeLineConfig` 新增 `short_confirm_days`、`short_max_ratio`、`stop_loss_pct`、`min_hold_days`、`use_onchain_regime`；
  - 保持旧阈值路径；新路径用 `regime` + `alpha_effective`。
- `AutoDCA/spotdca/runner.py`：
  - `_evaluate_alpha_line` 记录 `onchain_regime/goldilocks/alpha_effective`；
  - 日志/钉钉显示“AI 估值 / 链上分数 / regime / 动作原因”。
- `plans.csv`：
  - 新增列/计划保持 `enabled=0`；v2 由 `alpha_v2.enabled` feature flag 控制；
  - 初始只启用 `alpha_L`，H/T 继续 0。

**v2 规则（第一版，待回测校准）**：

| 线 | 动作 | 条件（建议） | 风控 |
|---|---|---|---|
| **L** | 加 | `regime ∈ {CAPITULATION, GOLDILOCKS}` 且 `alpha_effective ≤ 0.35`，连续 2 日确认 | 单次按现有曲线；总 L ≤ 1X |
| **L** | 减 | `regime == EUPHORIA` 或 `alpha_effective ≥ 0.70`，连续 2 日确认 | 按 excess×reduce_pct |
| **H** | 加 | `regime == EUPHORIA` **且** `close < 200DMA`（或 200DMA 斜率向下）**且** `top_risk.active` | 单腿 ≤0.25X；硬止损 15%；L 未清空前不加 |
| **T** | 加 | 同 H，且 `alpha_effective ≥ 0.80` | 单腿 ≤0.25X；硬止损 15%；总空 ≤0.5X |
| **H/T** | 减/平 | `regime ∈ {CAPITULATION, GOLDILOCKS}` 或触发止损 | 优先平 T，再 H |

> 关键：**H/T 不再仅因 Alpha≥0.70 就加**；必须有趋势确认和上限。这是 2020 爆仓的直接修复。

**回测（先于任何 live）**：

- 数据：BTC 日线 2011–2026；实际链上指标；成本 0.1%/边 + 资金费 + 滑点；永续强平建模；
- 对照：B&H、仅 L、现行三线、v2-no-short、v2-full；
- 指标：最终 BTC、CAGR、maxDD、Calmar、动作数、换手、空头腿最大亏损、2020/2021 压力；
- 分年表 + 多起点 + block bootstrap + 参数 ±1 步；
- 预注册；≤3 个变体；PBO/DSR。

**Gate（全部满足才进入 shadow）**：

1. **无爆仓**：2020-03 / 2020-11 / 2021 牛市中权益 >0；
2. **全样本**：最终 BTC > 仅 L，且 > B&H；maxDD ≤ 35–40%；
3. **OOS（2024–2026）**：净 BTC 为正，maxDD ≤ 40%；
4. **空头腿**：单腿最大亏损 ≤ 账户 10%，2021/2025 顶部有正贡献；
5. **稳健性**：参数 ±1 步不翻转结论；多起点 ≥80% 为正；
6. **3-审核**通过（交易路径改动必须）。

**上线路径**：

- Shadow 4 周（只记录不下单）→ Paper 2–4 周 → **只启用 alpha_L 小仓**（H/T 继续 0）→ 观察 2–4 周 → 再评估 H/T 0.25X；
- 任何一步 gate 不过 → 回退 `enabled=0`，写负结果。

---

### P4 · 生产化与监控（可选，第 6–10 周，3–5 人日）

- 服务器每日数据任务（systemd timer/cron）：BGeometrics 增量 + CoinMetrics 校验；失败重试/告警；
- stale 监控：`onchain.as_of` >48h → 钉钉告警；Alpha 三线自动拒绝下单；
- Web `/skeleton` 与 AlphaEngine 面板：显示 `onchain_score/regime/goldilocks/alpha_effective`；
- 周报：链上状态 + 三线动作 + 与回测偏差；
- 季度复盘：只在有 OOS 证据时调权重/阈值，每次预注册；
- 数据源降级：BGeometrics → CoinMetrics → 本地缓存；断源演练。

---

## 5. 数据与指标清单（第一版）

| 指标 | 用途 | 来源 | 频率 | PIT |
|---|---|---|---|---|
| MVRV / MVRV Z | 周期估值/风险 | BGeometrics, CoinMetrics | 日 | D+1 |
| Realized Price | 全网成本线 | BGeometrics | 日 | D+1 |
| SOPR | 已实现盈亏/卖压 | BGeometrics | 日 | D+1 |
| STH-SOPR | 短期持有者行为 | BGeometrics | 日 | D+1 |
| LTH-SOPR | 长期持有者行为 | BGeometrics | 日 | D+1 |
| NUPL | 未实现盈亏/情绪 | BGeometrics | 日 | D+1 |
| % Supply in Profit | 盈利供应占比 | BGeometrics | 日 | D+1 |
| % UTXOs in Profit | 盈利 UTXO 占比 | BGeometrics | 日 | D+1 |
| Exchange Netflow | 交易所净流 | BGeometrics, CoinMetrics | 日 | D+1 |
| STH/LTH Cost Basis | 成本基础 | BGeometrics | 日 | D+1 |
| `profit_rsi30` | 盈利动量（Goldilocks I 代理） | 派生 | 日 | D+1 |
| `sth_sopr_z30` / `sth_sopr_vol30` | STH-SOPR 稳定度（Goldilocks III 代理） | 派生 | 日 | D+1 |
| `nupl_vol30` | NUPL 波动率（Alpha Lab 示例） | 派生 | 日 | D+1 |
| `mvrv_pct` / `nupl_pct` | 全历史百分位 | 派生 | 日 | 扩展窗口，因果 |

**PIT 约定**：

- 日频外部数据在 D 日收盘后形成，**D+1 才可用于交易决策**；回测统一 `lag=1D`；
- 供应商可能修订历史（CoinMetrics `flash`）→ 保存 `as_of/fetched_at` 快照，回测用当时快照；
- 所有滚动统计只用已实现数据，禁止全样本 min-max/z-score。

---

## 6. 验证与记录

**每个阶段必须附**：

- `py_compile`（改动文件）；
- 单测（AlphaEngine / AutoDCA / research）；
- 真实链路冒烟：用真实数据跑一次 `onchain_context` / `alpha_targets`，不 mock 被测核心；
- 回测报告：数据版本、prereg、参数、成本、OOS、压力；
- 3-审核（涉及交易路径时）；
- project-memory 四要素记录。

**建议的 Gate 数字（可讨论）**：

| 项 | 门槛 |
|---|---|
| 数据覆盖 | 2011→2026 ≥95% |
| 交叉源 MVRV 相关 | ≥0.99 |
| H-OC1 OOS | 净收益 > B&H 或 maxDD 降低 ≥10pp |
| H-OC2 OOS | 收益 ≥ B&H×0.9 且 maxDD 降低 ≥10pp |
| H-OC3 压力 | 2020 牛市不爆仓；maxDD <25% |
| Alpha 三线 v2 全样本 | 最终 BTC > 仅 L；maxDD ≤35–40% |
| Alpha 三线 v2 OOS | 净 BTC >0；maxDD ≤40% |

---

## 7. 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 样本只有 3–4 个周期 | 过拟合/伪显著 | 预注册、walk-forward、OOS、block bootstrap、PBO/DSR；只接受跨周期方向一致 |
| 供应商定义不同 | 复刻结果不可比 | 固定主源（BGeometrics），CoinMetrics 只做交叉校验；文档记录定义 |
| 数据修订/延迟 | 回测与实盘不一致 | 保存 `as_of/fetched_at` 快照；实盘用付费源去延迟；stale 拒绝下单 |
| 免费 API 限速 | 数据缺口 | 一次回填 + 增量；本地缓存；失败重试/告警；付费 $18/月备选 |
| 长仓 beta 伪装成 alpha | 只是少赚/多赚 beta | 必须对比 B&H、仅 L、风险调整后收益；报告 exposure |
| 空头尾部风险 | 2020 式爆仓 | 趋势过滤 + 单腿上限 0.25X + 硬止损 + 总空 ≤0.5X；压力测试 |
| AI 叙事与链上冲突 | 估值不稳定 | 分歧 >0.25 降置信；shadow 期只记录；不自动改单 |
| 知识产权 | 不能复制 Glassnode 专有模型 | 只用公开逻辑做假设；不复制 vendor 数据/参数；注明来源 |

---

## 8. 预算与排期

| 阶段 | 人日 | 产出 | 是否碰 live |
|---|---:|---|---|
| P0 数据底座 | 3–5 | 日频链上因子 + QC + 测试 | 否 |
| P1 规则复刻 | 5–8 | 3 条假设的 OOS/压力报告 | 否 |
| P2 AlphaEngine v2 | 4–6 | `onchain_context` + prompt + shadow | 否（只读） |
| P3 Alpha 三线 v2 | 8–12 | v2 回测 + shadow/paper 准备 | 否（默认 disabled） |
| P4 生产化 | 3–5 | 每日任务 + 监控 + Web | 是（需用户批准） |

**总工期**：约 4–6 周（按当前节奏，P0–P3 可并行部分）。
**数据成本**：P0–P1 免费；P3 实盘前若需去延迟，BGeometrics $18–25/月；**暂不买 Glassnode**。

---

## 9. 决策点（需要用户确认）

1. **是否批准 P0–P1（纯研究，零 live 风险）？**
2. **AlphaEngine 的定位**：保持“AI 估值为主、链上只做参考”，还是逐步转为“链上定量为主、AI 解释为辅”？（建议先影子 4–8 周再定）
3. **Alpha 三线范围**：是否接受“先只做 L，H/T 等 P3 空头验证通过后再开”？
4. **数据预算**：P3 实盘前是否接受 BGeometrics $18–25/月？
5. **谁负责每日数据任务/告警**（ops 定时任务 vs 服务器 systemd）？

---

## 10. 本周即可执行的动作（不碰 live）

1. **冻结现状**：`alpha_L/H/T` 维持 `enabled=0`；不重启、不部署、不改服务器。
2. 新建 `research/factors/onchain.py` + sources/catalog，回填 2011–2026 日频数据，出 QC 报告。
3. 写 3 份 prereg（H-OC1/H-OC2/H-OC3），固定数据版本、窗口、变体数、Gate。
4. 起草 `AlphaEngine/src/onchain_context.py` 的 state schema（先不接线）。
5. P1 报告出来后，再决定是否进入 P2；P2 shadow 通过后再谈 P3/实盘。

---

## 附录 A · 公开规则与来源

- Glassnode BSS 文档（输入/频率/>0.5/Goldilocks 阈值）：
  <https://docs.glassnode.com/basic-api/endpoints/signals#get-v1-metrics-signals-btc_sharpe_signal>
- BSS 方法文章：
  <https://research.glassnode.com/the-predictive-power-of-glassnode-data/>
- Alpha Lab 方法论：
  <https://research.glassnode.com/glassnode-alpha-lab>
- Alpha Lab 产品页：
  <https://glassnode.com/products/studio/alpha-lab>
- BGeometrics API 指标/定价：
  <https://api.bgeometrics.com/scalar.html> · <https://portal.bgeometrics.com/pricing>
- CoinMetrics Community API：
  <https://community-api.coinmetrics.io/v4/catalog>

## 附录 B · 与本仓现有文档的关系

- `AutoDCA/ALPHA-THREE-LINE.md`：三线引擎现状；本计划 P3 是其 v2。
- `AutoDCA/ALPHA-CURVE-BACKTEST.md`：6 年代理回测；本计划 P1/P3 用真实链上数据替代月度代理 Alpha。
- `research/FACTOR_RESEARCH_PLAN.md`：因子研究的总原则（慢变量/只改仓位/预注册）；本计划沿用。
- `research/factors/README.md`：数据层约定；P0 按同一 PIT/目录规范落地。
- `AlphaEngine/README.md`：估值/状态机/推送；P2 在其上增量，不推翻现有 v2 schema。

---

> **结论**：Glassnode 的可借鉴之处不是某个“神奇指标”，而是“链上成本/盈利 → 日频可解释规则 → 严格 OOS → 保守执行”的工程流程。我们先做 P0/P1，把“是否有边际”用数据回答；在答案出来之前，Alpha 三线保持关闭，不用叙事替代验证。
