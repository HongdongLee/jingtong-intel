# 境瞳雷达 · 云端采集

把境瞳雷达的"采"和"看"分开：采集搬到 GitHub Actions，Mac 关机也照跑；看的部分留给读者站。

这仓库负责采集、去重、加密归档、出私有预览，并在有新数据时把公开站产物推到读者仓 `jingtong-intel-site`（独立部署密钥，只写那个仓）。

## 它做什么

每个时段中点（主计划后 120 分钟）由 GitHub Actions 补查一次。按实际启动时间划分时段；同一时段已有成功的定时采集就跳过，手动操作独立。查看运行记录时以采集作业是否成功为准，绿色也可能表示只做了检查。若两次触发都延迟到下一时段，不补跑过期时段。

每 4 小时（UTC `17 */4 * * *`，对应北京 08:17 / 12:17 / 16:17 / 20:17 / 00:17 / 04:17）：

1. 恢复加密归档，算出这一轮哪些源到期（每个源按自己的 `interval_minutes`，不搞一刀切）。
2. 只采到期源，复用原采集器 `collector/collect.py` 的解析器和 `collect(cfg, days, failures)`。
3. 去重：稳定 ID = `sha256(原文链接 + 标题)[:16]`，配内容摘要判断同稿是否更新。
4. 有增量才写加密批次，回写台账；没增量不产生提交。
5. 翻译并评分：白名单信源的英文标题和摘要交给混元 MT-7B（SiliconFlow `tencent/Hunyuan-MT-7B`）译成简体中文，再交给公司 Renlab ModelHub 的 `gpt-4o-mini-2024-07-18` 打 0–100 的目标注意力分并写一句中文理由；结果回写加密台账，没翻没评的标 `unrated`。每轮最多处理 80 条，单条翻译/评分最多各重试 3 轮。
6. archive 这个独立 job 校验后快进推送 `df-input` 分支（有新增或有翻译/评分变化都会触发）；同时出私有预览 artifact。

## 它不做什么

- 不访问 X、即刻、小红书、微信原文。云端没有 `.hold` 文件，这也是照拦不误——`JINGTONG_CLOUD=1` 时按域名硬拦，直连和重定向都拦。
- 不跑 B 站浏览器、Obsidian、登录态采集、个人剪藏，这些留在本机。
- 不搬本机 `.env`；模型密钥只放 GitHub Secrets：`SILICONFLOW_API_KEY`（混元翻译）、`MODELHUB_API_KEY`（Renlab ModelHub 评分）。哪个没配就跳过哪一项，不让整轮失败。
- 不在本仓库开 Pages；公开站是 `jingtong-intel-site`，由 publish job 推过去。
- 不改写原文：中文标题和摘要都是原文的译文（带数字、前缀校验，校验不过不落库），评分是一轮模型判断，不是精选。

## 目录

```
collector/       从 ~/Projects/jingtong-intel 复制的采集依赖（23 个模块 + sources.yaml）
  collect.py     原采集器，只改了两处：GitHub API 带 token、云端强制社交暂停
cloud/
  archive.py     AES-256-GCM 密封格式（JTG1）
  state.py       源冷却、连败退避、台账
  pipeline.py    plan / fetch / package / verify
  enrich.py      翻译（Hunyuan-MT-7B）与评分（gpt-4o-mini），回写加密台账
  render.py      私有预览 + 公开候选（候选不自动转公开）
  site.py        公开静态站生成器（沿用 AIHOT 界面：侧栏/卡片/移动端标签栏，数据全静态）
  assets/        aihot.css（AIHOT 编译样式，MIT）、图标、site.js（搜索/筛选/外观切换）
  sources.json   源清单（由 tools/build_catalog.py 交叉核对生成）
  public-approved.json  公开白名单，默认空
  run.py         命令行入口
tools/           源清单与实测报告生成器
tests/           30 项回归测试，不联网
docs/            操作说明与实测清单
```

## 密钥

