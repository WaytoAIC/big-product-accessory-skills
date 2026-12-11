# 输出契约

本文件定义 agent、模板和监控之间的稳定输出接口。模板占位符的唯一机器真相源是 `../contracts/placeholder-registry.json`；本文列出的输出字段不自动成为模板占位符。

## 1. 决策枚举

| `decision` | `decision_zh` | 可用于 |
| --- | --- | --- |
| `ADVANCE` | 推进下一闸门 | 研究、原型或补齐下一阶段输入，不代表市场试销 |
| `PILOT` | 小批量试销 | 已达到评分合同 E4 执行要求并通过真实设备原型、兼容、单位经济和风险复核 |
| `HOLD` | 暂缓补证 | 缺失、冲突、过期、覆盖不足或条件风险未关闭 |
| `NO_GO` | 终止 | 证据充分的失败或硬否决 |
| `SCALE` | 放量 | 真实 pilot 结果支持扩大投入；永不自动生成 |

禁止输出 `做`、`测试`、`观察`、`黄灯` 等作为 decision。它们只能出现在解释字段，并映射到上述枚举。

## 2. ID 与时间

| ID | 生成时点 | 稳定性 |
| --- | --- | --- |
| `task_id` | 创建下游任务时 | 小写短横线 slug，必须满足机器注册表 |
| `run_id` | Stage 0 | 一次执行唯一；关键市场/范围变化时新建 |
| `opportunity_id` | 首次形成机会 | 跨 run 稳定，便于监控 |
| `hypothesis_id` | Stage 4 | 产品方案或兼容簇实质变化时新建 |
| `sku_id` | SKU 规格明确 | 最终规格/兼容簇变化时新建或升版 |
| `evidence_id` | 采集证据 | 不复用、不覆盖 |
| `claim_id` | 形成原子 claim | claim 含义变化时新建 |

`task_id` 与 `opportunity_id` 必须使用小写短横线 slug，例如 `stanley-boot-us`；它们不能使用 `OPP-XXXX` 大写格式。`run_id / hypothesis_id / sku_id / evidence_id / claim_id` 可使用 `RUN- / HYP- / SKU- / EV- / CLM-` 前缀。所有时间使用带时区的 ISO 8601；日期型 `as_of` 使用 `YYYY-MM-DD`。

## 3. 顶层 run record

每份报告顶部必须有：

```text
contract_version
run_id
opportunity_id
hypothesis_id          # 不适用为 null
sku_id                 # 不适用为 null
mode                   # DISCOVER / VALIDATE_ANCHOR / VALIDATE_SKU / PILOT_HANDOFF / MONITOR
decision_scope         # anchor / ecosystem / sku；调用评分器时必须显式填写
hero_product
generated_at
as_of
marketplace
currency               # ISO 4217；作为本 run 的决策币种
timezone
language
owner
review_date
operator
scoring_contract_version
external_action_status
data_boundary
```

评分脚本输入必须严格投影到 `../schemas/opportunity-input.schema.json`，因为该 schema 禁止额外字段。完整 evidence ledger、run metadata、经济模型和监控字段保存在报告/配套 artifact。投影时：

- run record 原样保留 schema 要求的顶层键；用 Stage 1 身份结果组装 `hero_product` 对象，将名称写入 `hero_product.name`，并填入 `brand / model / series / market_type / compatibility_scope`。
- evidence 按 `evidence_id -> id`、`evidence_level -> level`、`source_name -> source`、`statement -> claim` 映射；`claim_type`、`evidence_type`、`claim_id`、`source_family`、`independence_key`、`origin_system`、`provider_adapter`、`observation_id`、`stage_allocation`、`market_evidence_eligible`、`marketplace`、`entity_or_query`、`verified_at`、`conflict_group_id` 与 `conflict_status` 原样保留。证据 marketplace 只能是 run marketplace 或 `GLOBAL`；`reconciliation` 保留在完整 evidence ledger，不进入当前评分输入。
- 维度记录按对应 card 分组，`dimension_id` 作为 `cards.<card>.dimensions` 的键，`rating -> value`、`evidence_ids -> evidence_refs`；权重由评分合同读取，不复制进输入。
- 风险闸门按 `gate_class` 分别进入 `hard_vetoes` 或 `conditional_holds`，`gate_id -> code`、`evidence_ids -> evidence_refs`、`status -> status`；执行闸门按合同键名进入 `gates.execution`。

投影结果只保留 schema 允许的键，不能用来源族代替证据类型。无法无损投影的详细字段必须留在完整报告或配套 artifact，不得塞入额外 JSON 键。

