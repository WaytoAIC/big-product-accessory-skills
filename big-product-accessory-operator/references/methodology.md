# 方法论与阶段状态机

本文件定义“大单品配件机会”从接单到交接的执行顺序。它是流程规范，不保存分值、权重或阈值；三张评分卡的唯一权威是 `../contracts/scoring.json`。

## 1. 核心术语

| 术语 | 定义 | 不等同于 |
| --- | --- | --- |
| 锚点产品（anchor product） | 用户能辨认并主动搜索的具体型号、系列或平台 | 泛品牌、泛类目 |
| 兼容簇（compatibility scope） | 一个 SKU 能被明确声明兼容的一组型号、代际、尺寸、地区版本和例外项 | “全系列通用”之类未验证承诺 |
| 配件生态（accessory ecosystem） | 围绕锚点产品存在可追踪的搜索、购买、使用、维修或替换行为 | 只有灵感图或单条抱怨 |
| SKU 假设 | 可被验证的“目标用户 + 场景痛点 + 产品方案 + 兼容范围 + 目标价格”组合 | 已批准立项 |
| 执行闸门 | 只有满足入口、证据、评分和风险条件后才能通过的阶段检查 | 普通待办列表 |
| 数据边界 | 本轮覆盖的市场、时间、数据源、不可用能力和仍未知事项 | 免责声明套话 |

### 1.1 四层对象

| 对象 | 成立条件 | 是否市场证据 |
| --- | --- | --- |
| `SeedReference` | 人工经验或历史材料中的解析样例 | 否；固定 `SEED_ONLY + E0` |
| `AnchorCandidate` | 被当前 ABA 观察自然发现，并能初步解析身份 | 是候选，不代表合格 |
| `QualifiedAnchor` | 身份、需求、生命周期、配件倾向四个必需维度均通过证据门槛 | 是 |
| `AccessoryOpportunity` | 围绕合格锚点形成具体需求、兼容边界和商业信号的配件 Listing 假设 | 是；仍需人工确认 |

大单品正式定义为：

> 一个能被用户明确识别和主动搜索、可以落到品牌＋系列＋型号／代际／年款／尺寸／区域版本、拥有仍活跃的用户存量，并持续产生可归因于该兼容边界的保护、替换、维修、安装、个性化或功能增强需求的产品锚点。

大单品不等于高价格、强品牌或 Amazon 主商品销量高。`AMAZON_NATIVE / HYBRID / EXTERNAL` 必须显式记录；车辆、RV 等站外销售产品要用官方销量、注册量或保有量补 `installed_base`。

## 2. 固定决策枚举

所有阶段和模板只能使用以下决策值；中文说明不能替代枚举值。

| 枚举 | 中文 | 含义 |
| --- | --- | --- |
| `ADVANCE` | 推进下一闸门 | 当前阶段证据与评分足以继续，但不代表已批准采购或上架 |
| `PILOT` | 小批量试销 | 已通过真实设备原型、兼容、单位经济与风险复核，允许在有上限的预算、数量和时间内验证市场 |
| `HOLD` | 暂缓补证 | 关键证据缺失、冲突、过期，或条件性风险尚未关闭；不是淘汰 |
| `NO_GO` | 终止 | 已有充分证据显示不成立，或命中不可接受的硬否决 |
| `SCALE` | 放量 | 已有真实试销和质量数据支持扩大投入；研究分数永远不能自动给出 |

风险灯号、置信度和决策必须分列。`红灯` 不是决策值，`观察` 应映射为 `HOLD`；样品/原型测试仍是 `ADVANCE`，只有小批量市场试销才是 `PILOT`。

## 3. Stage 0 接单

Stage 0 不是执行闸门。它负责把用户请求转换成一次可审计的 run。

### 3.1 识别运行模式

