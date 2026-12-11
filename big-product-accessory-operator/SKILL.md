---
name: big-product-accessory-operator
version: 3.1.0
description: Run the ABA-first 大单品配件 opportunity workflow. Use when the user says 大单品配件, 围着爆品找配件, or 跑 ABA 周报找配件. Pull an Amazon US official weekly Search Terms report through the configured LingXing ERP adapter or ingest a manual official-export fallback, discover direct and reverse anchor candidates, resolve model and compatibility boundaries, accumulate recurrence history, form evidence-backed accessory Listing opportunities, and build a local downstream dry-run handoff. The route forms opportunities only; it never approves or triggers purchasing, sampling, listing, ads, launch, or scale.
---

# 大单品配件选品主控

这是“大单品配件”从候选发现到试销复盘的控制面。它负责定义研究顺序、证据门槛、状态迁移和下游交接；数据采集、合规复核、Listing、供应链询价和监控由当前可用的专业工具或 skill 执行。

## 不可违反的规则

1. **先锁定大单品，再研究配件。** 研究对象必须落到可验证的型号、系列、平台、尺寸、代际、年款或区域版本；品牌或泛类目不能直接立项。
2. **先建证据台账，再评分。** 每个分数和结论都必须引用 `evidence_id`。缺失证据填 `null` 并降低覆盖率，不能用主观中间分补齐。
3. **硬闸门优先于分数。** 顺序固定为：`HARD_VETO -> CONDITIONAL_HOLD -> evidence coverage -> score -> decision`。高分不能覆盖 IP、兼容、合规、安全或责任红灯。
4. **痛点存在不等于商业成立。** 单条评论、单个 Reddit 帖子、趋势灵感或个人体验只能形成假设；至少要与独立的市场和执行证据交叉验证。
5. **同源数据不重复计数。** SellerSprite、Sorftime、ABA、XYDC 若复述同一 Amazon 底层记录，只算一个独立来源，并使用相同 `independence_key`；工具名称不同不能伪装成多源共识。
6. **不生成伪精确数字。** 没有证据时不得制造占比、潜力指数、预测曲线、销量、利润、搜索量或“增长百分比”。
7. **所有结论带边界。** 必须写明 `marketplace`、`as_of/retrieved_at`、数据窗口、样本量、事实/推断属性、局限和置信度。
8. **外部副作用默认关闭。** 默认只生成报告、配置草案和 handoff；不得自动创建监控、联系供应商、发布 Listing、发消息或改外部系统，除非用户明确授权该动作。
9. **四层对象不得混用。** `SeedReference` 只用于回归测试；`AnchorCandidate` 来自本周 ABA；`QualifiedAnchor` 通过身份、需求、生命周期和配件倾向；`AccessoryOpportunity` 必须具体到一个配件 Listing 假设。
10. **ABA 观察只能进入一个阶段。** 主商品词为 `ANCHOR_ONLY`，兼容/配件/替换词为 `ECOSYSTEM_ONLY`，泛词或歧义词为 `DISCOVERY_ONLY`；同一观察不得跨阶段重复计分。
11. **下游选品系统只接机会，不接锚点。** 人工确认前，候选只留在 run artifact；确认后的具体配件机会才可生成本地 `Idea` 候选草稿，且本 Skill 永不执行机会池写入。

## 五种运行模式

| 模式 | 典型输入 | 必跑阶段 | 默认交付 |
| --- | --- | --- | --- |
| `DISCOVER` | 领星自动拉取或人工 fallback 的 Amazon US 官方 ABA 周报 | Stage 0-3 | 最多 30 个机器候选、最多 10 个评审候选、人工选择 1–3 个深挖 |
| `VALIDATE_ANCHOR` | 已知型号/系列/平台 | Stage 0-3 | 大单品与配件生态判断 |
| `VALIDATE_SKU` | 已知配件想法、ASIN 或竞品 | Stage 0-5 | 反向锚点/生态验证、风险/兼容闸门、推进结论 |
| `PILOT_HANDOFF` | 已有证据、样品或成本 | Stage 0、4-6 | 原型验收、单位经济、试销/上架交接 |
| `MONITOR` | 已有 opportunity/ASIN/关键词 | Stage 0、6 | baseline、差量监控计划、复核规则 |