`external_action_status` 只能是：

- `NOT_AUTHORIZED`（默认）
- `AUTHORIZED_NOT_EXECUTED`
- `EXECUTED`
- `NOT_APPLICABLE`

## 4. 决策摘要

每个被决策对象必须输出：

```text
object_type            # anchor / ecosystem / hypothesis / sku / pilot
object_id
decision
decision_zh
decision_rationale
score                   # 不适用或不可评分为 null
coverage                # 百分比 0..100
confidence              # LOW / MEDIUM / HIGH
evidence_level_floor    # E0..E4
hard_gate_status        # PASS / FAIL / UNKNOWN / NOT_APPLICABLE
top_evidence_ids
top_risks
next_validation
owner
due_at
review_at
```

空值必须写 `UNKNOWN: <原因>` 或 JSON `null` 并附 `missing_reason`，不得留空单元格。

## 5. 标准表结构

### 5.1 候选表

```text
opportunity_id | anchor_product | normalized_identity | compatibility_scope |
marketplace | evidence_ids | initial_risks | decision | next_validation
```

### 5.2 评分维度表

三张卡均用同一结构，维度和权重运行时从评分合同注入：

```text
card_id | dimension_id | rating | weight | evidence_level | evidence_ids |
rationale | limitations
```

卡级摘要：

```text
card_id | score | coverage | confidence | market_gate_result |
scoring_contract_version | as_of
```

### 5.3 风险闸门表

```text
gate_id | gate_class | status | evidence_ids | rationale |
required_mitigation | owner | due_at
```

### 5.3a Stage 2 QualifiedAnchor

`qualified-anchor.json` 遵循 `../schemas/qualified-anchor.schema.json`，只能由 `../scripts/build_qualified_anchor.py` 从本地 artifact 构建。输入必须包括机器评审批次、独立的 `human-anchor-selection.json`（确认 1–3 个候选）、独立的 `anchor-identity-resolution.json`、独立的 `human-anchor-evidence-review.json`、已接受 ABA 快照、anchor 评分输入和评分结果。身份解析必须绑定候选批次路径与 SHA，覆盖全部 `missing_fields`，并把解析后型号树的每个节点/属性绑定到评分实际采用的 E2+ 官方规格/兼容证据。`PROPOSED` 候选可以携带空型号树；若正式解析改正 heuristic 的身份字段，`proposal_corrections[]` 必须精确覆盖所有变化并为每项绑定原值、新值、原因和解析证据。证据复核必须精确覆盖评分和闸门实际采用的全部 E2+ 证据，并绑定评分输入 SHA。构建器会重放评分、校验 SHA、型号树、观察引用、人工状态以及原始 ABA 归档的实际字节内容；解析结果必须为 `RESOLVED`。未在人闸中、解析未闭合、未复核证据、非 `ADVANCE` 或伪造结果都会被拒绝。

输出必须包含：

```text
qualified_anchor_id | selection_provenance | identity_resolution_provenance |
evidence_review_provenance |
snapshot_provenance | scoring_provenance |
anchor.identity | anchor.model_tree | anchor.selected_model_node_ids |
qualification.dimensions | qualified_decision
```

artifact 内相对路径以 `qualified-anchor.json` 所在目录为基准。相同内容可幂等重跑；已有不同内容不得被覆盖。

### 5.4 SKU 假设表

```text
hypothesis_id | opportunity_id | target_user | usage_scenario | pain_statement |
proposed_solution | compatibility_scope | target_price | differentiation |
required_claims | known_risks | evidence_ids | decision | next_validation
```

### 5.4a Stage 3 结构化机会批次

`opportunity-candidates.json` 遵循 `../schemas/opportunity-candidates.schema.json`。顶层 `route` 必须由单一 QualifiedAnchor 的品牌＋系列确定（例如 `Stanley Quencher 配件`；无系列时用规范名称），`source` 固定为 `Amazon ABA`，不能把方法 Skill 名、producer 或领星适配器冒充市场来源。每条记录必须是一个具体配件 Listing 假设，至少包含：

```text
opportunity_id | decision_scope | qualified_anchor_ref | model_node_ids |
scoring_provenance | anchor_product | accessory_keyword | niche |
problem_and_scenario | compatibility_scope | value_mechanism |
anchor_lifecycle_profile | official_accessory_gap | integration_surface |
ecosystem_growth_signal | signal_evidence_ids |
competitor_url | competitor_role | competitor_role_evidence_ids | research_decision |
human_confirmation | next_validation
```

