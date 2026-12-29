# 首次推送清单（待确认）

## 拟建仓库

| 项 | 值 |
| --- | --- |
| 地址 | `HongdongLee/jingtong-intel` |
| 可见性 | Private |
| Pages | 不开 |
| 默认分支 | `main`（代码）；`df-input`（加密归档，首次由工作流自动创建） |
| 当前状态 | 用 `gh repo view` 核对过，仓库**尚不存在**，需要新建 |

## 待推送文件：44 个

| 目录 | 文件数 | 内容 |
| --- | --- | --- |
| `cloud/` | 9 | 加密归档、状态台账、批处理、预览渲染、源清单、公开白名单（空）、CLI |
| `collector/` | 25 | 从本机 `~/Projects/jingtong-intel` 复制的采集依赖，含 `sources.yaml` |
| `tools/` | 3 | 源清单生成、实测报告、公开站试算 |
| `tests/` | 1 | 30 项回归测试，不联网 |
| `docs/` | 2 | 实测清单、本文件 |
| `.github/workflows/` | 1 | `collect.yml`：采集 → 归档 → 预览 |
| 根 | 4 | `README.md`、`NOTICE.md`、`requirements.txt`、`.gitignore`、`.gitattributes` |

**不含**：`.venv/`、`run*/`、`state/`、`batches/`、`.env`、Cookie、原始数据库、
采集仓库的 `data/`、`output/`、日志、备份、本机绝对路径、内部日报、API 响应原文。

## 需要的 Actions Secret

| 名称 | 用途 | 生成方式 |
| --- | --- | --- |
| `JTG_ARCHIVE_KEY` | 加密/解密归档 | `openssl rand -base64 32` |

只此一个。不搬运任何现有项目的密钥，不复用 DF-Rank 的发布权限。

## 推送后会做什么

1. 建私库 → 推 `main`（44 个文件）。
2. 设 `JTG_ARCHIVE_KEY`。
3. 手动触发一次 `workflow_dispatch`，确认 Linux 环境跑通。
4. 等一次真正由 `schedule` 触发的运行，核对时间与结果。
5. 第二轮运行验证同稿不重复、新稿能追加。

## 额度

与 DF-Rank 共用 GitHub Free 的 2,000 分钟/月。
本轮实测全量 110 个入口耗时 88.7 秒，加环境准备约 2.5 分钟/次。
每 3 小时一次 → 约 600 分钟/月；DF-Rank 现况约 1,350 分钟/月；合计约 1,950，余量约 50。
改 `17 */4 * * *` → 约 450 分钟/月，合计约 1,800，余量 200。

## 公开站（另一个仓库，本次不动）

- 拟名 `HongdongLee/jingtong-intel-site`，预期 `https://hongdonglee.github.io/jingtong-intel-site/`
- 白名单 `cloud/public-approved.json` 现在是空的，一条都不会公开
- 建议首批（供你勾选）：arXiv、JASSS、OpenReview 社会模拟、TinyTroupe、
  EDSL、NVIDIA NeMo User Sim、humans&、Simile
- 按这 8 个源试算，当前 26 条台账里有 7 条可以公开，其余 19 条因"信源未批准"被挡住
