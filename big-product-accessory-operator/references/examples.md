# Illustrative 执行示例

> **全部示例均为 illustrative。所有公司、产品、数值、证据和结果都是虚构的流程演示，不代表现实市场事实，也不能复用为当前决策证据。实际分数、权重、阈值和维度必须在运行时读取 `../contracts/scoring.json`。**

示例不硬编码评分数值，只展示如何把 evidence、coverage、闸门和固定决策枚举连接起来。

## 示例 1：模糊目标进入 `DISCOVER`

```yaml
illustrative: true
fictional_entities: true
mode: DISCOVER
user_input: "找一个适合开发收纳配件的设备方向"
defaults:
  marketplace: US
  decision_currency: USD
  external_action_status: NOT_AUTHORIZED
```

Stage 1 不是直接列配件，而是先规范化锚点身份和可能的兼容簇：

| opportunity_id | anchor_product | identity/compatibility 解析 | 初始证据 | 决策 |
| --- | --- | --- | --- | --- |
| `brewstation-x2-us` | `ExampleCo BrewStation X2` | 虚构台式设备；必须区分 X2 与 X2 Mini 的外形和接口 | `EV-DEMO-001` | `ADVANCE` 到 Stage 2 |
| `toolpack-p4-us` | `SampleBrand ToolPack P4` | 虚构平台；电池代际与地区版未知 | `EV-DEMO-002` | `HOLD`，先解析兼容边界 |
| `kitchen-storage-generic` | “厨房收纳” | 泛类目，无法形成锚点身份 | `EV-DEMO-003` | `NO_GO` 作为候选对象，可重新收窄 |

正确做法：

- `brewstation-x2-us` 只是进入锚点验证，不是批准 SKU。
- `toolpack-p4-us` 的未知边界写 `null`，不打 0 分。
- 排除泛类目时保留原因，避免后续重复研究。

## 示例 2：两个工具不是两个独立来源

```yaml
illustrative: true
mode: VALIDATE_ANCHOR
opportunity_id: brewstation-x2-us
anchor_product: ExampleCo BrewStation X2
```

证据台账：

| evidence_id | claim_id | claim_type | evidence_type | marketplace | entity_or_query | source_name | independence_key | claim | conflict_status | level |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `EV-DEMO-010` | `CLM-DEMO-DEMAND` | `FACT` | `amazon_demand` | `US` | `ASIN-DEMO-1` | `Tool-A Amazon product snapshot` | `AMZ-US-ASIN-DEMO-1-2026M01` | Amazon 商品快照存在 | `NONE` | E2 |
| `EV-DEMO-011` | `CLM-DEMO-DEMAND` | `FACT` | `amazon_demand` | `US` | `ASIN-DEMO-1` | `Tool-B Amazon product snapshot` | `AMZ-US-ASIN-DEMO-1-2026M01` | Amazon 商品快照存在 | `NONE` | E2 |
| `EV-DEMO-012` | `CLM-DEMO-IDENTITY` | `FACT` | `official_spec` | `GLOBAL` | `ExampleCo BrewStation X2 fictional spec` | `ExampleCo fictional spec page` | `OFFICIAL-SPEC-X2-V1` | X2 的型号和尺寸边界 | `NONE` | E2 |

处理：

1. `EV-DEMO-010` 与 `EV-DEMO-011` 的底层数据相同，只算一个独立来源，不能升级到 E3。
2. 按 `cards.anchor` 的实际维度评分；证据不足的维度为 `null`。
3. 若 score 看似较高，但 coverage 低于合同的 `min_coverage`，决策仍为 `HOLD`。

```yaml
decision: HOLD
decision_zh: 暂缓补证
reason: "独立需求证据不足；anchor coverage 未达评分合同门槛"
next_validation: "补一个与 Amazon 快照独立的当前需求或用户基础来源"
```

## 示例 3：Stage 4 的原型准备仍是 `ADVANCE`

```yaml
illustrative: true
mode: VALIDATE_SKU
opportunity_id: brewstation-x2-us
hypothesis_id: HYP-DEMO-TRAY
sku_direction: "适配虚构 BrewStation X2 的防滑接水托盘"
```

已知：锚点与生态评分通过，VOC 和 Amazon 需求达到 Stage 4 所需等级；早期样件、初步经济模型和风险筛查已有可定位 E2 证据，适用的硬否决/条件闸门也已用 E2 证据关闭，但尚无当前最终规格的 E4 原型、真实设备兼容实测、完整成本和风险复核。

| 项目 | 状态 | 处理 |
| --- | --- | --- |
| 痛点假设 | 有可追溯证据 | 可进入产品定义 |
| 兼容簇 | 已定义，只有初步规格/早期样件 E2 | 生成最终规格真实设备测试计划 |
| 原型体验 | 早期样件 E2，可计入市场推进评分 | 当前规格真实设备 E4 execution gate 仍为 `UNKNOWN` |
| 单位经济 | 初步完整场景模型 E2 | 用最终规格报价、费用和 FX 形成 E4 |
| 风险准备度 | 初步筛查 E2，未发现阻断项 | 完成当前规格材料、漏液、清洁和责任 E4 复核 |

```yaml
decision: ADVANCE
decision_zh: 推进下一闸门
meaning: "进入原型与实测准备，不是 PILOT，不授权采购或市场试销"
external_action_status: NOT_AUTHORIZED
```

若用户未授权采购样品，只生成测试规格和询价草案。

## 示例 4：工具降级与证据冲突导致 `HOLD`

```yaml
illustrative: true
mode: VALIDATE_SKU
opportunity_id: sample-mount-us
hypothesis_id: HYP-DEMO-MOUNT
capability_event:
  tool: Sorftime-demo
  status: AUTH_FAILED
```

