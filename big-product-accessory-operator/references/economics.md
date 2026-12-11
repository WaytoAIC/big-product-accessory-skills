# 经济性与完整成本口径

本文件定义 Stage 5 与月度决策使用的经济模型。具体分数、维度权重、门槛和用户默认目标由 `../contracts/scoring.json` 或本轮显式用户约束提供；本文只定义计算口径，避免“净利”“首批成本”各说各话。

## 1. 币种规则

每个 run 至少记录：

- `marketplace_currency`：销售市场币种
- `sourcing_currency`：供应商报价币种
- `decision_currency`：最终评分和决策币种
- `fx_rate_to_decision`、`fx_source`、`fx_as_of`

`unit-economics.template.csv` 是逐行费用台账，每一条金额同时保留 `amount_original / currency_original` 与 `amount_decision / decision_currency`，并记录汇率来源和日期；`unit-economics-summary.template.csv` 只保存按场景复算后的标准聚合值。汇率缺失、过期或方向不明时，经济性维度为 `null`，决策最高为 `HOLD`。

`fx_rate_to_decision` 的方向固定为“1 单位 `currency_original` 等于多少 `decision_currency`”，因此 `amount_decision = amount_original * fx_rate_to_decision`。逐行台账的 `record_type` 使用 `REVENUE / LANDED_COST / VARIABLE_COST / FIXED_COST / CASH_COMMITMENT`，`assumption_status` 使用 `EVIDENCED / QUOTED / HYPOTHESIS / UNKNOWN`。摘要值必须由逐行台账复算，不能手工写一套无法回链的数字。

不得把 `$9.99–39.99`、`¥1000` 和 `$1000` 写成无币种数字。税率、关税、平台费用和物流均按目标 marketplace 处理。

## 2. 单位完整成本

### 2.1 到仓成本 `landed_cost_per_unit`

```text
landed_cost_per_unit =
  ex_factory_unit_cost
  + unit_packaging
  + allocated_tooling_and_mold
  + allocated_sampling
  + allocated_compliance_and_testing
  + source_inspection
  + origin_inland_freight
  + international_freight
  + cargo_insurance
  + duty_and_tariff
  + customs_and_brokerage
  + destination_inbound
```

所有分摊项必须写分摊数量和依据。`EXW`、`FOB`、`DDP` 等贸易条款不同，不能把报价直接并排比较。

### 2.2 单位可变销售成本

至少检查：

- marketplace referral/closing fee
- FBA/履约费、入仓配置费和配送附加费
- 预计仓储与长期仓储
- 广告获客成本
- coupon、促销、折扣与 deal 费用
- 退款、退货运费、不可售/弃置和 replacement reserve
- 客服、保修和售后说明成本
- 支付、换汇和不可抵扣税费
- 套装缺件、质检不良和损耗 reserve

缺少适用费用时，不得宣称“净利率已验证”。

## 3. 收入与利润公式

```text
realized_revenue_per_unit =
  selling_price
  - expected_discount
  - expected_refund_revenue_loss
  - marketplace_collected_tax_not_retained

variable_sales_cost_per_unit =
  marketplace_fees
  + fulfillment_and_storage
  + expected_ad_spend_per_unit
  + expected_return_and_service_reserve
  + other_variable_cost

contribution_profit_per_unit =
  realized_revenue_per_unit
  - landed_cost_per_unit
  - variable_sales_cost_per_unit

contribution_margin =
  contribution_profit_per_unit / realized_revenue_per_unit

operating_profit_per_unit =
  contribution_profit_per_unit
  - allocated_fixed_launch_cost_per_unit

operating_margin =
  operating_profit_per_unit / realized_revenue_per_unit
```

报告必须说清使用 `contribution_margin` 还是 `operating_margin`。禁止只写“净利 > X%”而不列公式和费用状态。

`expected_return_and_service_reserve` 必须汇总预计退货运费、不可售/弃置、replacement、保修、客服和售后说明成本；逐行台账保留这些构成，摘要不得重复扣减。

