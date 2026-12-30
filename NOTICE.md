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

- **AIHOT 前端样式**（`~/Projects/AIHOT`，MIT 许可，数字生命卡兹克，Copyright (c) 2026 数字生命卡兹克）：
  `cloud/assets/aihot.css` 是 AIHOT web 构建出来的样式表原样复制，`cloud/assets/icon-192.png`、
  `favicon.ico`、`apple-icon.png` 取自其 `site/brand/`，`cloud/site.py` 的页面结构照着
  `apps/web/app` 的壳层、时间线卡片和详情页排版写。许可证随产物一起发布在
  `assets/AIHOT-LICENSE.txt`。只用了样式与界面结构，没有复制其后端、数据库、模块或密钥。
- AIHOT 的 `industry/sources.json` 只作只读参考：源频率用于生成 `cloud/sources.json` 的
  `interval_minutes`，没有复制其数据。
- DF-Rank 只作为流程参考（`docs/PRIVATE_CLOUD.md`、`docs/PAGES.md`、
  `.github/workflows/*.yml`、`vite.pages.config.ts`），未复制代码、未复用密钥与发布权限。

## 数据

加密归档在私库的 `df-input` 分支，用 AES-256-GCM 密封。明文、本机路径、`.env`、
Cookie、原始数据库、采集仓库的 `data/` `output/` 都不进 Git。
