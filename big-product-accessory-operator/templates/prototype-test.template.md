# 配件原型与真实设备测试记录

## 测试元数据

| 字段 | 值 |
| --- | --- |
| opportunity_id | `{{opportunity_id}}` |
| hypothesis_id |  |
| sku_id |  |
| hero_product | `{{hero_product}}` |
| marketplace | `{{marketplace}}` |
| as_of | `{{as_of}}` |
| owner | `{{owner}}` |
| review_date | `{{review_date}}` |

## 1. 原型与验收范围

| 项目 | 内容 |
| --- | --- |
| prototype_id / revision |  |
| supplier / batch |  |
| sample_size |  |
| 材质与工艺 |  |
| 关键尺寸与公差要求 |  |
| 预期兼容范围 |  |
| 排除范围 |  |
| 使用场景 |  |
| 验收标准 |  |

## 2. 真实设备清单

| test_device_id | 品牌 | 平台 | 代际 | 型号 | 尺寸 | 年款 | 区域 | 产品/硬件/固件版本 | 实物来源 | evidence_id |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
|  |  |  |  |  |  |  |  |  |  |  |

> 未使用真实设备时必须写明 `NOT_TESTED`，不得用渲染图、供应商口头承诺或相近型号替代实测结论。

## 3. 尺寸与公差

| sample_id | test_device_id | 测量点 | 目标值 mm | 允许公差 mm | 实测值 mm | 测量工具/方法 | result | evidence_id |
| --- | --- | --- | ---: | ---: | ---: | --- | --- | --- |
|  |  |  |  |  |  |  |  |  |

## 4. 测试用例

| test_case_id | sample_id | test_device_id | 测试类型 | 条件/循环次数 | 验收标准 | 实际结果 | result | evidence_id |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
|  |  |  | 物理适配 / 安装拆卸 / 功能 / 耐久 / 安全 / 清洁 / 包装运输 / 用户体验 |  |  |  |  |  |

## 5. 失败样本与根因

| sample_id | test_case_id | failure_mode | 发生条件 | 严重度 | 根因假设 | evidence_id | 纠正动作 | retest_required | retest_result |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
|  |  |  |  |  |  |  |  |  |  |

失败样本必须保留照片/视频/测量或测试日志的 `evidence_id`；不得只报告通过率而省略失败模式。

## 6. 风险复核

| risk_id | 风险类型 | 复核问题 | 当前状态 | evidence_id | 复核人/来源 | 缓解措施 | 剩余风险 |
| --- | --- | --- | --- | --- | --- | --- | --- |
|  | IP / 兼容声明 / 认证 / 材料 / 食品接触 / 儿童 / 带电 / 承重 / 产品责任 / 售后 |  |  |  |  |  |  |

## 7. 停损规则

| stop_loss_id | 指标/事件 | 阈值或触发条件 | 测量窗口 | 触发后的 decision | 负责人 |
| --- | --- | --- | --- | --- | --- |
|  |  |  |  | HOLD | `{{owner}}` |

触发后的 `decision` 只能使用 `HOLD` 或 `NO_GO`。

## 8. 测试结论

| opportunity_id | hypothesis_id | sku_id | passed_samples / total_samples | 关键 evidence_ids | 未解决问题 | decision | next_validation | review_date |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `{{opportunity_id}}` |  |  |  |  |  | HOLD |  | `{{review_date}}` |

本测试记录的 `decision` 只允许 `ADVANCE`、`HOLD`、`NO_GO`。样品通过最多代表进入下一闸门；只有真实设备原型、兼容、单位经济和风险复核四项均达到 E4，才可在试销交接中决定 `PILOT`。本模板不得决定 `SCALE`。
