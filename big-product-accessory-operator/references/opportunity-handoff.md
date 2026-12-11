# 下游选品系统机会形成路由

本路由只把“人工确认后的具体配件 Listing 机会”投影为本地下游选品系统候选草稿。它不写机会池，不创建产品主表，也不批准采购、询盘、打样、上架、投放或放量。

## 1. 路由边界

```text
QualifiedAnchor
→ 配件生态研究
→ AccessoryOpportunity
→ 人工确认
→ 本地 candidates.json + handoff-manifest.json
→ 外部消费者自行 dry-run 校验
```

允许投影的必要条件：

```text
decision_scope = ecosystem
research_decision = ADVANCE
human_confirmation.status = CONFIRMED
qualified_anchor_ref 可读且 SHA 匹配
qualified_anchor_ref.qualified_decision = ADVANCE
锚点 ID、run、marketplace、as_of 与机会批次一致
anchor 与 ecosystem 的评分输入/结果均可按当前 scoring.json 重放
```

`HOLD`、`NO_GO`、未确认机会和锚点候选都留在本次 run，不进入消费者 payload。

## 2. 内部机会批次

内部唯一结构化输入为 `../schemas/opportunity-candidates.schema.json`。每条候选必须是一个可描述的配件 Listing 假设，并包含：

- 明确锚点与 `market_type`
- `qualified_anchor_ref`、`model_node_ids` 与 ecosystem `scoring_provenance`
- 配件英文关键词与细分需求
- 问题、场景和 `value_mechanism[]`
- 明确 `compatibility_scope`
- `anchor_lifecycle_profile`、`official_accessory_gap`、`integration_surface` 与仅作诊断的 `ecosystem_growth_signal`
- 可核查的信号摘要和 evidence IDs
- 配件竞品 URL（如有）及 `competitor_role_evidence_ids`
- 研究结论、分数、覆盖率、风险和下一步
- 人工确认人和时间

一个机会批次固定 `batch_scope=ONE_QUALIFIED_ANCHOR`。完整型号树、锚点本体 ASIN和兼容矩阵不塞进消费者的 `signal`，通过顶层 `snapshot_path/snapshot_sha256` 关联；顶层引用和每条 `qualified_anchor_ref` 必须指向同一个 `QualifiedAnchor`。人工选择 1–3 个锚点时，为每个锚点生成独立机会批次。

所有 artifact 内的相对路径都以“保存该路径字段的 JSON 文件所在目录”为基准。handoff manifest 会把路径重新表达为相对 manifest 输出目录，不能直接复制旧相对路径。

## 3. 竞品与去重

- `competitor_url` 必须是 Amazon US 的具体 `/dp/{ASIN}` 或 `/gp/product/{ASIN}` 配件竞品详情页，不能是搜索页、站外 URL 或锚点本体。只要 URL 非空，`competitor_role_evidence_ids` 就必须引用该机会评分中实际采用的 E2+、`FACT`、`ECOSYSTEM_ONLY` 且市场有效的配件/兼容证据，而且每条证据的 `entity_or_query` 必须精确等于 URL 中的 ASIN；不能只写 `competitor_role=ACCESSORY` 自证。URL 为空时该数组必须为空。
- 锚点本体 ASIN以 `QualifiedAnchor.anchor.identity.identifiers[type=ASIN]` 为权威，并必须与 `anchor_product.anchor_asins[]` 完全一致。状态为 `KNOWN` 时生成器拒绝相同 ASIN；状态为 `UNKNOWN` 时禁止投影任何竞品 URL；站外锚点可明确写 `NOT_APPLICABLE`。
- 去重身份是 `anchor_id + opportunity_id`。同一锚点下不同 `opportunity_id` 必须保留，即使 `accessory_keyword + niche` 完全相同；同一 `opportunity_id` 仍不得重复。
- `monthly_sales` 必须为 `null`，消费者 payload 会省略该字段；只有未来建立独立的三个月实测销量证据契约后才能开放。
- 机会 `model_node_ids` 必须是 QualifiedAnchor 已选且 `IN_SCOPE` 节点的非空子集；兼容范围只能收窄，不能超出锚点范围。
- ecosystem 评分输入必须与机会批次同 `marketplace/as_of`，US 币种固定为 USD；`hero_product` 必须精确等于机会锚点与兼容范围，`context_binding` 必须绑定 QualifiedAnchor 型号树 SHA 及该机会的 `model_node_ids`。仅重算结果和替换文件 SHA 不能把其他市场或无关商品的评分移植进来。

