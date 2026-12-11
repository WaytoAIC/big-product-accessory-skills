# 监控闭环：Seed → Daily Delta → Weekly Synthesis → Monthly Decision

监控不是重复跑一份全量报告。它必须有不可变 seed、可追溯 delta、周期综合和明确的月度决策。默认只生成本地监控配置与报告，不自动创建外部任务、发送通知或修改业务系统。

## 1. 监控对象

每个 monitor 绑定：

```text
monitor_id
opportunity_id
hypothesis_id
sku_id
marketplace
compatibility_scope
scoring_contract_version
seed_id
schedule               # cadence、时区与手动/定时开关
query_manifest
metric_manifest
alert_policy
external_action_status
```

兼容簇、marketplace 或 SKU 最终规格发生实质变化时，新建 seed。不能把两个不同版本的数据串成同一趋势。

`monitoring-plan.template.yaml` 是本主控的内部 seed/delta/decision 契约；两个 adapter 模板则是可交给下游 skill 的原生配置：`reddit-monitor-adapter.template.yaml` 对齐 `reddit-market-monitor` 的 task config，`competitor-monitor-adapter.template.yaml` 对齐 `amazon-competitor-monitor` 的 `multi-asin` task schema。二者默认均关闭，`integration_metadata` 只承载本主控的 ID、证据投影和授权边界，下游监控不得据此自行作出本主控 decision。

## 2. Seed：建立可复现基线

Seed 是只追加、不覆盖的基线快照。至少包含：

- run record 与稳定 ID
- 锚点身份、兼容簇、例外项和规格版本
- 所有适用评分卡的维度 rating、score、coverage、confidence
- 风险闸门、条件性风险和证据台账
- 完整经济模型及 LOW/BASE/HIGH 场景
- capability ledger 与降级状态
- 查询清单：工具、marketplace、关键词/ASIN、过滤器、窗口、排序和样本规则
- 指标清单：定义、单位、方向、原始值、允许误差和来源
- 当前 decision、理由、下一次复盘时间
- pilot 的预算、数量、周期、成功/停止标准（如适用）

Seed 中的研究估算与真实经营指标必须分开。缺失值写 `null`，不得为了让 delta 看起来完整而填 0。

## 3. Daily Delta：只记录变化

Daily run 对比最近有效快照和 seed，输出新增、变化、消失与数据质量事件。

### 3.1 必须记录

```text
delta_id
monitor_id
observed_at
previous_snapshot_id
seed_id
changed_metrics
new_evidence_ids
resolved_evidence_ids
new_conflicts
capability_changes
data_quality_status
decision_impact
```

### 3.2 处理规则

- 只报告超过配置阈值或改变 claim 的变化；阈值来自监控配置、评分合同或用户约束，不在本文硬编码。
- 区分 `NO_CHANGE`、`NO_DATA`、`PARTIAL_DATA` 和 `TOOL_FAILURE`。
- 同一评论、商品或文章重复抓取不得算新增信号。
- 临时排名、促销和单日异常只记为 delta，除非命中即时硬风险。
- daily 默认不自动升级或淘汰 decision；只有事先配置且证据可追溯的安全失效触发器可将当前对象失效保护为 `HOLD`，并同时标记 `URGENT_REVIEW`。政策下架、安全事件、授权风险或重大兼容失效之后的 `NO_GO`、恢复 `ADVANCE/PILOT` 或进入 `SCALE` 仍必须由闸门复核，不得由 daily 自动产生。
- 失败工具不得产生“市场无变化”结论。

## 4. Weekly Synthesis：解释一周信号

Weekly 汇总最近 7 个有效日历日；缺失日期必须列出。

### 4.1 综合内容

- 与 seed 和上周相比的关键 delta
- 新增 VOC 主题、重复频次、场景和反例
- 需求、竞争、价格、评价、供应链和风险变化
- 来源独立性去重后的 evidence level 变化
- capability/staleness/冲突状态
- 受影响的评分维度及建议重算范围
- 当前 decision 保持或进入复核的原因
- 下周最小补证动作

