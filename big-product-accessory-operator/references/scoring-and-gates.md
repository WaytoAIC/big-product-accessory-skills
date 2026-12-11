# 评分与闸门

本文件定义如何执行评分和风险闸门。任何维度、权重、分值锚点、最低证据等级、最低分、最低覆盖率和决策策略，均以 `../contracts/scoring.json` 为唯一权威。文档不得复制一份“方便阅读”的数值表。

## 1. 启动前校验

每次 run 在评分前必须：

1. 读取 `../contracts/scoring.json`。
2. 记录 `contract_version`；当前执行器必须支持该版本。
3. 校验 `scale`、`evidence_levels`、`cards.anchor`、`cards.ecosystem`、`cards.sku` 和 `decision_policy` 存在。
4. 校验每张卡的维度权重之和等于其 `total_weight`。
5. 校验维度的 `min_evidence_level` 存在于证据等级表。
6. 校验每张卡定义 `market_gate.advance_at`、`market_gate.min_coverage`、`market_gate.no_go_below`；SKU 还必须定义 `pilot_at` 与 `pilot_min_coverage`。

任何校验失败均停止评分，输出 `HOLD` 与错误路径；不得回忆旧权重、采用本文示例值或自行补齐 JSON。

## 2. 三张评分卡的职责

| card | 使用阶段 | 只回答的问题 | 不回答的问题 |
| --- | --- | --- | --- |
| `cards.anchor` | Stage 2 | 锚点产品是否具备清晰边界、持续心智与足够基础 | 某个配件是否盈利 |
| `cards.ecosystem` | Stage 3 | 是否存在可验证且第三方可进入的配件生态 | 某个 SKU 是否可打样 |
| `cards.sku` | Stage 5 | 一个明确 SKU 假设是否值得进入受控 pilot | 是否已有真实经营数据可放量 |

三张卡分别保留结果，禁止相加、平均或压缩成一个“总机会分”。同一证据可以支持不同层级的 claim，但必须说明映射，不能在同一张卡内重复计分。

v3 的锚点卡必须覆盖 `identity / demand / lifecycle / accessory_propensity`。`AMAZON_NATIVE` 可由官方 ABA 需求证明用户基础；`EXTERNAL` 锚点的 demand 必须含 `installed_base`。配件倾向不能由售价或品牌知名度推断。

## 3. 维度评分方法

### 3.1 评分输入

每个维度保存：

```text
dimension_id
rating             # 使用 scoring.json 的 scale；缺失必须为 null
weight             # 运行时从 scoring.json 读取
evidence_ids
evidence_level
rationale
limitations
```

只有当证据等级达到该维度的 `min_evidence_level` 时才允许填写 rating。还必须执行 `scoring.json.claim_type_policies`：`FACT` 继续接受证据类型、时效与可追溯性校验，`INFERENCE` 最高按 E1，`HYPOTHESIS` 最高按 E0 且不能进入评分覆盖。不满足时 rating 为 `null`，即使执行者“感觉应该不错”。

上述是完整审计记录的字段名。投影到评分器的严格输入时，`dimension_id` 成为 `cards.<card>.dimensions` 下的对象键，`rating -> value`、`evidence_ids -> evidence_refs`；`weight` 由评分合同注入，不进入输入 JSON。`rationale` 与 `limitations` 保留在报告中，需传入评分器的简要说明可合并到 `notes`。完整投影规则见 `output-contract.md`。

一条 canonical evidence 只支持一个 `claim_id`，同一 evidence ID 不得在同一张卡的多个维度重复计分。rating 4 所需 E3 必须由同一 `claim_id` 下至少两条合格的独立 E2/E4 记录合成；单条记录自标 E3 不生效。被当前 scope 引用的 `UNRESOLVED` 冲突证据会把相关 gate 降为 `UNKNOWN`，并使决策最高为 `HOLD`。

官方 ABA 观察还受阶段约束：`ANCHOR_ONLY` 只能覆盖 anchor，`ECOSYSTEM_ONLY` 只能覆盖 ecosystem，`DISCOVERY_ONLY` 永不覆盖分数或闸门。`market_evidence_eligible=false` 的 Seed/Fixture 即使自报高等级也按 E0 处理；`historical_method_html` 与 `seed_reference_fixture` 两种来源即使被误标为可评分，也必须报错并强制降为 E0。同一 `observation_id + claim_id` 只能出现一次。

### 3.2 计算

执行器必须读取 `score_semantics.formula`、`coverage_formula` 与 `round_digits`。当前合同语义为：

```text
covered_weight = sum(weight_i where rating_i is not null)
coverage = covered_weight / total_weight * 100
score = sum(rating_i / scale.max * weight_i) / covered_weight * 100
```

若 `covered_weight = 0`，score 为 `null`、coverage 为 0、决策为 `HOLD`。分数与覆盖率均为 0–100；舍入位数从合同读取。

### 3.3 市场闸门

`anchor` 与 `ecosystem` 的市场闸门按以下顺序执行：

```text
if coverage < market_gate.min_coverage: HOLD
else if score < market_gate.no_go_below: NO_GO
else if score < market_gate.advance_at: HOLD
else: ADVANCE
```

`sku` 先执行同样的 `min_coverage / no_go_below / advance_at` 市场分层；市场通过但执行验证未完成时为 `ADVANCE`。只有同时满足 `pilot_at`、`pilot_min_coverage`、全部 execution gates 的 E4 要求和风险闸门，才可 `PILOT`。具体字段和值永远从合同读取。

