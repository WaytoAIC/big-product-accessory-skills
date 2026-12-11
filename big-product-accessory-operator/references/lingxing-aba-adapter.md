# 领星 ERP ABA 周报适配器

这个适配器把领星 ERP OpenAPI 作为 Amazon ABA 周报的传输层。底层事实仍是 Amazon Brand Analytics Search Terms，固定使用：

```text
origin_system=amazon_brand_analytics_search_terms
provider_adapter=lingxing_erp_openapi
```

领星与人工下载若转述同一周、同一标准化搜索词，必须共享
`amazon_aba:{marketplace}:{period_end}:{normalized_keyword}`，不能算成两份独立市场证据。

## 官方接口

- Host：`https://openapi.lingxing.com`
- Token：`POST /api/auth-server/oauth/access-token`
  - `multipart/form-data`
  - 字段为 `appId`、`appSecret`
  - 顶层 `code` 只接受 JSON 整数 `200` 或精确字符串 `"200"`；字段表标为整数，但官方成功示例及线上响应使用字符串
- ABA 周报：`POST /pb/openapi/newad/abaReport`
  - Header：`X-API-VERSION: 2`
  - JSON body：`country`、`data_start_time`
  - `data_start_time` 必须填写 Amazon 周的周日起始日，且只支持最近 45 天
  - 公共 query：`access_token`、`app_key`、`timestamp`、`sign`
  - 返回：`data.url`、`data_start_time`、`report_period=WEEK`、`country`
  - 只有顶层 JSON 整数 `code=0` 才视为成功

线上完整 US 报告由 `data.url` 交付为 provider-native GZIP JSON，而不是 ZIP 内 CSV/XLSX。逻辑 payload 是 Amazon SP-API `GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT`，数组为 `dataByDepartmentAndSearchTerm`；同一搜索词的 Top 点击商品按 `clickShareRank` 分行。适配器以 magic number 识别 GZIP，完整流式校验 CRC、逻辑大小、报告类型、站点和周日至周六周期，不落盘解压后的数 GB JSON。

官方参考：

- [领星 OpenAPI 文档入口](https://apidoc.lingxing.com/)
- [ABA 搜索词报告－按周维度](https://apidoc.lingxing.com/#/docs/newAd/reportDownload/abaReport)
- [OpenAPI 接入指南](https://apidoc.lingxing.com/#/docs/Guidance/newInstructions)
- [API 信息与 IP 白名单](https://apidoc.lingxing.com/#/docs/Guidance/AppID)
- [获取 access token](https://apidoc.lingxing.com/#/docs/Authorization/GetToken)

## 签名

签名输入包含全部业务参数以及 `access_token`、`app_key`、`timestamp`。参数名按 ASCII 升序，拼接成：

```text
key1=value1&key2=value2&...
```

空字符串不参与，`null` 以 JSON 的 `null` 参与；字典和列表使用 key 排序、无空格的紧凑 JSON。随后：

1. 对拼接文本做 MD5，输出大写十六进制；
2. 以 UTF-8 AppId 为 key，做 AES/ECB/PKCS7（16 字节块，等价于文档所述 PKCS5 用法）；
3. Base64 编码作为 `sign`。

`LINGXING_APP_ID` 必须编码为合法 AES key 长度（16、24 或 32 字节）。

## 凭证和网络边界

凭证只能来自：

```bash
export LINGXING_APP_ID='<from-secret-store>'
export LINGXING_APP_SECRET='<from-secret-store>'
```

不得把值写进命令参数、仓库、日志或 metadata。脚本不持久化 access token；HTTP
成功但缺少正确业务成功码时也会 fail closed，而且错误消息不回显远端 `message`、
响应正文或 `data`。AppId/AppSecret 代表企业级 OpenAPI 访问能力，不是单店铺临时令牌；生产运行前必须按最小权限保管，并在领星后台配置调用权限和出口 IP 白名单。

所有请求与下载必须使用 HTTPS 443，TLS context 必须开启证书与主机名校验；脚本拒绝重定向，并拒绝 localhost、IP 私网地址及解析到非公网地址的目标。一次 DNS 解析中验证通过的公网 IP 会被固定到实际 socket 连接，TLS SNI 与证书校验仍使用原始域名，禁止在预检与连接之间再次解析，以关闭 DNS rebinding 窗口。provider-native GZIP 强制使用流式 transport 按块落盘，压缩响应硬上限 1 GiB、逻辑 JSON 硬上限 8 GiB、压缩比硬上限 200；压缩比在解压循环中早停，且必须读到 EOF 并通过 GZIP CRC。旧 ZIP/CSV/XLSX 只作为兼容路径，压缩包与解压文件均固定在 128 MiB 内存硬限内，并继续执行成员数量、结构、路径与符号链接检查。

## 使用

只下载并不可变归档：

```bash
python3 scripts/fetch_lingxing_aba.py \
  --country US \
  --data-start-time 2026-07-19 \
  --archive-dir runs/aba-provider
```

同时进入 ABA 周度雷达：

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

只有确认拿到该官方报告的完整可导出内容时才加 `--full-export-declared`。它只表示该报告的完整导出，不表示 Amazon 全部搜索事件。

归档目录会保存：

- 原始 provider-native `.json.gz`；
- SHA-256、周期、站点和脱敏下载地址 metadata。

metadata 不包含 AppId、AppSecret、access token 或下载 URL path/query。相同 GZIP
按 SHA-256 复用原始文件；每次拉取保留独立的脱敏检索事件 metadata，不覆盖既有事件。
归档目录固定为 `0700`，GZIP、radar raw 与 metadata 固定为 `0600`；复用已有同内容
artifact 时也会重新收紧权限。发布使用同文件系统临时文件和原子 no-clobber
硬链接；并发目标若已经存在，只允许 SHA-256 完全一致的幂等复用，禁止检查后覆盖。
脚本以 1 MiB 分块下载并同步计算 SHA，压缩文件硬上限 1 GiB、逻辑 JSON 硬上限 8 GiB；不会把完整响应或解压内容载入内存。它重新核对 radar input 的实际字节 SHA 与 metadata，要求内存 metadata 与不可变 sidecar 完全一致，并向 radar 传入
`provider_adapter=lingxing_erp_openapi`、周日起始日、周六结束日、week key、周期日历和 metadata SHA。缺任一绑定或安装的 radar 版本不支持该契约时，只输出明确的未执行状态，不伪造已导入状态。

此路由只形成候选与机会，不批准或触发采购、询盘、打样、Listing、投放或放量。
