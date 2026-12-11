## 🚀 Way to AIC | 通往 AI 电商之路
---
### 🌐 官网 Website
- https://waytoaic.com
- https://www.waytoaic.com
---

### 👥 社群招募 Community
`Way to AIC 社群招募 | WaytoAIC.com`

<p align="center">
  <img src="https://github.com/user-attachments/assets/d9f8bbf4-2056-4780-975d-86c885b52bab" width="70%">
</p>

---

### 📣 公众号 WeChat Official Account
`维正 WaytoAIC`

<p align="center">
  <img src="https://github.com/user-attachments/assets/71c71a5c-e68a-4f30-9afb-f2b056619991" width="300">
</p>

---

### 🧠 知识星球 Xiaozhixing
`AI电商之路 WaytoAIC`

<p align="center">
  <img src="https://github.com/user-attachments/assets/9eccef07-0e84-45a7-a415-affcb18c928d" width="200">
  <img src="https://github.com/user-attachments/assets/4e99fbc3-1981-4fee-b113-c9821141102d" width="400">
</p>

---

### 🧩 About Way to AIC

**AIC = AI Commerce**

在 AI 重塑商业的时代，我们希望和每一个拥抱 AI 的卖家：

- 找到场景
- 定义问题
- 积累能力
- 设计系统

共同通往 AI 电商之路。

> Way to AIC 不是教学，不是工具，
> 而是一条所有电商人共同走的进化之路。

### WaytoAIC 理念 | Principles

| 中文 | English |
|---|---|
| 场景先于方法 | Context before method |
| AI 的价值来自真实业务场景，而不是技术本身。 | AI creates value through real business contexts, not through technology alone. |
| 问题先于答案 | Problem before answer |
| 定义问题，比拥有工具更重要。 | Defining the problem matters more than collecting tools. |
| 系统胜过技巧 | System over tricks |
| 技巧是术，系统才是道，决定卖家的上限。 | Tricks are tactical; systems define long-term leverage and ceiling. |
| 共创优于独行 | Co-creation over solo progress |
| 我们相信，真正的进化发生在共同探索的过程中。 | Real evolution happens through shared exploration. |

---

# 大单品配件选品 · Big Product Accessory Skill

一个给 AI 助手用的技能（Codex / Claude Code / OpenClaw）：先找到很多人已经买了的大件，比如 Stanley 杯、PS5、Kindle，再找围着它卖的配件机会。

这个仓是**亚马逊版**，数据底子是亚马逊官方的 ABA 搜索词周报。**TikTok 版在 [tiktok-shop-skills](https://github.com/WaytoAIC/tiktok-shop-skills)**。

它只负责找机会、排顺序、记依据，不会替你采购、询价、上架或投广告。

## 亚马逊版和 TikTok 版，用哪个

| 你手上有什么 | 用哪个 | 看什么数 |
|---|---|---|
| 想在亚马逊美国站做配件 | 本仓 [big-product-accessory-operator](big-product-accessory-operator/SKILL.md) | ABA 周报里的搜索词排名、点击前三的商品 |
| 想在 TikTok Shop 美区做配件 | [大单品配件](https://github.com/WaytoAIC/tiktok-shop-skills/blob/main/选品/大单品配件/SKILL.md) | FastMoss 的销量、带货视频数 |
| 亚马逊上已经卖得动，想搬到 TikTok | [亚马逊品转TK验证](https://github.com/WaytoAIC/tiktok-shop-skills/blob/main/亚马逊品转TK/SKILL.md) | 同类商品在 TikTok 有没有人拍、拍了卖没卖动 |

两边的数不能混着用：亚马逊看的是有人搜，TikTok 看的是视频带不带得动。在亚马逊找到的配件，要先过一遍「亚马逊品转TK验证」，别直接当成 TikTok 也能卖。

## 它怎么找

1. **读周报**：导入一周的 ABA 搜索词报告，原件留底、核对周期。
2. **两头找大单品**：既看有人直接搜的型号（`stanley quencher 40 oz`），也看配件词反过来指向谁（`replacement lid for stanley quencher`）。
3. **你来挑**：机器最多给 10 个，你选 1–3 个往下看。
4. **核型号**：到底配哪几款、哪一代、什么尺寸，要有官方规格当依据。
5. **打分**：缺证据就留空，不补中间分。侵权、安全、装不上这类红灯，分再高也过不去。
6. **出配件机会**：每条写明配谁、解决什么问题、依据是什么，等你确认。

## 安装

```bash
git clone https://github.com/WaytoAIC/big-product-accessory-skills.git
```

```bash
cd big-product-accessory-skills && ./install.sh --target codex
```

`--target` 可以是 `codex`、`claude`、`openclaw`；`--dest 文件夹` 装到别处；`--dry-run` 只看不装。

需要 Python 3.9 以上，导入报告、打分都不用装别的库。只有用领星自动拉报告，或者要跑自动测试（`python3 scripts/run_tests.py`）时，才要 `pip install cryptography`。

## 先试一个

仓里带了一份**自编**的小周报，用来试流程：

```bash
python3 big-product-accessory-operator/scripts/aba_weekly_radar.py radar --input examples/aba-demo-2026-W30.csv --week 2026-W30 --run-id DEMO --output-dir runs/demo
```

跑完看 `runs/demo/shortlist.csv`，会有 4 个大单品：PlayStation 5、Stanley Quencher、Ninja Creami、Kindle Paperwhite。

装好以后也可以直接对 AI 说：

> 用大单品配件这个技能，导入我的 ABA 周报，给我看本周的候选，我来挑。

> 我想做 Stanley Quencher 的配件，先帮我核清楚型号和尺寸，再看有哪些机会。

## 真做要准备什么

- **ABA 搜索词周报**（必需）：在亚马逊卖家后台的品牌分析里导出，CSV 或 XLSX。要有品牌备案的账号。
- **领星 ERP 接口**（可选）：能自动拉周报。密钥只从环境变量 `LINGXING_APP_ID`、`LINGXING_APP_SECRET` 读，不写进文件。
- **商品、评论、供应商数据**（按需）：sorftime、卖家精灵、Reddit、1688 都行，缺了会在报告里写明。查 1688 进价可以用 [1688-price-finder](https://github.com/WaytoAIC/1688-price-finder)。

## 用之前要知道

- 示例里的排名、点击占比和 ASIN 全是编的，商品名只用来测型号识别，不代表推荐做这些品。
- 门槛和权重是起步值，在 [scoring.json](big-product-accessory-operator/contracts/scoring.json) 里，只按亚马逊美国站定。
- 连续四周里出现三周，才算稳定出现。只有一周的数据，只能当线索。
- 配件标题可以写「compatible with」，不能让人以为是官方货。侵权和认证要自己再查，这里的检查不是法律意见。
- 自动测试在 macOS 和 Linux 上跑，Windows 没测过。测试管脚本算得对不对，不管选出来的品卖不卖得动。

## English

An agent skill for finding accessory opportunities around products many people already own, built on Amazon Brand Analytics weekly search-term reports (US). It ingests a report, finds anchor products from both direct searches and accessory queries, checks model compatibility, scores with traceable evidence, and stops at human confirmation. It never buys, lists or advertises.

For the TikTok Shop counterparts (accessory finder, and Amazon-to-TikTok validation), see [tiktok-shop-skills](https://github.com/WaytoAIC/tiktok-shop-skills).

Install with `./install.sh --target codex|claude|openclaw`. Python 3.9+; `cryptography` is only needed for the optional LingXing ERP adapter and the test suite. The demo data is made up. Tested on macOS and Linux, not on Windows.

## 许可 License

[MIT](LICENSE)