降级结果：

- 改用另一可用 Amazon 数据能力完成商品池初查。
- Sorftime 未参与本轮证据链，明确写入 data boundary。
- 两个销量估算的窗口和变体范围不同，建立 `conflict_group_id=CG-DEMO-01`，不做平均。
- 最终规格报价与兼容实测仍缺失。

```yaml
decision: HOLD
decision_zh: 暂缓补证
reason:
  - "销量口径冲突会改变需求判断"
  - "SKU 执行维度未达到评分合同的 E4 要求"
not_reason: "Sorftime 不可用，所以市场不成立"
```

## 示例 5：高研究分也不能绕过硬否决

```yaml
illustrative: true
fictional_entities: true
mode: VALIDATE_SKU
opportunity_id: fictional-art-shell-us
hypothesis_id: HYP-DEMO-ART-SHELL
product: "复制虚构角色图案的设备装饰壳"
```

假设 anchor、ecosystem 和非风险维度均表现很好，但当前方案需要复制权利人图案，执行者没有授权；权利与设计事实已由可复核的虚构权威记录确认。

| gate_id | class | status | evidence | 结果 |
| --- | --- | --- | --- | --- |
| `IP_AUTHORIZATION_BLOCK` | `HARD_VETO` | `FAIL` | `EV-DEMO-IP-01` | 覆盖评分，`NO_GO` |

```yaml
decision: NO_GO
decision_zh: 终止
score_effect: "不需要扣分；硬否决直接覆盖"
possible_new_run: "若改为独立原创且不依赖角色表达的方案，创建新 hypothesis"
```

## 示例 6：只有 E4 执行证据才能进入 `PILOT`

```yaml
illustrative: true
fictional_entities: true
mode: PILOT_HANDOFF
opportunity_id: brewstation-x2-us
hypothesis_id: HYP-DEMO-TRAY-V2
sku_id: SKU-DEMO-TRAY-V2
```

本虚构示例已经完成：

- 当前最终规格原型在代表性真实设备上完成兼容和体验测试
- 最终规格的两家独立报价与完整单位经济模型
- 材料、责任、清洁和兼容声明风险复核
- `prototype_ux`、`compatibility_control`、`unit_economics`、`risk_readiness` 达到合同要求的 E4
- score 达到 `pilot_at` 且 coverage 达到 `pilot_min_coverage`
- 小批量市场试销预算、数量、周期、成功/停止标准明确

```yaml
decision: PILOT
decision_zh: 小批量试销
external_action_status: NOT_AUTHORIZED
next_step: "生成 pilot handoff；待用户明确批准采购、发布或投放"
```

`PILOT` 不是“做一个样品”。样品和原型验证已经在此之前完成。

## 示例 7：月度人工决策从 `PILOT` 到 `SCALE`

```yaml
illustrative: true
mode: MONITOR
opportunity_id: brewstation-x2-us
current_decision: PILOT
monitoring_period: fictional-month-01
```

Monthly Decision 发现本虚构 pilot：

- 真实成交、广告、退货、不良、兼容、售后和现金周转数据齐全且当前
- 单位经济按实绩重算，成功标准达成
- 风险闸门仍为 PASS
- 没有未解数据冲突或 capability gap
- 授权责任人明确确认扩大投入

```yaml
decision: SCALE
decision_zh: 放量
decision_source: "monthly human decision"
never_auto: true
```

若只有研究 score 上升、没有真实 pilot 实绩，正确决策仍是 `PILOT` 或 `HOLD`，不能 `SCALE`。

## 示例 8：ABA 正向/反向观察不能重复计分

```yaml
illustrative: true
observation_id: amazon_aba:US:2026-01-03:example model case
keyword: example model case
top3_role: ACCESSORY
discovery_channel: REVERSE_COMPATIBILITY
stage_allocation: ECOSYSTEM_ONLY
```

这条观察可以形成锚点反向发现线索并覆盖配件生态 claim，但不能同时覆盖 anchor demand。若同一 `observation_id` 再被标成 `ANCHOR_ONLY`，评分器必须报错。历史 HTML 的同名 Seed 即使被命中，也不增加分数或排名。

## 示例 9：人工确认后的下游选品系统本地交接

```yaml
illustrative: true
decision_scope: ecosystem
research_decision: ADVANCE
qualified_anchor_ref:
  qualified_anchor_id: example-anchor
  qualified_decision: ADVANCE
  artifact_path: qualified-anchor.json
  sha256: "<64-char sha256>"
model_node_ids:
  - example-model-generation-us
scoring_provenance:
  decision_scope: ecosystem
  decision: ADVANCE
human_confirmation:
  status: CONFIRMED
competitor_role: ACCESSORY
external_action_status: NOT_AUTHORIZED
```

生成器先校验 QualifiedAnchor 的 SHA、ID、run、站点、日期、型号节点、人工证据复核、原始 ABA 文件和 anchor score，再重放 ecosystem score。`monthly_sales` 必须为 `null` 并在 payload 中省略；若锚点 ASIN未知，禁止投影竞品 URL；若已知而竞品 URL 指向锚点本体 ASIN，同样拒绝。成功生成不等于创建 `Idea`，更不授权采购、打样、Listing 或放量。

## 示例检查清单

- [ ] 仅复用流程和字段，不复用虚构事实或结论
- [ ] 从当前评分合同读取三卡维度、权重和分层 gate
- [ ] 现实数据均有 evidence ID、marketplace、窗口和 `as_of`
- [ ] 同底层数据已去重
- [ ] 缺失为 `null`，工具失败未写成 0 或 `NO_GO`
- [ ] `PILOT` 已达到 E4 执行门槛，`SCALE` 有真实实绩与人工确认
- [ ] 外部副作用默认未执行
