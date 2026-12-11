# Amazon US ABA 周度大单品雷达

本流程把“官方 ABA 事实”与“传输适配器”分开。已配置并授权时，领星 ERP OpenAPI 自动拉取 Amazon US Brand Analytics Search Terms 周报；接口不可用或未配置时，人工官方 `.csv/.xlsx` 导出是 fallback。两条路径之后的导入、历史积累、实体解析、通道判断和候选排序完全共用。

“完整导出”只表示本次官方报告界面允许导出的全部行，不代表 Amazon 全部搜索事件。Search Terms 报告本身仍是热门搜索记录集合。不得把未出现的词解释为零需求。

## 1. 固定管线

```text
领星自动拉取 / 人工官方导出
→ 官方周报
→ 原文件归档与 SHA-256
→ 表头识别、字段标准化
→ 搜索词意图 + Top3 点击商品角色
→ 直接锚点 / 反向兼容发现
→ 品牌、系列、型号、代际、地区解析
→ 跨周聚合
→ 最多 30 个机器候选
→ 最多 10 个评审候选
→ 人工选择 1–3 个深挖
```

发现机器规则的唯一来源是 `../contracts/aba-discovery.json`；领星取数规则的唯一来源是 `../contracts/lingxing-aba-adapter.json`；Schema 为 `../schemas/aba-snapshot.schema.json` 和 `../schemas/anchor-candidates.schema.json`。

## 2. 快照纪律

每个导入必须保存：

- 原文件的不可变副本及 SHA-256
- marketplace、报告周期和导出时间
- 原始表头、规范化表头和表头指纹
- 原始行数、标准化行数
- 当前适配器的完整导出声明
- `origin_system=amazon_brand_analytics_search_terms`
- 实际读取方式 `provider_adapter`

状态含义：

| 状态 | 处理 |
| --- | --- |
| `ACCEPTED` | 可进入本周雷达 |
| `IDEMPOTENT_REPLAY` | 同周同 SHA，复用既有快照，不重复计数 |
| `CONFLICT` | 同周不同 SHA，分别保留，不覆盖，等待人工选定 |
| `QUARANTINED` | 行数低于此前四个已接受周中位数的 70%，或结构异常；不参与雷达 |
| `MISSING_SNAPSHOT` | 周报缺失；只登记缺周，不补造行 |

不足四个历史周时，不执行 70% 隔离，只增加 `INSUFFICIENT_COMPLETENESS_BASELINE` 质量标志。

## 3. 最低字段与表头识别

最低字段：

```text
search_term
search_frequency_rank
report_period
```

其中 `search_term` 与 `search_frequency_rank` 必须可从人工 CSV/XLSX 表头识别。`--week` 只声明本次期望周，不能单独充当周期证据：人工导出必须在表格列或表头前 metadata 行提供可解析的 ISO 周、日期或完整日期范围；领星接口的 `data_start_time` 必须填写 Amazon 周的周日起始日（仅支持最近 45 天），provider-native GZIP JSON 的 `reportSpecification` 必须同时证明周日起始日、周六结束日、`WEEK` 和 US marketplace。该周期按结束日归属 ISO week key，再以不可变 metadata sidecar 绑定请求、provider 响应、payload 规格和 metadata SHA。两种来源都必须与 `--week` 完全一致；只有 `WEEK` 而没有日期的 cadence 值会失败关闭。相同 raw SHA 若出现在不同周会被隔离，不能形成伪造的 3/4 周重复信号。脚本不从文件名或修改时间猜报告周期。

增强字段：

```text
clicked_asin_1..3
clicked_title_1..3
click_share_1..3
conversion_share_1..3
```

表头别名由合同维护。缺少最低字段必须失败关闭；Top3 增强字段缺失只降低角色判断能力，不得补造。

## 4. 唯一观察和阶段分配

同一官方记录的标准键：

```text
amazon_aba:{marketplace}:{period_end}:{normalized_keyword}
```

CSV、XLSX、MCP 或第三方工具若只是转述同一记录，必须共享这个 `observation_id` 和 `independence_key`。

