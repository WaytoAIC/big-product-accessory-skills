# 能力优先的工具路由与统一降级

本文件规定 agent 如何选择数据工具。原则是先定义所需能力，再从当前实际可用工具中路由；工具品牌不是流程阶段，工具不可用也不是市场失败。

## 1. 每次 run 先做能力探测

在采集证据前建立 capability ledger：

```text
capability_id
required_for_stage
candidate_tool
availability          # AVAILABLE / DEGRADED / UNAVAILABLE / NOT_CHECKED
auth_status
marketplace_coverage
time_coverage
supported_operations
checked_at
error_code
fallback
```

必须核对当前暴露的工具名称、参数 schema、授权、站点和时间范围。不得根据旧文档猜测工具存在，也不得虚构 `ops_*`、`ads_*` 或类似通配调用。

## 2. 能力族

| 能力 | 要回答的问题 | 最低可交付证据 |
| --- | --- | --- |
| 身份与规格 | 产品、型号、代际、尺寸、地区版是什么 | 可追溯型号/规格与例外项 |
| Amazon 需求 | 用户是否搜索、点击和购买 | 关键词、商品池、趋势或销量估算，含站点和窗口 |
| 配件生态 | 是否有独立配件形态和第三方市场 | 配件词、竞品、交易或生态结构 |
| VOC | 哪些用户在何种场景反复遇到什么问题 | 可定位原声、样本和主题编码 |
| 趋势 | 需求是稳定、季节性还是短热点 | 同口径时间序列，不冒充绝对量 |
| 流量与竞争 | 自然/广告结构、头部集中和进入门槛如何 | 可解释的流量/竞争数据 |
| 供应链 | 最终规格是否可做、成本/MOQ/交期如何 | 对应规格的报价、样品或生产证据 |
| 合规/IP/责任 | 能否合法、安全地开发与表达 | 当前市场的权威要求和必要验证 |
| 单位经济 | 完整成本和现金风险是否可接受 | `economics.md` 要求的完整输入 |
| 实测 | 真实设备上的兼容、体验、质量是否通过 | 样品版本、测试条件和原始记录 |
| 监控 | 与 seed 相比发生了什么 | 可重放查询、delta 和决策记录 |

## 3. 各阶段路由

### Stage 1：候选生成与身份/兼容边界解析

优先能力组合：

1. `DISCOVER` 的底层发现事实固定为 Amazon US 官方 ABA 周报。已配置并授权时首选领星 ERP OpenAPI 自动拉取；否则使用人工官方 CSV/XLSX fallback，并按 `aba-weekly-radar.md` 导入。这是热门记录候选发现源，不是全量搜索日志。
2. 官方制造商规格、型号页或可信产品文档，用于身份和代际边界。
3. Amazon US 或目标 marketplace 的商品与搜索数据，用于确认用户心智。
4. Sorftime / SellerSprite 类商品搜索能力，只用于补充已被本周 ABA 观察到的锚点商品池和配件形态；不得绕过当前 ABA 观察单独生成周度候选。
5. 趋势能力用于排除只有瞬时热度的候选。

工具示例不是强制绑定：Sorftime 可经当前可用的 Sorftime CLI/MCP/skill；SellerSprite 只能调用本轮实际暴露且 schema 已确认的接口。

`origin_system` 与 `provider_adapter` 必须分开。领星只负责传输，不能把事实来源改写成领星；官方 ABA 记录无论由手工 CSV、XLSX 或工具转述，观察键都相同，适配器不同不构成独立证据。领星适配器的凭证、安全下载和响应码规则见 `lingxing-aba-adapter.md`。

### Stage 2：锚点成立

需要：身份规格 + Amazon 需求 + 趋势/生命周期。官方规格优先决定型号事实；第三方数据可以估计需求，但不能覆盖官方兼容声明。通过后必须物化可追溯 `QualifiedAnchor`，绑定当前评分合同 SHA、型号树和原始快照 SHA；没有该 artifact 不进入 Stage 3。

### Stage 3：配件生态

需要：配件关键词/商品池 + 第三方竞争 + VOC。可组合：

- SellerSprite/Sorftime 的商品、关键词、评论与趋势能力
- Amazon 结果、评论和 Q&A
- Reddit 等社区的只读检索
- SIF 的流量/关键词诊断能力（有明确 ASIN 后）

若 SellerSprite 与 Sorftime 都来自相同 Amazon 底层快照，按 `evidence-contract.md` 视为同一独立来源。

### Stage 4：SKU 假设

需要：VOC 场景 + 竞品结构 + 兼容边界。Reddit 或评论只负责说明痛点，不负责证明销量；Amazon 需求只负责说明市场，不负责证明结构方案可行。

### Stage 5：商业可行性