### 4.2 周度决策约束

- 周报可以把对象置为 `HOLD` 或建议 Stage 复核。
- 周报不能自动给 `SCALE`。
- 若新增证据推翻硬闸门前提，可建议 `NO_GO`，但必须完成对应证据等级与人工复核。
- VOC 主题热度不能单独替代 Amazon 需求或真实销量。

## 5. Monthly Decision：完整重算和拍板

月度复盘是正式决策节点。执行：

1. 更新 `as_of`，检查所有关键证据 freshness。
2. 重新运行能力探测并记录数据源变化。
3. 按当前 `../contracts/scoring.json` 重算适用的三张评分卡。
4. 重新运行全部适用硬否决与条件性风险。
5. 用当前报价或真实经营数据更新完整经济模型。
6. 对 pilot 复核真实成交、转化、广告、退货、不良、客服、库存和现金周转。
7. 比较 seed、上月与本月 score/coverage/decision delta。
8. 由授权责任人确认 `ADVANCE / PILOT / HOLD / NO_GO / SCALE`。
9. 记录下一周期的 seed 是否需要升版。

`SCALE` 必须有：当前规格的真实小批量市场试销、合同要求的 E4 证据、成功标准达成、风险仍关闭、单位经济与现金风险可接受，以及人工确认。不得由 monitor 或分数自动输出。

## 6. 状态转移

| 当前 | 可转移到 | 条件 |
| --- | --- | --- |
| `ADVANCE` | `ADVANCE` / `HOLD` / `NO_GO` / `PILOT` | `PILOT` 需完成真实设备原型、兼容、单位经济、风险复核并达到 E4 执行门槛 |
| `PILOT` | `PILOT` / `HOLD` / `NO_GO` / `SCALE` | `SCALE` 仅月度人工决策 |
| `HOLD` | `HOLD` / `ADVANCE` / `PILOT` / `NO_GO` | 原缺口有新证据解决；不能仅因时间经过而恢复 |
| `NO_GO` | `NO_GO` | 原对象保持关闭；若范围或前提实质变化，新建 hypothesis/run |
| `SCALE` | `SCALE` / `HOLD` / `NO_GO` | 风险、经济性、质量或需求恶化可降级 |

## 7. Pilot 监控最小指标

指标及阈值由 pilot 计划定义，至少覆盖：

- 真实售价、订单、转化与广告成本
- 兼容失败率、退货率、不良率和 replacement
- 用户反馈主题与严重度
- 单位贡献利润、现金占用和库存周转
- 售后解释量与责任事件
- 供应商交期、批次一致性与质检
- Listing 兼容声明、FAQ 和实际问题是否一致

没有分母的数量不能直接比较。例：“3 个退货”必须同时报告订单或交付数。

## 8. 告警与外部动作

即时告警候选包括：

- 安全、合规、IP 或平台政策风险
- 兼容边界被新代际/新规格推翻
- 单位经济由正转负或现金风险越界
- 退货/不良/责任事件触发 pilot 停止标准
- 关键数据源长期不可用导致决策失去覆盖

默认行为是生成 `URGENT_REVIEW` 本地记录，不自动发消息、暂停广告、下架、联系供应商或修改监控。外部动作须按 `tool-routing.md` 获取授权。

## 9. Artifact 关系

```text
seed.json
  ├── daily/YYYY-MM-DD.delta.json
  ├── weekly/YYYY-Www.synthesis.md
  └── monthly/YYYY-MM.decision.md
```

每个 artifact 引用上一有效 artifact、seed ID、评分合同版本和新增 evidence IDs。更正错误时追加 correction record，不静默覆盖历史。

## 10. 监控完成检查

- [ ] seed 可重放且不可变
- [ ] daily 区分无变化、无数据和工具失败
- [ ] weekly 对来源去重并解释信号，不只堆指标
- [ ] monthly 完整重算评分、闸门与经济性
- [ ] 决策转移有 evidence IDs 和责任人
- [ ] `SCALE` 有真实 pilot 实绩与人工确认
- [ ] 外部副作用默认未执行