顶层必须包含 `batch_scope=ONE_QUALIFIED_ANCHOR` 以及绑定该 QualifiedAnchor 的 `snapshot_path/snapshot_sha256`。锚点候选不能写入该批次。相同锚点下按 `opportunity_id` 保留不同配件机会，即使关键词和 niche 相同也不得互相去重。配件竞品 URL 不能使用锚点本体 ASIN，锚点 ASIN 状态未知时不得投影竞品 URL；URL 非空时必须提供实际参与 ecosystem 评分的 E2+ 配件角色证据；`monthly_sales` 在专门的三个月实测销量证据契约建立前必须为 `null`。

### 5.5 单位经济表

遵循 `economics.md`，至少包含：

```text
scenario | decision_currency | selling_price | realized_revenue_per_unit |
landed_cost_per_unit | variable_sales_cost_per_unit | expected_ad_spend_per_unit |
expected_return_and_service_reserve | contribution_profit_per_unit | contribution_margin |
operating_profit_per_unit | operating_margin | first_batch_cash_commitment |
cash_at_risk | break_even_units | evidence_ids | unknown_costs
```

### 5.6 证据台账

使用 `evidence-contract.md` 全字段，必须包含 `opportunity_id / hypothesis_id / sku_id` 关联。

### 5.7 动作表

```text
action_id | object_id | action_type | description | required_evidence_level |
owner | due_at | success_criterion | stop_criterion | external_side_effect |
authorization_status | output_artifact
```

## 6. 按运行模式的最低交付

| mode | 最低交付 |
| --- | --- |
| `DISCOVER` | run record、候选表、候选数据边界、进入 Stage 2 的对象和补证动作 |
| `VALIDATE_ANCHOR` | anchor + ecosystem 评分明细、证据台账、闸门和决策摘要 |
| `VALIDATE_SKU` | 反向锚点/生态验证、SKU 假设、完整经济性、sku 评分、闸门与决策 |
| `PILOT_HANDOFF` | E4 执行证据、pilot 边界、Listing/供应/监控输入包、授权状态 |
| `MONITOR` | seed 或 delta、证据变化、分数 delta、决策变更/保持原因 |

下游选品系统 opportunity-only handoff 是 `DISCOVER/VALIDATE_ANCHOR` 的可选本地交付：

```text
opportunity-candidates.json
handoff/candidates.json
handoff/handoff-manifest.json
```

只有 `QualifiedAnchor` artifact 可读且 SHA/ID/run/站点/日期一致、anchor 与 ecosystem score 可重放、`ecosystem + ADVANCE + 人工确认` 的机会可投影。manifest 必须固定为 `consumer_registration_status=NOT_REGISTERED / NOT_AUTHORIZED / DRY_RUN_ONLY / external_write_performed=false`；它不包含产品主表 ID 或状态字段。

## 7. 模板占位符

模板占位符只允许使用 `../contracts/placeholder-registry.json` 当前注册的 12 项，并须满足其中的类型、格式和正则要求。`../contracts/template-contracts.json` 约束结构化 JSON 与 JSON-compatible YAML 模板允许及必需哪些占位符；Markdown/CSV 模板由 validator 的链接、表头与占位符扫描共同约束。

- 不在机器注册表中的名称一律报错，不能因为本文存在同名输出字段就使用。
- 不允许自造“块占位符”或近义字段。
- 新增占位符必须先修改机器注册表与模板合同，再修改模板；本文不维护第二份清单。
- 输出字段如 `run_id`、`decision`、`score` 可由 agent 直接渲染或写入结构化记录，但除非机器注册表收录，否则不能写成模板变量。

## 8. 渲染和验证

交付前必须检查：

1. 所有模板变量都在机器注册表中，且不存在未解析变量。
2. decision 和 mode 属于固定枚举。
3. 分数、权重、维度和阈值与评分合同版本一致。
4. `PILOT` 具备 E4 执行证据；`SCALE` 有真实经营证据和人工确认。
5. 每个关键判断至少引用一个 evidence ID。
6. `HOLD` 给出最小补证动作；`NO_GO` 给出充分反证或硬否决。
7. 任何外部动作都显示授权状态。
8. 币种、单位、marketplace 和 `as_of` 不缺失。

## 9. 推荐文件名

```text
YYYY-MM-DD__marketplace__opportunity-id__mode__run-id.md
YYYY-MM-DD__marketplace__sku-id__monitor-delta.json
```

文件名用于定位，文件内部 ID 才是权威关联键。