只有一个：`JTG_ARCHIVE_KEY`，32 字节的 base64（`openssl rand -base64 32`）。

存在仓库的 Actions Secrets 里，不进代码。没有它就整轮失败，不会降级成明文写盘。

## 手动跑一次

Actions 页面 → `境瞳雷达 · 云端采集` → Run workflow。勾 `preview_only` 就只恢复归档出预览，不抓取。

本机跑：

```bash
export JTG_ARCHIVE_KEY='<base64>'
export JINGTONG_CLOUD=1
python cloud/run.py run --repo run/archive --work run --preview
python cloud/run.py verify --repo run/archive
```

## 暂停

Actions 页面点 workflow 右侧 `...` → Disable workflow。归档和已发布内容都不受影响，恢复时 Enable 即可。

## 回滚

归档是加密的增量批次，一条记录一个稳定 ID。要回到某个时点：

```bash
git log --oneline origin/df-input          # 找目标批次的提交
git checkout <commit> -- batches state      # 在单独 worktree 里恢复
```

因为每轮"先恢复再更新"，用旧提交重跑 `package` 会把台账回退到那一刻，且不会重复抓取（`fetch` 可以从 `run/raw.json` 复用，或用 `--at` 重建计划）。

**不做的事**：不 force push、不在检出到别人写入时强推。发现 `git rev-parse HEAD != base` 时 archive job 直接失败，等人处理。

## 费用

本仓库已转为公开仓库：**Actions 在公开仓库的标准 runner 上不消耗额度，完全免费**。
原先为 Free 计划私有库 2,000 分钟/月做的额度盘算（以及与 DF-Rank 抢额度的余量问题）不再适用。

| | 每次 | 每天 | 每月 | 备注 |
| --- | --- | --- | --- | --- |
| DF-Rank（现况实测） | 5.6 分钟 | 8 次 | ≈1,350 | 取自最近 13 次 scheduled collection，共 73 分钟 |
| 本仓库（全量实测 88.7 秒 + setup） | ≈2.5 分钟 | 6 次 | ≈450 | 110 个入口并行 6 路 |
| 合计 | | | ≈1,800 | 公开仓库不占额度，仅作耗时参考 |

仍按 4 小时定，主要是为了控制信源压力和日志噪声；要再降频改 `collect.yml` 里那一行 cron 即可（`17 */6 * * *` → 每月约 300 分钟）。
注意：若将来改回私有库，这 ≈1,800 分钟会立刻重新占用额度余量。

## 仍然缺什么

| 功能 | 现状 | 启用需要 |
| --- | --- | --- |
| 中文标题/摘要、单轮注意力评分 | 已启用（混元 MT-7B 翻译 + gpt-4o-mini 评分），公开站展示中文标题、原标题、中文摘要、分数与理由 | 密钥 `SILICONFLOW_API_KEY`、`MODELHUB_API_KEY` 已配进仓库 Secrets |
| 双轮评分、预筛、归组、精选 | 未启用 | 在单轮评分之上再做聚类、归组与精选门槛 |
| 正式日报（北京 08:00–08:00 口径） | 未启用 | 刊期模板参考原项目 `reports/edition.ts` |
| 公开读者站 | 已上线 https://hongdonglee.github.io/jingtong-intel-site/ ，白名单 8 源；界面沿用 AIHOT 样式 | 精选与日报启用后再加栏目 |
| X / 小红书 / 即刻 / 微信原文 | 永久暂停 | 需要登录态，不适合放云端 |

## 边界

`collector/` 是从 `~/Projects/jingtong-intel` 复制的，不跟随软链接、不整目录打包、不改原库远端。两份代码的分叉点固定为：

1. GitHub API 请求带 `GITHUB_TOKEN`（未认证只有 60 次/小时，多源并发直接 403）。
2. `social_platform_hold.py` 加了 `cloud_forced_pause()`，云端按域名硬拦社交与微信。
3. `ashby` 解析器的 `DATA` 在云端指向任务临时目录，不读本机岗位基线。