当输入不完整但风险可控时，采用最小合理假设继续，并把假设登记为 `E0`；只有会改变站点、产品身份、预算、风险等级或外部动作的缺口才需要用户拍板。

调用评分脚本时显式设置 `decision_scope`：只判断大单品用 `anchor`；判断完整配件生态用 `ecosystem`；判断具体 SKU、原型或试销用 `sku`。脚本只让当前 scope 及其前置卡参与总决策，后续未适用卡的 `null` 不应阻断前序判断。

## Stage 0 接单 + 六个执行阶段

### Stage 0：任务与约束

确认运行模式、目标站点、币种、目标大单品/配件、预算与时间边界。建立 `opportunity_id`，记录数据源可用性矩阵。币种、型号或站点未知时不得计算利润或给最终试销结论。

### Stage 1：候选生成与大单品身份/兼容边界解析

`DISCOVER` 的唯一发现底层事实是 Amazon US 官方 ABA 周报。已配置并授权时，先用 `fetch_lingxing_aba.py` 自动拉取；否则接收人工官方 `.csv/.xlsx` 导出。两条路径都必须记录实际 `provider_adapter`，但保持 `origin_system=amazon_brand_analytics_search_terms` 和相同观察键。随后做不可变归档、SHA-256、表头指纹、周期与行数校验；`--week` 只声明期望周，人工文件必须自带可验证周期。领星接口的 `data_start_time` 是 Amazon 周的周日起始日，实际周期为周日至周六，并按结束日所在 ISO 周生成 week key；provider-native GZIP JSON 必须流式落盘、完整校验后再做有界候选证据投影，禁止全量载入内存。相同 raw SHA 不得跨周复用；同周同校验和幂等，同周不同校验和 `CONFLICT`，行数低于此前四个已接受周中位数 70% 时 `QUARANTINED`，缺周为 `MISSING_SNAPSHOT`。再对搜索词和 Top3 点击商品角色做正向/反向发现，形成最多 30 个机器候选与最多 10 个评审候选，目标 6 个直接锚点、4 个反向兼容，不为凑数降门槛。人工从中选择 1–3 个深挖。

所有模式随后把对象解析为：品牌 → 平台/系列 → 代际 → 型号 → 尺寸/年款/区域/版本。雷达只负责提出实体与缺口；人工选中后，必须用独立 `AnchorIdentityResolution` artifact 绑定候选批次 SHA，并用实际采用的 E2+ 官方规格/兼容证据生成完整 `IN_SCOPE / OUT_OF_SCOPE / BOUNDARY_ONLY` 型号树，逐项清除 `missing_fields`。HTML 和人工样例只能作为 `SEED_ONLY + E0` Fixture；自然命中不加排名。首周候选标 `NEW`，最近四周至少出现三周才标 `REPEAT_OBSERVED`。

退出条件：对象可唯一描述，或结论为 `HOLD` 等待身份补证。

### Stage 2：大单品成立验证

验证四个必需维度：`identity / demand / lifecycle / accessory_propensity`。大单品必须能落到明确兼容边界、有活跃用户存量，并持续产生保护、替换、维修、安装、个性化或功能增强需求。高价格、强品牌或主商品销量高不能替代配件倾向证据；站外销售的 RV/车辆可用官方销量、注册量或保有量作为 `installed_base`。