## 4. 双 artifact

生成器输出：

```text
handoff/
├── candidates.json
└── handoff-manifest.json
```

`candidates.json` 只含消费者当前允许的字段：

```text
route
source
candidates[].keyword
candidates[].niche
candidates[].signal
candidates[].competitorUrl   # 可选
candidates[].monthlySales    # 可选
```

`handoff-manifest.json` 保存来源 artifact 的 SHA-256、完整兼容范围、evidence IDs、人工确认和安全边界。固定值：

```text
handoff_type = OPPORTUNITY_ONLY
consumer_registration_status = NOT_REGISTERED
external_action_status = NOT_AUTHORIZED
submission_mode = DRY_RUN_ONLY
external_write_performed = false
```

消费者合同归 `downstream-consumer` 所有。`consumer_registration_status=NOT_REGISTERED` 明确表示当前产物尚未注册到其产品主表合同；本仓只生成本地投影，不复制其状态机，也不调用任何 `--write`。

生成前会重新执行两次评分：QualifiedAnchor 的 anchor score 输入，以及每个机会的 ecosystem score 输入。两者的 `run_id` 必须与各自对象和机会批次一致；保存的 score result 必须与当前 `score_opportunity.py + contracts/scoring.json` 重算结果逐字段一致。仅手填 `score/coverage` 或复用另一 run 的评分无法通过。

QualifiedAnchor 还必须绑定 `anchor-identity-resolution.json` 和 `human-anchor-evidence-review.json`。前者绑定机器候选批次并保存经确认的完整型号树、兼容边界和实际采用的官方证据；后者对评分和闸门实际采用的每条 E2+ 证据逐一确认来源、原始定位、对象、站点和时间窗，并绑定 anchor score 输入 SHA。handoff 会再次校验两者的 SHA、run/站点/日期、身份和型号树一致性。标准化 ABA 快照与 `raw_file.retained_path` 的实际字节内容也会再次复核。

## 5. CLI

先把人工选中的候选和真实 anchor 评分物化为 `QualifiedAnchor`：

```bash
python3 scripts/build_qualified_anchor.py \
  --anchor-candidates runs/<run-id>/anchor-candidates.json \
  --candidate-id <selected-candidate-id> \
  --aba-snapshot runs/<run-id>/aba-snapshot.json \
  --human-selection runs/<run-id>/human-anchor-selection.json \
  --identity-resolution runs/<run-id>/anchor-identity-resolution.json \
  --evidence-review runs/<run-id>/human-anchor-evidence-review.json \
  --anchor-score-input runs/<run-id>/anchor-score-input.json \
  --anchor-score-result runs/<run-id>/anchor-score-result.json \
  --output runs/<run-id>/qualified-anchor.json
```

再对绑定该锚点的具体配件机会生成本地消费者投影：

```bash
python3 scripts/build_opportunity_handoff.py \
  runs/<run-id>/opportunity-candidates.json \
  --output-dir runs/<run-id>/handoff \
  --artifact evidence_ledger=runs/<run-id>/evidence-ledger.csv \
  --artifact score_result=runs/<run-id>/score-result.json
```

机会批次还必须显式携带具体 `route` 和 `source`。`route` 必须等于锚点品牌＋系列后加“配件”（无系列时用规范名称），`source` 固定为 `Amazon ABA`；`lingxing_erp_openapi` 只记录为取数适配器，不能冒充市场来源。消费者 payload 原样使用这两个受约束的值。两个命令都无网络能力、无凭证参数、无外部写入开关。handoff 的两个文件以不可变目录 bundle 一次发布，失败不会遗留可消费的孤立 `candidates.json`。成功只表示本地 artifact 完成，不表示下游选品系统已接纳或创建 `Idea`。

## 6. 人工与下游责任

人工确认只授权“形成待交接机会”，不授权任何后续执行。若未来要写下游选品系统机会池，必须在 `downstream-consumer` 当前合同下重新 dry-run、由人明确授权写入，并由该系统生成 `Idea`；本 Skill 仍不得写产品状态、`product_id`、`sku_system_id` 或外部记录 ID。