需要：最终规格询价 + 真实设备原型/实测 + Amazon 费用与售价 + 当前合规/IP 信息 + 完整经济模型。

- 1688 相似货源只能发现供应形态，不能单独批准 SKU。
- `inquiry-1688` 或任何联系供应商的工具有外部副作用，必须取得明确授权。
- 合规、平台政策、费用和法律风险具有时效性，优先使用当前官方/权威来源；不确定时 `HOLD`。
- 原型必须在目标真实设备、当前规格和代表性场景中测试，图片或供应商口头保证不替代。

### Stage 6：交接与监控

可路由到 Listing、广告、供应链、监控等专用 skill，但默认只生成输入包或配置草案。创建监控、发布内容、发送消息、投放、询价或下单前再次检查授权。

## 4. 工具选择优先级

对于一个 claim，按以下顺序选择：

1. 与 claim 最直接且权威的来源
2. marketplace、对象和时间窗口匹配
3. 方法透明、可导出原始记录
4. 更新鲜、样本覆盖更高
5. 成本和延迟更低

例：型号尺寸优先官方规格/实测，不优先博客；平台费用优先官方费用表；用户痛点优先原始评论/社区原声；供应价优先最终规格正式报价。

## 5. 统一降级协议

### 5.1 故障分类

| 状态 | 示例 | 处理 |
| --- | --- | --- |
| `UNAVAILABLE` | 工具未安装、未暴露 | 记录能力缺口，尝试等价来源 |
| `AUTH_FAILED` | token/授权失败 | 不反复猜凭证；记录后降级 |
| `UNSUPPORTED` | 接口不支持站点、字段或时间范围 | 缩小 claim 或换工具 |
| `QUOTA_LIMITED` | 配额或速率限制 | 保存已得数据，选择最小补采或替代来源 |
| `PARTIAL` | 缺字段、截断、部分变体 | 标记覆盖范围，不外推到全市场 |
| `STALE` | 数据超过 freshness 上限 | 仅作历史背景，关键决策补当前证据 |
| `CONFLICT` | 来源口径冲突 | 按证据契约建立 conflict group |

### 5.2 降级步骤

1. 保存失败工具、错误类型、时间、marketplace 和未完成 claim。
2. 在同一能力族内选择替代来源，而不是随意换问题。
3. 重新评估 evidence level、coverage 和 freshness。
4. 若评分合同要求仍满足，继续并在数据边界声明降级。
5. 若关键 claim 无法达到最低证据等级，相关 rating=`null`，决策=`HOLD`。
6. 不得伪造失败工具的“可能结果”，也不得把失败记为 0 分或 `NO_GO`。

统一数据边界表述示例：

```text
Sorftime capability: UNAVAILABLE（授权失败，checked_at=...）
Fallback: 目标 marketplace 的 Amazon 数据 + SellerSprite 当前可用字段
Impact: 商品/关键词基本盘可验证；Sorftime 专属历史字段未参与
Decision effect: ecosystem coverage 由实际证据重算，未达合同下限则 HOLD
```

## 6. 只读与外部副作用边界

默认允许：

- 查询、读取、计算和生成用户请求范围内的本地报告/配置草案
- 对公开或已授权数据做只读分析
- 生成待确认的供应商问题、监控配置、Listing brief

默认不允许执行：

- 给供应商、客户、团队或社群发消息
- 创建/修改外部监控、日历、任务、广告和 Listing
- 下单、付款、采购样品、上传文件或发布内容
- 修改远端数据库、表格、知识库或仪表盘
- 调用下游选品系统机会池或产品主表的写入参数

需要外部动作时，输出 `external_action_status=NOT_AUTHORIZED` 和准确的待授权动作。用户明确批准后，只执行批准范围，并记录 `authorized_by`、`authorized_at`、输入、结果和可回滚性。

`build_opportunity_handoff.py` 是本地投影器，不是外部执行器。它没有网络、凭证或 `--write` 模式；生成 `candidates.json` 也不代表机会已进入下游选品系统。

## 7. 监控工具的特殊约束

- 一次性 VOC 检索与建立长期 monitor 是不同动作；前者不自动创建后者。
- monitor 必须从 `monitoring-loop.md` 的 seed 开始，不能只有关键词列表。
- daily/weekly/monthly 输出应引用同一 opportunity/sku/evidence ID 体系。
- 工具故障连续出现时先报告数据缺口；不得把“无数据”解释为“无变化”。

## 8. 完成检查

- [ ] 所需能力已列出，不是先列工具再找用途
- [ ] 工具名称和参数来自本轮实际 schema
- [ ] 同底层数据已用 `independence_key` 去重
- [ ] 每个关键工具失败都有 fallback 与决策影响
- [ ] capability ledger 与 data boundary 已进入最终输出
- [ ] 外部副作用未执行，或有明确授权记录