退出条件：大单品卡达到证据覆盖门槛并可 `ADVANCE`，且已用 `build_qualified_anchor.py` 物化 `QualifiedAnchor` artifact。机器 `review_batch.shortlist` 不是人工选择；构建器必须另外读取遵循 `human-anchor-selection.schema.json` 的 `CONFIRMED` artifact，只接受其中 1–3 个候选。候选本身可以是 `PROPOSED` 并带空型号树，但独立 `anchor-identity-resolution.json` 必须把它解析为 `RESOLVED`，绑定同一候选批次，并用实际采用的 E2+ 官方规格/兼容证据闭合全部型号树和兼容缺口；若纠正 heuristic 的身份字段，必须用 `proposal_corrections[]` 逐项绑定原值、新值、原因与证据。实际用于评分和闸门的每条 E2+ 证据还必须被独立 `human-anchor-evidence-review.json` 逐条确认来源、定位、对象、站点和时间窗；复核文件绑定评分输入 SHA。构建器重放与解析后型号树 SHA 绑定的 anchor 评分，并重新读取原始 ABA 归档核对字节数与 SHA。QualifiedAnchor 必须绑定人工选择、身份解析、人工证据复核、当前 `contracts/scoring.json` 的版本与 SHA、完整锚点评分维度、型号树、标准化快照与原始 ABA 文件。证据不足为 `HOLD`，证据充分但不成立为 `NO_GO`。

### Stage 3：配件生态与未满足需求

验证配件词簇、商业成交信号、重复 VOC、官方空白、第三方开放度、竞争可进入性和时间窗口。把需求聚类进 `value_mechanism[]`，并记录 `official_accessory_gap`、`integration_surface`、明确兼容范围与配件竞品。Stage 3 必须产出机器可读 `opportunity-candidates.json`；每条记录是一个具体配件 Listing 假设，不是锚点本体。

下游选品系统新路由到此结束：只有绑定可读且 SHA 匹配的 `QualifiedAnchor`、`ecosystem + ADVANCE + human_confirmation=CONFIRMED` 的机会，才能通过 `build_opportunity_handoff.py` 生成本地 dry-run 草稿。机会批次的 `route` 由锚点品牌＋系列确定，例如 `Stanley Quencher 配件`；无系列时才使用规范名称。`source` 固定为 `Amazon ABA`，领星只是 `provider_adapter`。生成器会复核锚点 ID、run、站点、日期、评分、覆盖率、证据复核与原始 ABA 文件；ecosystem 评分输入还必须绑定同一市场/日期、QualifiedAnchor hero、型号树 SHA 和机会节点。锚点 ASIN未知时禁止投影竞品 URL；已知时只接受 Amazon US 详情页配件 ASIN，不得等于锚点本体 ASIN，且非空竞品 URL 必须绑定评分实际采用、`entity_or_query` 精确等于同一 ASIN 的 E2+ 配件角色证据。`monthly_sales` 在存在独立的三个月实测销量契约前必须为 `null`。完整型号树通过 `snapshot_path` 关联；manifest 固定 `consumer_registration_status=NOT_REGISTERED`，不执行产品主表写入、采购、询盘、打样、Listing、投放或放量。

退出条件：配件生态卡可复算，机会假设有独立证据和明确反证。

### Stage 4：SKU 假设、兼容与风险闸门

把机会转成具体 SKU 假设：目标用户、使用场景、价值主张、兼容矩阵、设计取向、安装/拆卸、材质、公差、质量与售后边界。本阶段使用 `hypothesis_id`，最终规格未收敛时 `sku_id=null`。先检查 `HARD_VETO` 与 `CONDITIONAL_HOLD`，再判断是否进入原型。

退出条件：无未处理硬红灯；兼容范围能写成可测试规格；风险负责人和补证动作已明确。

### Stage 5：原型、供应链与单位经济

用真实大单品做适配、耐久、安装、失败样本和目标用户测试；用带币种的完整成本模型验证报价、MOQ、模具、质检、头程、平台费、广告与退货准备金。市场证据通过但执行验证未完成时，最多给 `ADVANCE`，不能直接给 `PILOT`。

退出条件：原型、兼容、单位经济、风险复核四项均达到合同要求的 E4 并通过后才可 `PILOT`；市场闸门已通过但执行验证未完成时为 `ADVANCE`，证据不足或条件风险未关闭时为 `HOLD`，有充分证据的硬否决或商业失败才为 `NO_GO`。