高分不能抵消低覆盖率，覆盖率也不能抵消低分。硬否决与条件暂缓仍先于本段市场闸门。

## 4. 风险闸门先于评分决策

风险记录统一使用：

```text
gate_id
gate_class          # HARD_VETO / CONDITIONAL_HOLD
status              # PASS / FAIL / UNKNOWN / NOT_APPLICABLE
evidence_ids
rationale
required_mitigation
owner
due_at
```

具体 gate ID、适用 scope、证据类型、最低等级、N/A 规则和 PASS/FAIL/UNKNOWN 口径只从 `scoring.json.decision_policy.gate_definitions` 读取；每条定义的 `gate_class` 直接使用 `HARD_VETO` 或 `CONDITIONAL_HOLD`，不另维护 code 列表或映射表。

投影到评分器输入时，完整风险记录的 `gate_id -> code`、`evidence_ids -> evidence_refs`，`status` 原样保留；`gate_class` 仍由对应 gate definition 校验，`rationale / required_mitigation / owner / due_at` 留在报告中，可将必要摘要写入输入的 `notes`。

### 4.1 `HARD_VETO`

表示当前范围不可接受，例如无法合法/安全执行的 IP、合规、责任或兼容问题。处理规则：

- `FAIL` 且证据达到合同要求：`NO_GO`。
- `UNKNOWN`：`HOLD`，先补权威证据。
- 只有改变产品范围、兼容声明、设计或授权条件后才可新建/重开 run；不得给原假设“扣几分后继续”。

### 4.2 `CONDITIONAL_HOLD`

表示风险可能通过验证或设计动作关闭，例如材料测试、兼容实测、供应商文件、责任方案或样品结构验证。

- 未关闭：最高 `HOLD`。
- 关闭后：记录关闭证据与日期，再进入评分。
- 条件关闭不等于自动通过市场闸门。

### 4.3 非阻断风险

季节性、SKU 膨胀、售后解释成本和竞争加剧等不会单独阻止阶段推进的事项，保存到决策摘要的 `top_risks`、动作表或监控计划，不作为当前评分输入的第三类 gate。只有未来评分合同、schema 和执行器同时增加新 gate class 后，才能将这类记录放入 `gates`。

## 5. 决策优先级

按以下顺序决策，禁止跳步：

1. `HARD_VETO=FAIL` → `NO_GO`
2. 任一适用 `HARD_VETO=UNKNOWN` → `HOLD`
3. 任一未关闭 `CONDITIONAL_HOLD` → `HOLD`
4. 评分合同不可用、证据等级不足或 coverage 不达标 → `HOLD`
5. coverage 达标但 `score < no_go_below` → `NO_GO`；位于 `no_go_below` 与 `advance_at` 之间 → `HOLD`
6. `anchor` / `ecosystem` 通过 → `ADVANCE`
7. `sku` 达到 `advance_at/min_coverage`，但未同时达到 pilot 分数、pilot coverage 或 E4 execution gates → `ADVANCE`
8. `sku` 达到 `pilot_at/pilot_min_coverage`，合同要求的执行维度达到 E4，且真实设备原型、兼容、单位经济与风险复核完成 → `PILOT`
9. `SCALE` 仅能在 Stage 6 月度决策中基于真实 pilot 数据人工确认；遵守 `never_auto`

若合同中的 `decision_policy` 比上述语义更严格，以合同为准。

## 6. 置信度与评分分离

评分描述机会表现，置信度描述对评分的把握。报告必须同时给：

- `score`：按评分卡计算
- `coverage`：被有效评分的权重百分比（0–100）
- `confidence`：`LOW` / `MEDIUM` / `HIGH`，依据证据独立性、时效和冲突情况
- `evidence_level_floor`：关键 claim 中的最低等级

不得因为结论“看起来合理”提升 confidence；也不得因工具不可用把机会 score 直接压成 0。

建议语义：

| confidence | 执行语义 |
| --- | --- |
| `LOW` | 单一来源、过期、代理指标为主或有未解冲突 |
| `MEDIUM` | 关键 claim 已直接验证，但仍有部分独立性或实测缺口 |
| `HIGH` | 多源直接、当前、口径一致，并覆盖对应阶段的实测/经营要求 |

## 7. 评分审计记录

每次评分保存：

- `run_id`、`card_id`、`scoring_contract_version`
- 原始维度 rating，不只保存总分
- 每维 evidence IDs、等级、理由和限制
- score、coverage、confidence
- gate 结果与覆盖决策的原因
- `calculated_at`、`as_of`
- 与上一次评分的 delta 及导致变化的 evidence IDs

合同版本、marketplace、兼容簇或核心产品规格变化时必须重算，不能直接沿用旧总分。

## 8. 常见错误

- 用 `null` 当 0，制造虚假淘汰
- 只报总分，不报 coverage 和证据
- 多个工具复述同一 Amazon 数据却当作多个独立来源
- 先根据结论倒填 rating
- 通过总分绕过合规、IP、安全或兼容硬闸门
- 把 Stage 2/3 的 `ADVANCE` 写成“建议立项”
- 仅凭研究评分输出 `SCALE`
- 在 Markdown 中手写与 JSON 不同的权重、阈值或维度要求
