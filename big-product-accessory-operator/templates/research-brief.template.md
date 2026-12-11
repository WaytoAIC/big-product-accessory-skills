# 大单品配件研究任务书

## 任务元数据

| 字段 | 值 |
| --- | --- |
| task_id | `{{task_id}}` |
| opportunity_id | `{{opportunity_id}}` |
| hero_product | `{{hero_product}}` |
| marketplace | `{{marketplace}}` |
| currency | `{{currency}}` |
| as_of | `{{as_of}}` |
| timezone | `{{timezone}}` |
| external_action_status | `NOT_AUTHORIZED` |
| owner | `{{owner}}` |
| review_date | `{{review_date}}` |

> `currency` 必填。所有事实必须登记到 evidence ledger；未取得证据的内容只能标为假设或待验证，不能补数。

## 1. 研究问题与边界

| 项目 | 内容 |
| --- | --- |
| 核心决策问题 |  |
| 用户/场景 |  |
| 大单品边界 | 品牌 / 平台 / 代际 / 型号 / 尺寸 / 年款 / 区域 / 版本 |
| 配件范围 |  |
| 排除范围 |  |
| 时间窗口 |  |
| 已知数据边界 |  |

## 2. 初始假设

| opportunity_id | hypothesis_id | hypothesis_statement | linked_sku_id | current_level | evidence_ids | next_validation |
| --- | --- | --- | --- | --- | --- | --- |
| `{{opportunity_id}}` |  |  |  | E0 |  |  |

证据等级仅使用：`E0` 不可追溯假设、`E1` 可追溯弱线索、`E2` 对象/市场/时间/口径清楚的直接可靠来源、`E3` 两个及以上独立来源相互印证、`E4` 当前规格下可复核的一手执行/经营验证。

## 3. 必答研究模块

| 模块 | 必答问题 | 运行时合同要求 | evidence_ids |
| --- | --- | --- | --- |
| 大单品成立性 | 用户是否按具体产品/型号搜索；生命周期和存量用户是否足够；社群是否真实存在 | 运行时读取 `cards.anchor` 每维的 `allowed_evidence_types / min_evidence_level` 与 card coverage/score gate |  |
| 配件生态 | 官方与第三方分别提供什么；价格、销量、评论、集中度和空白是什么 | 运行时读取 `cards.ecosystem` 全部维度与适用的 gate definitions；不得用商品池代替 VOC/开放度要求 |  |
| VOC/JTBD | 谁在什么场景遇到什么问题；是否有购买或替换意图 | 读取 `cards.ecosystem.repeated_unmet_need` 与适用的 SKU 痛点维度；可定位原声、独立性和样本信息仍按证据契约记录 |  |
| 兼容边界 | 哪些代际、型号、尺寸、年款、区域、软硬件版本兼容 | 读取 `cards.sku.compatibility_control`、执行闸门和兼容风险 gate definition；未实测必须明确 |  |
| 供应与经济 | 能否打样；MOQ、交期、完整单位经济和现金需求如何 | 读取 `cards.sku.supply_quality / unit_economics`、执行闸门与经济 gate definition；完整口径按 `economics.md` |  |
| 风险 | IP、认证、安全、产品责任、售后、原厂进入风险 | 读取当前 scope 全部 `gate_definitions` 与 `cards.sku.risk_readiness`；高责任方向不得仅靠推断 |  |
| 上线与监控 | 用什么小批量实验验证，什么信号触发推进或停损 | 读取执行闸门、`monitoring-loop.md` 和用户约束；不在任务书中另造阈值 |  |

## 4. 大单品与生态扫描

| 维度 | claim_type | 观察 | evidence_ids | limitations | confidence |
| --- | --- | --- | --- | --- | --- |
| 产品/型号搜索心智 |  |  |  |  |  |
| 生命周期与存量用户 |  |  |  |  |  |
| 用户社群与使用频率 |  |  |  |  |  |
| 官方配件覆盖/空白 |  |  |  |  |  |
| 第三方生态开放度 |  |  |  |  |  |
| 大单品价格与配件付费锚点 |  |  |  |  |  |
| 换代、停产、召回或版本风险 |  |  |  |  |  |

## 5. 候选 SKU 假设

| opportunity_id | hypothesis_id | sku_id | user_and_scenario | problem_to_solve | proposed_value | current_level | evidence_ids | hard_gate_status | next_validation |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `{{opportunity_id}}` |  |  |  |  |  | E0 |  |  |  |

## 6. 决策规则

最终 `decision` 只能使用：`ADVANCE`、`PILOT`、`HOLD`、`NO_GO`、`SCALE`。

| decision | 适用条件 |
| --- | --- |
| ADVANCE | 大单品与配件生态证据足够，进入下一验证阶段；仍未授权量产 |
| PILOT | 专指小批量市场试销；必须有 E4 执行证据，且真实设备原型、兼容、单位经济和风险复核全部通过 |
| HOLD | 关键证据不足、冲突或等待外部条件，不继续扩大投入 |
| NO_GO | 有足够直接证据确认硬闸门失败、经济不成立或需求被证伪；“查不到”不算失败 |
| SCALE | 当前规格的真实试销/经营 E4 证据支持扩大投入，并由授权责任人人工确认 |

## 7. 交付清单

- [ ] evidence ledger 已登记全部事实、推断和原始引用
- [ ] compatibility matrix 已定义并标明实测状态
- [ ] unit economics 已填写 currency 和完整成本
- [ ] 每个假设、证据和 SKU 均通过 ID 关联
- [ ] 冲突证据、未知项和数据边界已显式列出
- [ ] 下一验证动作包含 owner、review_date、验收条件和停损条件