当一条 `ANCHOR_ONLY` 观察投影进锚点评分时，不允许自由改写事实字段。`source` 固定为 `Amazon Brand Analytics Search Terms`，`source_family` 固定为 `Amazon market data`；`observed_at/time_window_end` 等于周报结束日，`marketplace` 等于快照站点，`entity_or_query` 等于标准化搜索词，`citation/locator` 等于观察 ID，`claim` 使用规范化搜索词、真实搜索频率排名和周报结束日生成。构建器会逐字段与快照重算结果比对；重新跑评分或更新人工复核 SHA 不能让伪造 claim 通过。

每条观察只能分配一次：

| 观察 | 通道 | 阶段 |
| --- | --- | --- |
| 明确主产品精确词或系列词，Top3 也是主商品 | `DIRECT_ANCHOR` | `ANCHOR_ONLY` |
| compatible、accessory、replacement、repair 等词，或 Top3 均为配件 | `REVERSE_COMPATIBILITY` | `ECOSYSTEM_ONLY` |
| 泛词、多个锚点、身份歧义、词面与 Top3 角色冲突 | 无正式通道 | `DISCOVERY_ONLY` |

Top3 点击商品角色优先于词面。例如 `tesla model 3` 的 Top3 若均为配件，就按反向通道；Top3 角色混合则标 `CHANNEL_CONFLICT`，不强行分配。

## 5. 实体与兼容边界

实体解析必须保留品牌、系列、型号、代际、尺寸/容量、年款、地区和必要 trim。以下是回归规则，不是当前市场结论：

- Tesla Model 3 与 Model Y 分开。
- PS5 与 Xbox Series X 分开；PS5 继续拆 Original/Slim/Pro、Disc/Digital。
- Sony Alpha 未落到具体机身或明确 E-mount 平台时不能通过身份闸门。
- Canon EOS R 必须消歧为具体机身或 EOS R/RF 系统。
- Ninja AF400 必须核对区域 SKU、容量和双篮尺寸；US 型号不匹配时 `HOLD`。
- iPhone、Stanley Quencher、PS5 必须暴露变体兼容缺口。
- RV 必须解析制造商、系列、年款、floorplan/chassis；`RV accessories` 是泛词。

固定样例位于 `../fixtures/aba-anchor-seeds.json`。全部为 `SEED_ONLY + E0 + market_evidence_eligible=false`，只能测试解析和观察是否自然命中，不能加排名、覆盖率或分数。

未知实体的启发式提案不能只凭 ABA 排名或“关键词出现在商品标题中”成立。正式候选至少需要带合理品牌/平台前缀的型号信号（如字母数字型号、明确代际），或明确的兼容/替换上下文；关键词与主商品标题仅精确相等但没有型号边界时仍停留在 `DISCOVERY_ONLY`。纸巾、营养素、影视书名、通用打印机等泛品类或内容名即使排名很高，也不能被伪装成正式候选。

`model_tree.compatibility_dimensions` 必须在每一个已选 `IN_SCOPE` 型号节点自身及其祖先路径中都有节点类型或属性表达；未选中分支和 `OUT_OF_SCOPE` 兄弟节点不能替已选型号补齐容量、地区、代际或接口边界。

## 6. 跨周状态

状态序列：

```text
SEED_ONLY
→ ABA_OBSERVED
→ ENTITY_RESOLVED
→ REPEAT_OBSERVED
→ VALIDATION_READY
```

首周解析成功即可输出并标 `NEW`。最近四个报告周至少自然出现三周才升级 `REPEAT_OBSERVED`。缺周和冲突周不算出现；同周重复导出只算一次。`not_observed_in_report` 只说明本周热门记录集合未观察到，不表示需求为零。

`anchor-candidates.json` 的 `source_snapshots` 和 `recurrence.matched_week_keys` 保存四周历史计算脉络，但每个候选的 `observation_refs` 只允许引用本次已接受快照。历史复现是候选状态元数据，不冒充本次评分已逐周回读的原始证据；QualifiedAnchor 评分只消费当前快照中重新校验过的正式观察。

