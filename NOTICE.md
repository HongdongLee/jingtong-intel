# 来源与许可

## collector/

`collector/` 下的 23 个模块和 `sources.yaml` 复制自 Howard 本人的
`~/Projects/jingtong-intel`（境瞳雷达采集器），不来自任何第三方仓库。
这些文件是原项目的自有代码，随本仓库一并维护。

复制时按显式清单逐个取文件，没有整目录打包，没有跟随软链接。

相对原项目的三处分叉（都在文件内注明）：

1. `collect.py`：请求 `api.github.com` 时带 `GITHUB_TOKEN`。
2. `social_platform_hold.py`：新增 `cloud_forced_pause()`，云端按域名硬拦社交与微信；微信 hold 路径改为不可达占位，不暴露本机路径。
3. `ashby` 解析器的 `DATA` 在运行时指向任务临时目录，不读本机岗位基线。

## 未收录的内容

- AIHOT（`~/Projects/AIHOT`）只作为只读参考：`industry/sources.json` 的源频率用于生成
  `cloud/sources.json` 的 `interval_minutes`。没有复制 AIHOT 的代码、数据或密钥，
  因此也没有携带它的 LICENSE / NOTICE。若将来收录其代码，需要一并带上那两个文件。
- DF-Rank 只作为流程参考（`docs/PRIVATE_CLOUD.md`、`docs/PAGES.md`、
  `.github/workflows/*.yml`、`vite.pages.config.ts`），未复制代码、未复用密钥与发布权限。

## 数据

加密归档在私库的 `df-input` 分支，用 AES-256-GCM 密封。明文、本机路径、`.env`、
Cookie、原始数据库、采集仓库的 `data/` `output/` 都不进 Git。