### Stage 6：交接、监控与回灌

生成产品/Listing/FAQ/客服/监控 handoff，定义 baseline、daily delta、weekly synthesis、monthly decision 和停损规则。`SCALE` 只能由真实试销 KPI、退货原因、评论、利润和兼容反馈支持，不由评分脚本自动判定。

## 强制读取路由

- 每次执行先读 [methodology.md](references/methodology.md) 与 [evidence-contract.md](references/evidence-contract.md)。
- 需要打分、比较、推进或淘汰时，读 [scoring-and-gates.md](references/scoring-and-gates.md)，并以 [scoring.json](contracts/scoring.json) 为唯一机器真相源。
- 涉及售价、报价、MOQ、利润、首批投入或试销时，读 [economics.md](references/economics.md)。
- 调数据前读 [tool-routing.md](references/tool-routing.md)，按能力选择当前可用工具，并登记降级边界。
- 导入或发现 ABA 候选时必须读 [aba-weekly-radar.md](references/aba-weekly-radar.md)，并以 [aba-discovery.json](contracts/aba-discovery.json) 为机器真相源。
- 通过领星拉取 ABA 时还必须读 [lingxing-aba-adapter.md](references/lingxing-aba-adapter.md)，并以 [lingxing-aba-adapter.json](contracts/lingxing-aba-adapter.json) 为适配器真相源；不得持久化凭证或 access token。
- 生成报告或 handoff 时读 [output-contract.md](references/output-contract.md) 并复用 `templates/`。
- 生成下游选品系统草稿时必须读 [opportunity-handoff.md](references/opportunity-handoff.md)；脚本只允许本地 dry-run。
- 创建监控草案或复盘回灌时读 [monitoring-loop.md](references/monitoring-loop.md)。
- 只有需要校准异常与边界案例时才读 [examples.md](references/examples.md)；示例是测试向量，不是现实市场事实。

## 工具不可用时

不要因为单一 MCP/skill 不可用而中断整个研究，也不要伪造其结果：

1. 记录能力、首选数据源、实际数据源、状态、失败原因与影响阶段。
2. 用同能力的可用适配器继续，例如 Amazon 市场证据可在 SellerSprite、Sorftime、ABA/XYDC 或可追溯页面之间降级。
3. 缺失维度保持 `null`；覆盖不足时决策必须是 `HOLD`，不能把“没查到”写成“市场不存在”。
4. 输出中明确写 `not_used / unavailable / partial / stale`，并列出补证动作。

## 决策枚举

只使用以下状态，不另造近义词：

| 枚举 | 中文 | 含义 |
| --- | --- | --- |
| `ADVANCE` | 推进下一闸门 | 证据允许继续，但尚未达到试销条件 |
| `PILOT` | 小批量试销 | 执行验证完成，可按停损规则小批量验证 |
| `HOLD` | 暂缓补证 | 证据缺失、冲突或条件红灯尚未解除 |
| `NO_GO` | 终止 | 硬否决或充分证据表明不成立 |
| `SCALE` | 放量 | 真实试销数据通过，进入放量；不得由市场评分自动产生 |

## 默认交付外壳

每次最终输出至少包含：

1. `结论`：状态、适用对象、站点、as-of、置信度。
2. `证据覆盖`：事实、代理指标、推断、缺口与冲突。
3. `闸门与评分`：硬否决、条件暂缓、三卡中本次适用的卡、分数和覆盖率。
4. `机会/风险`：SKU 假设、兼容边界、单位经济或风险。
5. `下一步`：负责人、输入、输出、截止/复核时间；外部动作标记为“草案”或“已授权执行”。

需要复算分数时，使用：

```bash
python3 scripts/score_opportunity.py path/to/opportunity.json --format human
```

需要检查包完整性时，使用：

```bash
python3 scripts/validate_skill.py --root . --strict
```