## 4. 首批现金承诺

```text
first_batch_cash_commitment =
  sum(amount_decision
      where record_type = CASH_COMMITMENT
      and cash is due within the first-batch decision boundary)
```

首批现金承诺通常要检查供应商货款、物流/关税、未分摊的模具、样品/原型、测试/认证、质检、内容与 Listing 准备、启动促销/广告、3PL 以及预备金；每笔现金流在逐行台账中只记一次。若 `landed_cost_per_unit` 已包含某项分摊金额，不得再将 `order_quantity * landed_cost_per_unit` 与该项未分摊全额重复相加；必须通过独立 `CASH_COMMITMENT` 行按付款边界汇总。供应商货款不是首批总成本。报告还要列出付款节点、押金、账期、MOQ、可取消性和最坏情况下的库存损失。

## 5. 场景模型

至少计算 `LOW / BASE / HIGH` 三种场景，不能只报一个乐观值。

| 变量 | LOW | BASE | HIGH |
| --- | --- | --- | --- |
| 可实现售价 | 价格压缩 | 当前可支持值 | 有充分差异化时的上限 |
| 销量/转化 | 保守需求 | 中性 | 有证据的上行，不得拍脑袋 |
| 广告成本 | 较高 | 中性 | 仅在已有实绩时改善 |
| 退货/不良 | 较高 | 中性 | 仅在实测后改善 |
| 物流/关税 | 压力值 | 当前报价 | 已锁价或更优方案 |

对每个变量绑定 evidence ID。假设值标 `HYPOTHESIS`，不能与报价或实绩混排。

## 6. 关键派生指标

按适用性计算：

```text
break_even_units = fixed_launch_cost / contribution_profit_per_unit
break_even_revenue = break_even_units * realized_revenue_per_unit
inventory_months = order_quantity / expected_monthly_units
cash_at_risk = non_recoverable_upfront_cost + worst_case_unsold_inventory_loss
max_affordable_ad_spend_per_order =
  realized_revenue_per_unit
  - all_non_ad_variable_cost
  - target_profit_per_unit
```

若 `contribution_profit_per_unit <= 0`，break-even 不存在；不得用更大销量掩盖单件亏损。

## 7. 报价与供应链证据

每份报价至少记录：

- supplier identity 与 `independence_key`
- 报价日期、有效期、币种和贸易条款
- MOQ、阶梯价、样品费、模具费、付款条件
- 材料、尺寸/公差、包装、质检和交期
- 量产价是否基于最终规格
- 认证/测试由谁承担，文件是否对应当前材料与工厂

同一工厂的不同店铺不算独立报价。单一口头报价最多是初步证据；高责任 SKU 需要与实物、文件和测试对应。

## 8. 决策约束

- 缺少决策币种或汇率 → `HOLD`
- 关键成本仍为无依据假设 → 经济性 rating 为 `null`，通常 `HOLD`
- LOW 场景暴露不可接受现金风险 → 按评分合同和用户风险上限处理，不能只展示 BASE
- `PILOT` 专指已通过真实设备原型、兼容和风险复核后的小批量市场试销，且单位经济证据达到评分合同要求的 E4；样品/原型阶段仍为 `ADVANCE`
- `SCALE` 使用真实成交价、广告、退货、不良、物流和现金周转数据重算；研究估算不能代替
- 用户明确的利润或预算约束优先于默认值，但不能降低法律、合规和安全要求

## 9. 经济性输出字段

```text
marketplace_currency
sourcing_currency
decision_currency
fx_rate_to_decision / fx_as_of / fx_source
selling_price
realized_revenue_per_unit
landed_cost_per_unit
variable_sales_cost_per_unit
expected_ad_spend_per_unit
expected_return_and_service_reserve
contribution_profit_per_unit
contribution_margin
fixed_launch_cost
operating_profit_per_unit
operating_margin
first_batch_cash_commitment
cash_at_risk
break_even_units
scenario
evidence_ids
unknown_costs
```

任何空值必须附原因和补证动作，不能留空白单元格。
