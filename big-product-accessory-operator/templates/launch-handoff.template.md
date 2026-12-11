# 配件 SKU 试销 / 上线交接单

## 交接元数据

| 字段 | 值 |
| --- | --- |
| opportunity_id | `{{opportunity_id}}` |
| hypothesis_id |  |
| sku_id |  |
| hero_product | `{{hero_product}}` |
| marketplace | `{{marketplace}}` |
| currency | `{{currency}}` |
| as_of | `{{as_of}}` |
| external_action_status | `NOT_AUTHORIZED` |
| owner | `{{owner}}` |
| review_date | `{{review_date}}` |

## 1. 试销决策与外部动作授权

| decision | 受控试销范围 | 批量/预算上限 | 关键 evidence_ids | 未解决项 | external_action | authorization_status |
| --- | --- | --- | --- | --- | --- | --- |
| HOLD |  |  |  |  | 采购 / 发布 Listing / 投放 / 创建监控 | NOT_AUTHORIZED |

允许的 `decision`：`ADVANCE`、`PILOT`、`HOLD`、`NO_GO`、`SCALE`。`PILOT` 只说明受控试销决策门槛已通过，不自动授权采购、发布 Listing、投放、创建监控或发送消息；每个外部动作必须单独记录 `authorization_status`。未经 `PILOT` 或 `SCALE` 不得扩大采购或投放。

## 2. 最终产品定义

| 项目 | 批准规格 | evidence_ids |
| --- | --- | --- |
| 品牌/平台/代际/型号 |  |  |
| 尺寸/年款/区域/版本 |  |  |
| 真实设备适配结果 |  |  |
| 关键尺寸与公差 |  |  |
| 材质、结构和工艺 |  |  |
| 套装/BOM |  |  |
| 包装与说明书 |  |  |
| 明确不兼容/禁用场景 |  |  |

## 3. 原型与失败样本处置

| prototype_id | sample_size | passed_samples | failed_samples | 主要失败模式 | 纠正/隔离动作 | retest evidence_ids |
| --- | ---: | ---: | ---: | --- | --- | --- |
|  |  |  |  |  |  |  |

## 4. 单位经济与现金约束

| sku_id | decision_currency | realized_revenue_per_unit | contribution_margin | operating_margin | first_batch_cash_commitment | cash_at_risk | break_even_units | 预算上限 | evidence_ids | unknown_costs |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
|  | `{{currency}}` |  |  |  |  |  |  |  |  |  |

必须回链 unit economics；不得遗漏折扣、采购、包装、头程、关税、FBA、佣金、广告、退货准备、模具、样品、质检、内容和认证成本。

## 5. 风险与声明复核

| risk_id | 风险类型 | status | evidence_id | 批准人/来源 | Listing/包装限制 | 监控项 |
| --- | --- | --- | --- | --- | --- | --- |
|  | IP / 兼容声明 / 认证 / 材料 / 安全 / 产品责任 / 售后 |  |  |  |  |  |

## 6. Listing 与内容交接

| 模块 | 要点 | evidence_ids | 禁止表述/边界 |
| --- | --- | --- | --- |
| 标题 |  |  |  |
| 五点 |  |  |  |
| 兼容图/尺寸表 |  |  |  |
| 主图与场景图 |  |  |  |
| A+ |  |  |  |
| FAQ/Rufus |  |  |  |
| 包装/安装/清洁说明 |  |  |  |

## 7. 试销设计

| 项目 | 设定 |
| --- | --- |
| pilot units / duration |  |
| 目标用户与场景 |  |
| 核心假设 hypothesis_id |  |
| 成功指标与阈值 |  |
| 必采退货/客服原因 |  |
| 证据回写路径 | evidence ledger / compatibility matrix / unit economics / decision log |

## 8. 停损与升级规则

| trigger_id | metric_or_event | threshold | window | decision_on_trigger | action | owner | review_date |
| --- | --- | --- | --- | --- | --- | --- | --- |
|  |  |  |  | HOLD |  | `{{owner}}` | `{{review_date}}` |

`decision_on_trigger` 只能使用统一决策枚举。兼容性事故、安全风险、合规/IP 红灯应优先触发 `HOLD` 或 `NO_GO`。

## 9. 交接清单

- [ ] opportunity_id / hypothesis_id / evidence_id / sku_id 已在全部交付物中对齐
- [ ] 真实设备适配、尺寸公差和失败样本已记录
- [ ] 风险复核与兼容声明已批准
- [ ] 完整单位经济和 currency 已确认
- [ ] 采购批量、预算上限和停损阈值已批准
- [ ] 监控计划默认关闭，启用时已指定 owner 和 review_date
- [ ] 试销结果将回写 evidence ledger 并重新作出统一 decision