| 模式 | 用户输入 | 默认执行路径 |
| --- | --- | --- |
| `DISCOVER` | 领星自动拉取或人工 fallback 的 Amazon US 官方 ABA 周报 | Stage 1 → 2 → 3；人工从最多 10 个评审候选中选 1–3 个深挖 |
| `VALIDATE_ANCHOR` | 具体型号、系列、平台或核心 ASIN | Stage 1 → 2 → 3 |
| `VALIDATE_SKU` | 已有配件方向或配件 ASIN | Stage 1 → 2 → 3 → 4 → 5；反向验证锚点成立后再验证生态与 SKU |
| `PILOT_HANDOFF` | 已验证机会需要小批量试销、Listing 或监控交接 | Stage 4 → 5 → 6；复核风险与 E4 执行证据 |
| `MONITOR` | 已绑定 opportunity/监控对象，或已有 seed/历史决策 | Stage 6；无 seed 时先建立 baseline，已有 seed 时重放并按 `monitoring-loop.md` 复算受影响闸门 |

### 3.2 必填上下文

必须记录：

- `run_id`、`mode`、`generated_at`、`as_of`
- marketplace、目标用户、币种和语言
- 已知锚点产品、型号/代际/尺寸/地区版本
- 用户预算、利润目标、时间窗口和明确禁区；未提供则标 `UNKNOWN`
- 本轮允许的动作；默认只允许读数据和生成本地交付物
- 能力清单与数据边界

用户未给出时，可仅为初步 `DISCOVER`/锚点研究暂用 Amazon US 与 USD，但必须在报告顶部标为 `E0` 临时假设，不能伪装成用户输入。marketplace 或币种会改变税费、价格、兼容、风险或决策时，必须先请用户确认；未确认前不得将临时默认用于最终利润结论或 `PILOT`。

### 3.3 Stage 0 退出条件

只有同时完成以下事项才进入 Stage 1–6：

1. 运行模式已确定。
2. marketplace、`as_of` 和决策币种已确定。
3. 外部副作用授权状态已记录。
4. 评分合同 `../contracts/scoring.json` 可读取并通过结构校验。
5. 关键能力已探测；不可用能力已进入数据边界。

评分合同不可读或版本不可识别时，决策只能是 `HOLD`，不得手工发明权重或阈值。

## 4. Stage 1–6 六个执行闸门

| 阶段 | 入口 | 必做动作 | 主要输出 | 允许的退出决策 |
| --- | --- | --- | --- | --- |
| Stage 1 候选生成与身份/兼容边界解析 | `DISCOVER` / `VALIDATE_ANCHOR` / `VALIDATE_SKU` | DISCOVER 生成候选；所有适用模式均解析大单品身份和兼容边界 | 规范化对象、兼容边界及证据缺口 | `ADVANCE` / `HOLD` / `NO_GO` |
| Stage 2 锚点成立 | `DISCOVER` / `VALIDATE_ANCHOR` / `VALIDATE_SKU` 且身份可描述 | 按 `cards.anchor` 评分；检查生命周期、搜索心智和边界 | `QualifiedAnchor` artifact、评分、覆盖率、型号树与快照 SHA | `ADVANCE` / `HOLD` / `NO_GO` |
| Stage 3 配件生态 | Stage 2=`ADVANCE` 且 `QualifiedAnchor` 可读、SHA 匹配 | 按 `cards.ecosystem` 评分；验证配件搜索、交易、VOC、开放度和竞争 | 生态评分、配件形态地图与绑定锚点的机会批次 | `ADVANCE` / `HOLD` / `NO_GO` |
| Stage 4 SKU 假设 | Stage 3=`ADVANCE` | 把痛点转成 SKU 假设，明确场景、兼容簇和差异化；不做最终商业批准 | SKU 假设池、风险预检、待验证项 | `ADVANCE` / `HOLD` / `NO_GO` |
| Stage 5 商业可行性 | SKU 假设具备基础规格 | 完成真实设备原型、兼容、单位经济与风险复核；再按 `cards.sku` 评分 | SKU 决策记录、市场试销边界或淘汰理由 | `ADVANCE` / `PILOT` / `HOLD` / `NO_GO` |
| Stage 6 交接与闭环 | Stage 5=`PILOT`，或 `MONITOR` 已绑定 opportunity/查询对象可新建 baseline，或已有可复现 seed/历史决策，或已有真实 pilot 数据 | 生成试销/Listing/监控任务包；复核副作用授权 | 可执行 handoff、seed、复盘日期 | `ADVANCE` / `PILOT` / `HOLD` / `NO_GO` / `SCALE` |

