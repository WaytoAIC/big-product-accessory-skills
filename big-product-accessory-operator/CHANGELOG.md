# Changelog

## 3.1.0 - 2026-07-31

- 对齐领星真实完整报告：从 ZIP/CSV 假设改为 provider-native GZIP JSON，采用 DNS 固定、TLS 校验、流式落盘、双层 SHA、GZIP CRC 与硬大小上限，不再把数百 MB 响应或数 GB 逻辑 JSON整体载入内存。
- 将领星 `data_start_time` 更正为 Amazon 周的周日起始日，周期固定周日至周六，并按结束日所在 ISO 周生成 week key；请求、provider 响应、payload 规格与 sidecar 四向绑定。
- 雷达新增数百万搜索词流式扫描与有界候选证据保留，完整计数但不物化全量矩阵；review shortlist 从全体有界通道候选中保证最多 6 个正向、4 个反向，再纳入最多 30 个机器候选。
- 拆分 1 GiB provider GZIP、8 GiB 流式逻辑 JSON 与 128 MiB legacy ZIP 内存上限；压缩比 200 倍在流中早停，staging 异常统一清理，provider 与 radar 归档均使用 `0700/0600` 和原子 no-clobber 发布。
- 实盘后收紧未知实体提案：ABA 高排名、标题子串、普通数字或营养素/耗材/内容名不能冒充型号；只有合理品牌/平台前缀的型号信号或明确兼容上下文可形成正式候选，只有精确主商品标题但没有型号边界时仍停留在 `DISCOVERY_ONLY`。

## 3.0.1 - 2026-07-31

- 对齐领星线上与官方示例：Token 成功码同时接受精确 JSON 整数 `200` 和精确字符串 `"200"`，其余可强制转换值继续失败关闭。
- 首次识别领星 `data_start_time` 的周日约束；该版随后由 v3.1.0 根据真实 payload 更正为周日起始、周六结束。

## 3.0.0 - 2026-07-30

- 新增 Amazon US 官方 ABA CSV/XLSX 周度雷达、不可变快照与历史状态。
- 新增领星 ERP OpenAPI 自动拉取适配器；人工官方导出保留为 fallback，二者共享 ABA 观察身份。
- 新增直接锚点/反向兼容双通道、30→10→人工 1–3 的候选流程。
- 将机器 Top 10 shortlist 与独立人工 1–3 深挖选择拆开，并贯穿 `run_id` 与选择 SHA。
- 新增独立 `AnchorIdentityResolution`，允许机器 `PROPOSED` 候选在绑定官方规格/兼容证据、型号树和全部消缺项后晋级。
- 新增四层对象、installed base、市场类型、阶段互斥与官方规格 `verified_at`。
- 将历史 HTML 候选固化为非评分 Golden Fixture，并加入泛类目负向用例。
- 把人工文件内周期或领星不可变 metadata sidecar 与 `--week` 双向绑定，隔离同 SHA 跨周复用；修复 stand/dock/cage 配件意图及 Xbox、Canon、Sony Golden 型号解析。
- 评分输入和结果绑定 `run_id`、市场、日期、锚点/型号树上下文，并按内容签名拒绝历史 HTML 的说明性权重、指数、NIQ 2025、未来趋势百分比与三组说明性数组。
- 允许未知型号以空树 heuristic 提案进入评审，并要求任何官方身份纠错逐字段绑定原值、新值、原因和 E2+ 证据；补齐独立代际数字、Top3 主商品标题和反向兼容短语的自然发现召回。
- 配件竞品只接受 Amazon US 详情页 ASIN，角色证据必须精确绑定同一 ASIN。
- 新增可重放且绑定型号树 SHA 的评分、独立人工证据复核、原始 ABA 文件回读校验、人工选择子集门槛、带 ASIN 知情状态的 QualifiedAnchor 构建器、受锚点身份约束的具体路由名、固定 Amazon ABA 来源、带竞品角色证据的结构化配件机会批次及事务式下游选品系统 opportunity-only 本地 dry-run handoff。
- 下游选品系统投影固定 `consumer_registration_status=NOT_REGISTERED`；同锚点按 `opportunity_id` 保留不同配件机会，不写产品主表或任何外部系统。

## 2.0.0 - 2026-07-17

- 新增与具体数据源解耦的 `big-product-accessory-operator` 主控入口。
- 将流程重构为 Stage 0 接单 + Stage 1-6 六个执行闸门。
- 新增 E0-E4 证据契约、独立来源去重、时效和冲突处理。
- 拆分大单品、配件生态与 SKU 执行准备度三张可复算评分卡。
- 固定 `ADVANCE / PILOT / HOLD / NO_GO / SCALE` 决策枚举。
- 新增兼容矩阵、完整单位经济、真实设备原型测试与监控回灌契约。
- 新增严格包校验、评分脚本、测试和事务式安装流程。
