# Bot 接入 Fuwu 发行

GitHub Release 提供可校验的正式制品。Fuwu 从项目绑定的仓库导入制品，写入不可变版本目录并更新 `stable` 下载指针。GitHub Actions 只需要仓库的 `GITHUB_TOKEN`，Fuwu 的发布会话和存储凭据由 Fuwu 管理。

## 首次登记

在 Fuwu「项目列表」检查项目 `bot`，首次登记时填写 ID `bot`、名称 `Telegram TRON Bot`、仓库 `shiyi-log/bot`。登记需要全项目范围和 `projects.manage`。同步需要 `bot` 项目范围和 `release.storage.publish`，由 Fuwu 读取绑定仓库。

## 发布新版本

1. 更新 `pyproject.toml` 的项目版本和版本说明，运行 `uv lock` 同步锁文件后合入 Bot 的 `main`。版本使用三个单数字分量，例如 `0.8.1`，其 Git 标签为 `v0.8.1`。
2. 在 GitHub Actions 手动运行 [Bot Fuwu Release](../.github/workflows/fuwu-release.yml)，选择 `main` 并填入与 `pyproject.toml` 一致的数字版本。也可运行 `gh workflow run fuwu-release.yml --ref main -f version=0.8.1`。
3. 等待工作流通过 Django 和 Vben 检查并打包。工作流核对标签提交和附件的大小、SHA256，再将 GitHub 草稿转为正式版。正式版携带下列三个同级附件。

   | 附件 | 内容 |
   | --- | --- |
   | `manifest.json` | Fuwu v1 发行清单，绑定仓库、版本、标签、Git 提交和 `assets.python` 中的归档 |
   | `SHA256SUMS` | 归档的 SHA256 |
   | `bot-python-X.Y.Z.tar.gz` | Django 运行代码、迁移、`uv.lock` 和 `frontend-dist/` 中的 Vben 生产构建 |

4. 在 Fuwu 打开 `bot` 的「发行版本」，选择 `stable` 并点击「立即检查并同步」，等发行记录与存储校验通过。匿名读取 `https://fuwu.1213.cc/api/downloads/bot/stable/latest.json`，核对目标版本和 revision，并按 `manifestKey` 获取版本化 manifest。下载归档和 `SHA256SUMS` 后运行 `sha256sum -c SHA256SUMS`。

归档内的目录为 `bot-X.Y.Z/`。解压后，在该目录运行 `uv sync --locked`。为离线检查的进程设置临时 `SECRET_KEY` 和 `CONFIG_ENCRYPTION_KEY`，保持 Telegram 和 TRON 网络开关关闭，再运行 `uv run python manage.py check`。静态站点使用 `frontend-dist/`，其 `/api` 指向 Django。Fuwu 同步是制品托管，目标主机部署由使用方执行。

已使用 Docker 托管的 Bot 实例通过 [版本管理](managed-deployment.md) 下载和切换实例版本。Fuwu 的 `stable` 指针由发行操作者管理，实例回退只切换自己的运行版本。

## 重跑与回退

GitHub 发布失败时，优先重跑失败的发布作业，以复用同一工作流保留的制品。完整重跑会重新构建 Vben，构建时间变化可导致制品摘要变化。若同版本的正式版或草稿已有不同附件，工作流拒绝改写，先核对标签和草稿的来源。确认是失败作业留下且尚未公开的草稿后，可由有权限的发行操作者清理该草稿并重跑。Fuwu 同步失败可在同一项目重试，服务端校验成功后才推进渠道指针。已发布版本需要撤回时，由具备回滚权限的 Fuwu 管理员从发行存储回滚 `stable` 指针。

## 本地验证

```bash
uv run --no-sync python -m unittest discover -s scripts -p 'test_*fuwu_release.py'
actionlint .github/workflows/ci.yml .github/workflows/fuwu-release.yml
```
