# 运维手册：手动更新 / 暂停 / 回滚

## 分工

| 仓库 | 可见性 | 干什么 |
|---|---|---|
| `HongdongLee/jingtong-intel`（私库） | Private，**不开 Pages** | 源码 + Actions 采集 + 加密归档分支 `df-input` + 私有预览 |
| `HongdongLee/jingtong-intel-site`（读者仓） | Public，Pages 开在 `main` 根目录 | 只放静态产物，不含源码、密钥、归档 |

云端链路：`collect`（抓取→去重→密封批次）→ `archive`（校验→快进推 `df-input`）→ `publish`（从 `df-input` 重建静态站→扫描→用独立部署密钥推读者仓）。

## 手动更新一次

```bash
gh workflow run collect.yml --repo HongdongLee/jingtong-intel
```

- 只想从现有归档重发站点、不抓取：加 `-f publish_site=true`，collect 仍会跑一轮到期检查，但发布环节强制重建。
- 只出私有预览不发布：`-f preview_only=true`。
- 验收同稿不重复：`-f simulate_at=<UTC 时间>` 把本轮时间前推，强制源到期。

## 暂停

```bash
gh workflow disable collect.yml --repo HongdongLee/jingtong-intel
```

恢复：`gh workflow enable collect.yml --repo HongdongLee/jingtong-intel`。

暂停只停定时与手动触发，已有归档和线上站点不受影响，继续按上一版提供服务。

## 回滚

公开站是纯静态、每次整目录覆盖，回滚等于回到某个提交：

```bash
# 1. 找到要回到的提交
gh api repos/HongdongLee/jingtong-intel-site/commits --jq '.[]|"\(.sha[0:7]) \(.commit.message|split("\n")[0])"'

# 2. 本地 clone 后硬回退并强推（读者仓只有发布机器人写入，无并发）
git clone https://github.com/HongdongLee/jingtong-intel-site.git /tmp/site-rb
cd /tmp/site-rb && git reset --hard <sha> && git push --force-with-lease origin main
```

Pages 会在一两分钟内重建。数据层面回滚不做历史重写：`df-input` 只快进追加，单源失败保留旧数据，坏批次可删除后由下一轮重建站点。

## 密钥与权限

| Secret（私库） | 用途 | 边界 |
|---|---|---|
| `JTG_ARCHIVE_KEY` | AES-256-GCM 加解密 `df-input` 归档 | 只在 collect/archive/publish 内使用 |
| `SITE_DEPLOY_KEY` | 推读者仓的 SSH 部署密钥 | 已作为 deploy key 加在**只有** `jingtong-intel-site`，`read_only=false`，够不到私库 |

`GITHUB_TOKEN` 由 Actions 提供，仅在私库内使用。采集、归档、发布是三套凭据：采集只读、归档写私库、发布只写读者仓。

## 额度

- 定时：UTC `17 */4 * * *`（北京 08:17 / 12:17 / 16:17 / 20:17 / 00:17 / 04:17），每天 6 轮。
- 单轮实测：collect ≈2.5 分钟（全量 81 源 88.7 秒抓取 + setup），archive/publish ≈1–2 分钟，note 秒级。
- 估算 ≈450–600 分钟/月。本仓库已转为**公开仓库**，Actions 在公开仓库的标准 runner 上不计额度，这一项不再占用 Free 计划那 2,000 分钟；DF-Rank 的消耗也不再与本仓库互相挤压。
- 若改回私有库，≈1,800 分钟会立刻重新计入额度。
- 想再省：把 cron 改成 `17 */6 * * *`（每天 4 轮），或临时 `workflow disable`。

## 新增公开来源

1. 源必须在 `cloud/sources.json` 里 `enabled` 且实测可采（见 `docs/sources-report.md`）。
2. 把它加进 `cloud/public-approved.json` 的 `approved_sources`。
3. 手动跑一次 `publish_site=true` 验证产物。
4. 未加进白名单的源，数据照常进私库归档，但**不会**出现在公开站。
