# 证据契约

本文件规定证据如何采集、去重、分级、引用和用于决策。评分维度要求的最低证据等级以 `../contracts/scoring.json` 为准；本文件解释 E0–E4 的执行语义。

## 1. 证据不是结论

每条证据只能支持一个清晰 claim。执行者必须区分：

- `FACT`：来源直接返回或原文明确表达的事实
- `INFERENCE`：由一个或多个事实推导出的解释
- `HYPOTHESIS`：尚待验证的产品或商业假设
- `ACTION`：下一步动作，不是事实

禁止把代理指标写成因果结论。例如，广告词多不能推出利润差；社群有抱怨不能推出 Amazon 稳定销量；核心产品售价高不能自动推出配件付费意愿高。

## 2. E0–E4 证据等级

| 等级 | 定义 | 可支持的动作 |
| --- | --- | --- |
| `E0` | 无可追溯证据、仅主观猜测，或来源/时间/对象不明 | 只能登记假设；关键维度必须 `null` |
| `E1` | 可追溯但很弱的线索，如单条原声、单一代理指标、低匹配样本 | 形成补证方向，不能单独推动商业决策 |
| `E2` | 与 claim 直接相关的单一可靠来源，口径、对象、市场和时间清楚 | 支持阶段初判；是否足够由评分合同逐维决定 |
| `E3` | 两个及以上独立来源相互印证，且对象、口径与时间范围可比较 | 可支持研究闸门的 `ADVANCE`，不能单独批准 `PILOT` |
| `E4` | 最新、直接、可复核的一手执行验证，例如真实设备原型/适配、正式报价与完整成本、合规/责任审查或经营实绩 | 支持小批量市场 `PILOT`、高责任决策或 `SCALE` 复盘 |

E 等级评估的是 claim 的证据强度，不是工具声望。工具可用不等于 E2，多个工具也不必然等于 E3。

## 3. 证据台账字段

每条 evidence 记录至少包含：

| 字段 | 要求 |
| --- | --- |
| `evidence_id` | run 内唯一，例如 `EV-ANCHOR-001` |
| `opportunity_id` | 所属机会；候选阶段即可生成，跨文档保持稳定 |
| `hypothesis_id` | 所属 SKU 假设；不适用时为 `null` |
| `sku_id` | 已形成明确 SKU 时填写；形成前为 `null` |
| `claim_id` | 所支持的唯一原子 claim；同一原始材料支持多个 claim 时拆成多条 evidence 记录和不同 evidence IDs，并可共用 `raw_reference` / `independence_key` |
| `claim_type` | `FACT` / `INFERENCE` / `HYPOTHESIS`；有效等级上限以 `scoring.json.claim_type_policies` 为准 |
| `evidence_type` | 使用 `scoring.json` 的 `evidence_types` 枚举；描述证据能证明什么，不能用来源族代替 |
| `source_family` | Amazon 市场数据、VOC、趋势、供应链、合规、实测、经营数据等 |
| `source_name` | 实际工具、页面、报告、ASIN、供应商或测试名称 |
| `independence_key` | 底层数据或主体的去重键 |
| `origin_system` | 原始事实系统，例如 `amazon_brand_analytics_search_terms`；不能写适配器名称 |
| `provider_adapter` | 本轮怎样取得记录，例如手工官方导出、MCP 或 CLI；不改变观察身份 |
| `observation_id` | 原始观察的稳定键；官方 ABA 固定为 `amazon_aba:{marketplace}:{period_end}:{normalized_keyword}` |
| `stage_allocation` | `DISCOVERY_ONLY / ANCHOR_ONLY / ECOSYSTEM_ONLY / NOT_APPLICABLE`；同一 ABA 观察只能有一个正式阶段 |
| `market_evidence_eligible` | Fixture、Seed、隔离快照和缺失记录必须为 `false` |
| `marketplace` | 站点/国家；无市场属性时写 `GLOBAL` 并解释 |
| `entity_or_query` | 型号、ASIN、关键词、供应商、测试样品等 |
| `time_window` | 数据覆盖期；快照写快照时间 |
| `observed_at` | 事实发生或数据对应时间 |
| `verified_at` | 官方规格最近一次人工/机器复核日期；官方规格 freshness 只看该字段 |
| `retrieved_at` | 本轮获取时间，使用带时区的 ISO 8601 |
| `as_of` | 该证据被视为有效的决策时点 |
| `value` / `unit` | 指标值及单位；文本原声使用受控短摘录或摘要 |
| `statement` | 该记录直接支持的原子 claim 陈述；投影到评分输入时映射为 `claim` |
| `method` | 查询参数、样本规则、计算方法或测试条件 |
| `locator` | 可直接定位原始记录的 URL、artifact ID、文件行号或记录 ID；E2 及以上必须非空 |
| `citation` | URL、文件路径、原始 artifact ID、行号或记录 ID |
| `test_or_quote_id` | 原型/兼容/风险测试或正式报价的唯一记录 ID；适用的 E4 必填 |
| `spec_or_batch_id` | 当前产品规格、样品版本、供应商批次或经营批次；当前规格类 E4 必填 |
| `evidence_level` | `E0`–`E4` |
| `limitations` | 样本偏差、口径差异、不可见字段、潜在利益关系等 |
| `conflict_group_id` | 冲突组 ID；无冲突为 `null`，有冲突时同组证据使用同一 ID |
| `conflict_status` | `NONE` / `UNRESOLVED` / `RESOLVED`；有冲突组时不得为 `NONE` |
| `reconciliation` | 冲突如何被新证据、口径校正或范围拆分解决；`conflict_status=RESOLVED` 时必须非空，其他情况可为 `null` |

