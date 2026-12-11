# 大单品配件机会报告

## 报告元数据

| 字段 | 值 |
| --- | --- |
| task_id | `{{task_id}}` |
| run_id | `UNKNOWN: generate a unique run ID` |
| contract_version | 3.0.0 |
| opportunity_id | `{{opportunity_id}}` |
| hypothesis_id | null |
| sku_id | null |
| hero_product | `{{hero_product}}` |
| mode | `DISCOVER` |
| decision_scope | `anchor` |
| generated_at | `UNKNOWN: set ISO 8601 timestamp` |
| marketplace | `{{marketplace}}` |
| currency | `{{currency}}` |
| as_of | `{{as_of}}` |
| timezone | `{{timezone}}` |
| language | `zh-CN` |
| operator | `UNKNOWN: record operator` |
| scoring_contract_version | `3.0.0` |
| external_action_status | NOT_AUTHORIZED |
| data_boundary | 见第 2 节 |
| owner | `{{owner}}` |
| review_date | `{{review_date}}` |

## 1. 决策摘要

| object_type | object_id | decision | decision_zh | score | coverage | confidence | evidence_level_floor | hard_gate_status | decision_rationale | top_evidence_ids | top_risks | next_validation | owner | due_at | review_at |
| --- | --- | --- | --- | ---: | ---: | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| anchor | `{{opportunity_id}}` | HOLD | 暂缓补证 | null | 0 | LOW | E0 | NOT_APPLICABLE | UNKNOWN: 尚未完成证据采集 | `[]` | UNKNOWN: 尚未完成风险复核 | 完成 Stage 1 身份和兼容边界验证 | `{{owner}}` | null | `{{review_date}}` |

`decision` 只能使用：`ADVANCE`、`PILOT`、`HOLD`、`NO_GO`、`SCALE`。

## 2. 数据边界与证据覆盖

| 项目 | 内容 |
| --- | --- |
| 本次覆盖的数据源 |  |
| 未覆盖/失败的数据源 |  |
| 时间窗口 |  |
| 市场与区域限制 |  |
| 关键未知项 |  |
| 冲突证据 |  |

### 2.1 `DISCOVER` 候选表

`DISCOVER` 必须填写 3–5 个候选；其他 mode 不适用时明确写 `NOT_APPLICABLE`，不得用空表伪装已完成候选生成。

| opportunity_id | anchor_product | normalized_identity | compatibility_scope | marketplace | evidence_ids | initial_risks | decision | next_validation |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `{{opportunity_id}}` | `{{hero_product}}` | UNKNOWN: 解析型号/代际/版本 | UNKNOWN: 定义可验证兼容边界 | `{{marketplace}}` | `[]` | UNKNOWN: 待预检 | HOLD | 完成 Stage 1 身份与兼容边界解析 |

| evidence_level | 定义 | 本次 evidence_ids | 是否足以支撑当前决策 |
| --- | --- | --- | --- |
| E0 | 假设、灵感或未验证观察 |  |  |
| E1 | 单一可追溯信号 |  |  |
| E2 | 对象、市场、时间和口径清楚的直接可靠来源 |  |  |
| E3 | 两个及以上独立来源相互印证，且对象、口径与时间范围可比较 |  |  |
| E4 | 当前规格下可复核的执行/经营证据；试销前必须覆盖真实设备原型、兼容、单位经济和风险复核 |  |  |

## 3. 可复算评分视图

权重、阈值和维度证据门槛必须在运行时从当前 scoring contract 注入；本报告不复制或硬编码数值规则。

| card_id | score | coverage | confidence | market_gate_result | scoring_contract_version | as_of | evidence_level_floor |
| --- | ---: | ---: | --- | --- | --- | --- | --- |
| anchor |  |  |  |  |  | `{{as_of}}` |  |
| ecosystem |  |  |  |  |  | `{{as_of}}` |  |
| sku |  |  |  |  |  | `{{as_of}}` |  |

| card_id | dimension_id | rating | weight | evidence_level | evidence_ids | rationale | limitations |
| --- | --- | ---: | ---: | --- | --- | --- | --- |
|  |  |  |  |  |  |  |  |

## 4. 大单品成立性

| 维度 | claim_type | 结论 | evidence_ids | limitations | confidence |
| --- | --- | --- | --- | --- | --- |
| 具体产品/型号搜索心智 |  |  |  |  |  |
| 生命周期与存量用户 |  |  |  |  |  |
| 用户基数、社群与使用频率 |  |  |  |  |  |
| 官方配件覆盖/空白 |  |  |  |  |  |
| 第三方生态开放度 |  |  |  |  |  |
| 换代、停产、召回和区域风险 |  |  |  |  |  |

## 5. 配件生态与需求

| 查询/实体 | source_family | 时间窗口 | sample_size | 事实 | 推断 | evidence_ids | limitations | confidence |
| --- | --- | --- | ---: | --- | --- | --- | --- | --- |
|  |  |  |  |  |  |  |  |  |

## 6. 假设与 SKU 决策

| opportunity_id | hypothesis_id | sku_id | problem_and_scenario | evidence_level | evidence_ids | compatibility_status | economics_status | hard_gate_status | decision | next_validation |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `{{opportunity_id}}` |  |  |  | E0 |  |  |  |  | HOLD |  |

## 7. 兼容性摘要

| sku_id | 品牌/平台/代际/型号 | 尺寸/年款/区域/版本 | 实测设备 | test_status | 关键公差 | 失败模式 | evidence_ids |
| --- | --- | --- | --- | --- | --- | --- | --- |
|  |  |  |  |  |  |  |  |

## 8. 单位经济摘要

| sku_id | scenario | decision_currency | selling_price | realized_revenue_per_unit | landed_cost_per_unit | variable_sales_cost_per_unit | expected_ad_spend_per_unit | expected_return_and_service_reserve | contribution_profit_per_unit | contribution_margin | fixed_launch_cost | operating_profit_per_unit | operating_margin | first_batch_cash_commitment | cash_at_risk | break_even_units | evidence_ids | unknown_costs |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
|  | BASE | `{{currency}}` |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |  |

## 9. 风险与闸门

| gate_id | gate_class | status | evidence_ids | rationale | required_mitigation | owner | due_at |
| --- | --- | --- | --- | --- | --- | --- | --- |
|  | HARD_VETO / CONDITIONAL_HOLD | UNKNOWN |  |  |  | `{{owner}}` | `{{review_date}}` |

## 10. 原型、试销与监控

| sku_id | 下一阶段 | 验证指标 | 验收阈值 | stop_loss_trigger | owner | review_date |
| --- | --- | --- | --- | --- | --- | --- |
|  |  |  |  |  | `{{owner}}` | `{{review_date}}` |

## 11. 下一步任务包

| action_id | object_id | action_type | description | required_evidence_level | input_evidence_ids | owner | due_at | success_criterion | stop_criterion | external_side_effect | authorization_status | output_artifact |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
|  | `{{opportunity_id}}` |  |  |  |  | `{{owner}}` | `{{review_date}}` |  |  | false | NOT_AUTHORIZED |  |