### 4.1 Stage 1：候选生成与身份/兼容边界解析

- `DISCOVER` 先按 `aba-weekly-radar.md` 导入官方周报；领星已配置时自动拉取，否则使用人工官方导出 fallback。机器最多保留 30 个候选和 10 个评审候选，目标 6 个直接锚点、4 个反向兼容，不强行补满。
- 候选必须落到型号、系列或平台；同时记录兼容边界为什么可能成立。
- 人工从评审候选选择 1–3 个进入 Stage 2；其他模式只解析用户给定对象，不另造候选池。
- 为候选规范化品牌、型号、代际、尺寸、地区版本、核心标识和例外项；名称相近不能视为兼容。
- 雷达的 heuristic 解析是提案，不是兼容事实。选中后必须生成独立 `AnchorIdentityResolution`：绑定候选批次路径与 SHA，用实际采用的 E2+ 官方规格/兼容证据建立型号树，并逐项覆盖机器候选的全部 `missing_fields`。对已经 `RESOLVED` 的实体，品牌、系列、型号、平台、实体类型和市场类型不能偷换；对 `PROPOSED` 的机器拆分允许纠错，但每个变化都必须在 `proposal_corrections[]` 中绑定原值、新值、原因和同一解析证据。
- 候选来源要覆盖用户约束，不得只从固定品牌清单中抽取。
- 排除项也要保存原因，避免下一轮重复研究。
- 本阶段不因“1688 有货”或单条 VOC 直接 `ADVANCE`。
- `SeedReference` 只验证解析；当前 ABA 自然命中也不获得额外排名。

### 4.2 Stage 2：锚点成立

- 从评分合同读取 `cards.anchor` 的维度、权重、证据下限、市场闸门和覆盖率要求。
- `identity / demand / lifecycle / accessory_propensity` 四个维度必须覆盖；`accessory_propensity` 不得由售价或品牌知名度推断。
- `QualifiedAnchor.qualification.dimensions` 必须完整投影当前 `cards.anchor` 的全部维度；其中上述四项是强制覆盖项，其他维度仍参与分数和覆盖率复算，不能省略后手填总分。
- 每个维度必须绑定 evidence ID；缺失项记 `null`，不得记 0。
- 大单品名称与兼容簇分开记录。一个平台成立，不代表任意 SKU 都能跨代兼容。
- 只有合同允许的分数与覆盖率同时达标，且无未知硬闸门，才能 `ADVANCE`。
- `ADVANCE` 必须由 `build_qualified_anchor.py` 生成 `qualified-anchor.json`。构建器要求候选已进入机器 `review_batch.shortlist`，另有 1–3 条人工深挖选择 artifact、独立且已确认的身份解析 artifact，以及一份绑定评分输入 SHA 的人工证据复核 artifact，精确覆盖评分和闸门实际采用的全部 E2+ 证据。机器候选可为 `PROPOSED`，但解析后的身份必须为 `RESOLVED`，型号树的节点和属性引用必须来自评分实际采用的 E2+ `official_spec / compatibility` 证据；ABA 快照必须可验证，原始 CSV/XLSX 归档的字节数与 SHA 必须重新核对，并按当前评分合同重放到 `ADVANCE`。输出记录评分合同版本与 SHA、型号树、人工选择、身份解析、人工证据复核、标准化快照与原始 ABA 文件路径和 SHA。该 artifact 是 Stage 3 的硬入口，不是可选附件。

### 4.3 Stage 3：配件生态