`claim_type` 是唯一的 claim 性质字段；不再使用 `fact_or_inference` 这类并行字段。`FACT` 仍须经证据类型、时效、可追溯性与当前规格策略校验；`INFERENCE` 的有效等级最高为 E1；`HYPOTHESIS` 最高为 E0，不能覆盖评分维度或闸门。动作不是 evidence claim，应进入独立动作表。

每条证据的 `marketplace` 必须与 run 的 marketplace 一致，或为确实不属于单一市场的 `GLOBAL`；使用 `GLOBAL` 时必须在限制中说明为何可跨市场使用。`entity_or_query` 必须精确到该 claim 实际观察的型号、ASIN、查询词、供应商或测试对象，不得只写泛类目。

引用缺少对象、时间或原始定位时，最高只能按 E1 使用。

完整台账投影到评分输入时，字段必须按 `evidence_id -> id`、`evidence_level -> level`、`source_name -> source`、`statement -> claim` 映射，`claim_type`、`evidence_type`、`source_family`、`independence_key`、`origin_system`、`provider_adapter`、`observation_id`、`stage_allocation`、`market_evidence_eligible`、`marketplace`、`entity_or_query`、`claim_id`、`verified_at`、`conflict_group_id` 与 `conflict_status` 原样保留。`reconciliation` 只保留在完整审计台账，不进入当前严格评分输入。E3 不是可由单条记录自我声明的属性：至少两条合格的 E2 以上证据必须具有不同 `independence_key`，且都与同一 `claim_id` 和允许的 `evidence_type` 直接相关。

## 4. 独立来源去重

独立性按底层数据和主体判断，不按工具名称判断。

### 4.1 必须视为同一来源

- SellerSprite 与 Sorftime 返回同一 Amazon Listing/BSR/评论底层数据
- 同一篇文章被搜索引擎、聚合站和社媒重复转载
- 同一供应商的多个店铺、销售账号或重复报价
- 同一条评论被多个 VOC 工具抓取
- 同一内部报表的 CSV、截图和 HTML 导出
- 同一 ABA 官方记录经 CSV、XLSX、MCP 或第三方工具转述

这些记录可以互相校验抓取准确性，但 `independence_key` 相同，只能计作一个独立来源。

### 4.2 可以视为不同来源族

- Amazon 可验证需求数据与独立用户 VOC
- 两家无关联供应商的正式报价
- 官方规格/合规要求与独立实验室测试
- 平台订单实绩与外部关键词趋势
- 受控样品实测与售后/退货数据

来源族不同仍须与同一 claim 直接相关；无关数据不能为了凑 E3 而拼接。

## 5. Freshness 与 `as_of`

所有结论必须写 `as_of`。`retrieved_at` 只说明何时抓取，不说明数据本身新鲜。

机器 freshness 上限只从 `scoring.json.evidence_type_policies.<evidence_type>.max_age_days` 读取，本文不复制天数。先将现实证据映射到证据类型，再执行对应策略：