## 7. 候选限制

- 最多 30 个机器候选。
- 最多 10 个评审候选。
- 目标 6 个 `DIRECT_ANCHOR`、4 个 `REVERSE_COMPATIBILITY`。
- 候选不足就留空，不用泛词或弱候选补位。
- Fixture 命中没有排名加成。
- 搜索排名只在已通过型号身份信号的候选之间排序，不把泛词补进名额。
- 人工从评审候选中选择 1–3 个进入身份/生命周期/生态深挖。

## 8. CLI

### 8.1 首选：领星自动拉取并进入雷达

凭证只能在进程环境中提供，且领星后台必须已配置接口权限与出口 IP 白名单。不要把凭证放进命令、仓库、日志或运行 artifact。

```bash
python3 scripts/fetch_lingxing_aba.py \
  --country US \
  --data-start-time 2026-07-19 \
  --archive-dir runs/aba-provider \
  --run-radar \
  --week 2026-W30 \
  --run-id RUN-ABA-US-2026-W30-001 \
  --radar-output-dir runs/aba/2026-W30 \
  --history-dir runs/aba \
  --full-export-declared
```

该路径固定写入 `provider_adapter=lingxing_erp_openapi`。Token、签名、GZIP 大文件安全限制和脱敏归档见 `lingxing-aba-adapter.md`。

### 8.2 Fallback：人工官方导出

```bash
python3 scripts/aba_weekly_radar.py radar \
  --input path/to/report.csv \
  --week 2026-W31 \
  --marketplace US \
  --output-dir runs/aba/2026-W31 \
  --history-dir runs/aba \
  --run-id RUN-ABA-US-2026-W31-001 \
  --provider-adapter manual_official_export \
  --full-export-declared

python3 scripts/aba_weekly_radar.py mark-missing \
  --history-dir runs/aba \
  --marketplace US \
  --week 2026-W31 \
  --output runs/aba/missing-weeks.csv

python3 scripts/aba_weekly_radar.py resolve \
  --text "case compatible with Stanley Quencher 40 oz" \
  --title "Protective Boot for Stanley Quencher" \
  --marketplace US \
  --week 2026-W31
```

`ingest` 使用与 `radar` 相同的参数，只完成归档和标准化，不生成候选。`resolve` 只检查单条文本的实体与通道解析，不处理同周校验和冲突；`CONFLICT` 必须由人工在独立审计流程中选定有效快照，脚本不会自动覆盖或合并。

两条取数路径不能被当成两个市场来源。相同站点、周期和标准化搜索词始终共享：

```text
amazon_aba:{marketplace}:{period_end}:{normalized_keyword}
```

`run_id` 必须由 Stage 0 为每次执行显式生成，脚本不会按“站点＋周”自动复用。`anchor-candidates.json.review_batch.shortlist` 是机器 Top 10，不是人工选择。人工只能通过独立 `human-anchor-selection.json` 确认 1–3 个候选；该文件必须绑定候选批次路径、SHA、`run_id`、确认人和确认时间。机器候选的型号树只是待验证提案；未知型号可以带空树进入评审，但不能据此通过身份闸门。选中后必须生成 `anchor-identity-resolution.json`，绑定同一候选批次，逐项清除兼容缺口，并把完整型号树引用到实际采用的 E2+ 官方规格/兼容证据。若官方解析修正 heuristic 的品牌、系列、型号、平台、实体类型或市场类型，`proposal_corrections[]` 必须逐字段保存原值、新值、原因和证据；已确认实体仍禁止偷换。实际进入锚点评分与闸门的每条 E2+ 证据还必须通过独立 `human-anchor-evidence-review.json` 复核。`build_qualified_anchor.py` 会同时校验 shortlist、选择、身份解析、证据复核、标准化快照和原始 ABA 文件。

运行产物放在 skill 包之外的 `runs/`，避免把历史数据当成安装内容。原文件、manifest、标准化行、候选 JSON 和评审 CSV 应保持可追溯。