- 从评分合同读取 `cards.ecosystem`，不得沿用锚点评分的证据覆盖不足。
- 验证“有人需要配件”和“存在可进入的第三方空间”两件不同的事。
- 同一 Amazon 底层数据经多个工具返回，只算一个独立来源。
- 配件生态成立仍不等于某个 SKU 可盈利。
- 功能增强、个性化、保护、痛点解决、替换维修、收纳便利统一记录在 `value_mechanism[]`；机制数量本身不计算机会大小。
- `official_accessory_gap` 与 `ecosystem_growth_signal` 只作生态诊断，不直接增加锚点分数。
- 输出 `opportunity-candidates.json`。顶层 `snapshot_path/snapshot_sha256` 和每条 `qualified_anchor_ref` 必须指向同一有效 `QualifiedAnchor`。下游选品系统 opportunity-only 路由在 Stage 3 结束；后续 Stage 4–6 仍属于主 Skill，但不随该路由自动运行。

### 4.4 Stage 4：SKU 假设

每条假设至少包含：

```text
hypothesis_id
target_user
usage_scenario
pain_statement
proposed_solution
compatibility_scope
target_price
differentiation
required_claims
known_risks
evidence_ids
next_validation
```

Stage 4 只创建 `hypothesis_id`；在最终规格和兼容簇未收敛前 `sku_id=null`，进入 Stage 5 并形成可版本化的明确规格后才生成 `sku_id`。

本阶段只允许把假设推进到 Stage 5。不得使用“做”“上架”“放量”等未经过商业闸门的结论。

### 4.5 Stage 5：商业可行性

执行顺序固定：

1. 运行硬否决与条件性风险闸门。
2. 检查关键证据级别、时效和覆盖率。
3. 完成 `economics.md` 的完整成本模型。
4. 用真实设备/最终规格原型完成适配、关键体验与风险验证，并使合同要求的执行维度达到 E4。
5. 按 `cards.sku` 评分。
6. 按评分合同与决策优先级输出 `ADVANCE`、`PILOT`、`HOLD` 或 `NO_GO`。

没有报价、兼容验证或责任方案时，不能用高总分掩盖未知项。

### 4.6 Stage 6：交接与闭环

- `PILOT` 专指小批量市场试销，必须带预算上限、数量上限、试销周期、成功/停止标准和复盘日期。样品、原型或单机适配阶段仍为 `ADVANCE`。
- 默认只生成 handoff、配置草案和监控 seed；不得自动联系供应商、创建外部任务、发消息、投广告、下单或发布 Listing。
- 只有用户明确授权后才能执行外部副作用，并在输出记录授权范围和执行结果。
- `SCALE` 只能由真实 pilot 结果与月度决策产生，不能由研究分数自动产生。

## 5. 跳过与回退规则

- 已知锚点不生成候选池，但仍执行 Stage 1 的身份与兼容边界解析，再执行 Stage 2。
- 已知 SKU 不生成候选池，但必须执行 Stage 1 身份解析、Stage 2 锚点成立评分和 Stage 3 生态反向验证；不得跳过 Stage 2。
- `PILOT_HANDOFF` 必须重跑 Stage 4 风险/兼容闸门和 Stage 5 执行验证，不能仅凭旧结论直接 Stage 6。
- 任何阶段遇到关键证据缺失、冲突或过期，回退为 `HOLD` 并列出最小补证动作。
- 命中硬否决时直接 `NO_GO`；若否决事实本身未达到所需证据级别，则为 `HOLD`。
- 数据源不可用不是市场失败，不得因此给 `NO_GO`。
- 用户改变 marketplace、型号范围、币种或核心规格时，新建 run 或显式重置受影响阶段，不能沿用旧分数。

## 6. 完成定义

一次 run 只有在以下内容齐全时才算完成：

- 决策枚举与中文解释一致
- 三卡中适用的卡已按评分合同计算并记录合同版本
- Stage 2=`ADVANCE` 时已生成绑定评分合同与原始快照 SHA 的 `QualifiedAnchor`
- 所有关键结论可追溯到 evidence ID
- 硬闸门、条件性风险和未知项已分开
- 完整经济模型使用同一决策币种
- 数据边界、置信度、下一步、负责人和复盘日期明确
- 外部副作用保持未执行，或有明确授权与执行记录