| 现实证据 | 主要映射 | 额外处理 |
| --- | --- | --- |
| 价格、库存、促销、BSR、关键词需求 | `amazon_demand` | 过期则重抓，不得沿用旧快照冒充当前市场 |
| 广告、自然/付费流量结构 | `traffic` | 保留站点、口径和数据窗口 |
| 评论、Q&A、社群原声 | `voc` | 保留样本、主题编码和最近窗口 |
| 同口径时间序列 | `trend` | 相对趋势不得冒充绝对需求 |
| 供应商报价/生产记录 | `supply` | 额外检查报价有效期、最终规格和批次 |
| 官方规格 | `official_spec` | 必须核验当前版本；型号或版本不明时不得升级 |
| 官方销量、注册量或保有量 | `installed_base` | 适合车辆/RV 等站外主商品；保留地区、口径、周期和覆盖对象 |
| 样品、兼容、单位经济、风险复核、真实经营 | 对应的 `prototype / compatibility / unit_economics / risk / pilot_result` | 规格、供应商或批次变化后必须重验 |

用户、法规、平台政策、权威发布主体或报价有效期给出更严格要求时，使用更严格值。法规、平台政策和官方兼容声明还必须在决策时核对当前有效版本，不能只依赖时间窗口。

计算方式默认是 `freshness_age = as_of - observed_at`；若只有数据窗口，则以窗口结束日计算。`official_spec` 例外地使用 `verified_at`。时间未知视为 stale，而不是默认当天。

## 6. 缺失数据处理

- 缺失证据写 `null` / `UNKNOWN`，不得以 0 分代替。
- 0 代表已有证据确认表现处于评分锚点 0；`null` 代表不知道。
- 缺失项不进入加权分母；是否达到最低覆盖率由评分合同判断。
- 任一硬闸门状态为 `UNKNOWN` 时，最终不得越过 `HOLD`。
- 工具授权失败、配额耗尽、接口不支持或数据窗口不足，记录为 capability gap，不记录为市场负面证据。
- `not_observed_in_report` 只说明词未出现在该周热门记录集合，不是 0 需求或反证。
- 补证动作必须指明要解决的 claim、所需最低 E 等级、候选来源、负责人和日期。

## 7. 冲突证据处理

发现冲突时禁止静默平均或只保留支持预设立场的数据。

1. 确认对象、marketplace、变体、币种、时间窗口和指标定义是否一致。
2. 为每条冲突记录独立 evidence ID，并建立 `conflict_group_id`。
3. 优先使用更直接、更新鲜、口径更透明、样本覆盖更高的来源。
4. 若能解释冲突，记录非空 `reconciliation` 和剩余限制；没有可复核 reconciliation 时不得将状态改为 `RESOLVED`。
5. 若冲突会改变闸门或决策，相关 claim 最高为 E2，决策为 `HOLD`。
6. 只有新增独立证据解决冲突并由 operator 记录非空 `reconciliation` 后，才能标记 `RESOLVED` 并恢复 E3/E4。

## 8. 证据覆盖与决策约束

- `ADVANCE`：所有闸门关键 claim 达到评分合同的最低 E 等级，且覆盖率达标。
- `PILOT`：专指小批量市场试销；合同要求的执行维度必须达到 E4，且真实设备原型、兼容、单位经济和风险复核均已完成。E3 不能单独批准。
- `HOLD`：关键维度为 E0/E1、stale、冲突未解、覆盖不足或硬闸门未知。
- `NO_GO`：必须有足够证据确认硬否决或商业失败；不能因“查不到”淘汰。
- `SCALE`：必须有当前规格下的真实试销、质量、退货、成本与需求证据，通常要求 E4；研究数据不能替代。

最终报告同时输出：`score`、`coverage`、`confidence`、`data_boundary`。高分低覆盖不得伪装为高置信度。

## 9. 最低引用规范

每个关键结论至少列出 evidence ID。对外部数据还应尽可能提供：

- Amazon：marketplace、ASIN、变体、查询词、窗口
- VOC：来源社区/页面、日期、样本数、主题编码方法；短摘录不能脱离语境
- 趋势：关键词、geo、category、时间段、相对值说明
- 供应链：供应商主体、报价日期、币种、贸易条款、MOQ、样品/量产口径
- 合规：权威发布主体、文号/版本、生效日期、适用市场
- 实测：样品版本、测试条件、通过标准、原始记录

没有可点击链接时，必须给可复核的本地路径或 artifact ID。不得写“据调研”“网上显示”之类不可追溯表述。
