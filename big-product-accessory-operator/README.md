# Big Product Accessory Operator

`big-product-accessory-operator` 是“大单品配件选品”v3 的中立主控 skill。它以 Amazon US 官方 ABA 周报驱动候选发现：领星 ERP OpenAPI 是已配置时的首选传输适配器，人工官方 CSV/XLSX 是 fallback。两条路径共用同一个 Amazon ABA 观察身份，再用统一证据、实体、评分和交接契约形成具体配件机会。

## v3 解决了什么

- CSV/XLSX 不可变归档、SHA 幂等、同周冲突、缺周和 70% 行数隔离。
- 领星 provider-native GZIP JSON 安全流式下载、脱敏元数据和自动衔接雷达；凭证只从环境变量读取。
- 搜索词与 Top3 点击角色驱动的直接锚点/反向兼容双通道发现。
- `SeedReference → AnchorCandidate → QualifiedAnchor → AccessoryOpportunity` 四层对象。
- 品牌、系列、型号、代际、年款、尺寸、地区与车型/RV installed base 边界。
- 最多 30 个机器候选、10 个评审候选，人工选择 1–3 个深挖。
- Stage 3 结构化配件机会，以及人工确认后的下游选品系统本地 dry-run 交接。
- v2 三卡、硬闸门、原型、经济性、试销和监控能力继续保留。

## 目录

```text
big-product-accessory-operator/
├── SKILL.md
├── README.md
├── CHANGELOG.md
├── contracts/
├── fixtures/
├── references/
├── schemas/
├── scripts/
└── templates/
```

`SKILL.md` 只负责控制面；规则分别放在 `references/`；评分和占位符的机器真相源放在 `contracts/`；报告、台账、原型与监控交接复用 `templates/`。

经济性使用两张配套表：`unit-economics.template.csv` 保存逐行原币/汇率/决策币种审计链，`unit-economics-summary.template.csv` 保存 LOW/BASE/HIGH 场景的可复算聚合结果。

## 校验

包内严格校验（源码与安装副本均可运行）：

```bash
python3 scripts/validate_skill.py --root . --strict
```

完整回归测试只在源码仓运行：

```bash
python3 ../scripts/run_tests.py
```

## 评分

复制 `templates/opportunity-input.template.json`，填入证据和各维评分后运行：

```bash
python3 scripts/score_opportunity.py opportunity.json --format human
```

评分脚本不会自动给 `SCALE`。市场证据通过但原型、兼容、单位经济或风险复核未完成时，最高只能得到 `ADVANCE`。

## ABA 自动取数、周度雷达与下游选品系统草稿

```bash
python3 scripts/fetch_lingxing_aba.py --help
python3 scripts/aba_weekly_radar.py --help
python3 scripts/build_qualified_anchor.py --help
python3 scripts/build_opportunity_handoff.py --help
```

首选自动链路示例：

```bash
python3 scripts/fetch_lingxing_aba.py \
  --country US \
  --data-start-time 2026-07-19 \
  --archive-dir runs/aba-provider \
  --run-radar \
  --week 2026-W30 \
  --run-id RUN-ABA-US-2026-W30-001 \
  --radar-output-dir runs/2026-W30 \
  --history-dir runs/history
```

运行前只在进程环境中提供 `LINGXING_APP_ID` 和 `LINGXING_APP_SECRET`，并在领星后台配置调用权限及出口 IP 白名单；不得把值写入仓库或命令参数。详细规则见 `references/lingxing-aba-adapter.md`。

人工 fallback 的 CSV/XLSX 必须在周期列或表头前 metadata 行携带具体周/日期；`--week` 不能单独证明文件属于该周。领星接口的 `data_start_time` 是 Amazon 周的周日起始日（例如 `2026-W30` 请求 `2026-07-19`，实际周期为 `2026-07-19..2026-07-25`，仅支持最近 45 天）。自动链路流式保存 provider-native GZIP JSON、完整校验 GZIP/报告规格并用不可变 metadata sidecar 与 SHA 绑定；雷达扫描完整搜索词集合，但只保留形成机器候选所需的有界证据，不把数 GB JSON 或数百万观察整体载入内存。同一 raw SHA 跨周复用会被隔离。

机器 Top 10 只是评审 shortlist。人工须先复制 `templates/human-anchor-selection.template.json`，确认 1–3 个候选并绑定候选批次 SHA。随后用 `templates/anchor-identity-resolution.template.json` 保存基于官方型号树/规格证据的完整解析，逐项清除机器候选的 `missing_fields`；未知型号的 heuristic 候选可以先带空树，正式解析若修正机器拆出的品牌/系列/型号等字段，必须在 `proposal_corrections[]` 逐项记录原值、新值、原因和证据。完成与该型号树 SHA 绑定的 anchor 评分后，再复制 `templates/human-anchor-evidence-review.template.json`，逐条复核实际采用的 E2+ 证据并绑定评分输入 SHA，最后用机器构建器物化 Stage 3 的硬入口：

```bash
python3 scripts/build_qualified_anchor.py \
  --anchor-candidates runs/2026-W30/anchor-candidates.json \
  --candidate-id anchor-example-model \
  --aba-snapshot runs/2026-W30/snapshot.json \
  --human-selection runs/2026-W30/human-anchor-selection.json \
  --identity-resolution runs/2026-W30/anchor-identity-resolution.json \
  --evidence-review runs/2026-W30/human-anchor-evidence-review.json \
  --anchor-score-input runs/2026-W30/anchor-score-input.json \
  --anchor-score-result runs/2026-W30/anchor-score-result.json \
  --output runs/2026-W30/qualified-anchor.json
```

这些脚本都只写本地 artifact。下游选品系统生成器没有 `--write` 模式；只有绑定有效 `QualifiedAnchor`、通过生态闸门并经人工确认的具体配件机会才能投影。manifest 固定为 `consumer_registration_status=NOT_REGISTERED`，表示它尚未注册到下游选品系统当前产品主表合同。

## 安装

请从项目根目录运行原子安装器：

```bash
./install.sh --dry-run
./install.sh
```

安装器会先校验源包，只复制 manifest 白名单文件，在同级 staging 中验证后再切换；失败会回滚旧版。重复升级仍必须从本源码仓根目录运行安装器；已安装副本不包含安装器，不支持原地自覆盖安装。

## 边界

该 skill 产出研究与运营决策支持，不构成法律、专利、商标、认证、税务或安全批准。涉及高责任方向时，必须由目标市场对应的专业审查和真实样品测试放行。
