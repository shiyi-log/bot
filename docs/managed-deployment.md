# Docker 在线升级与版本回退

Docker 托管进程从 Fuwu 安装 Bot 的 Python 发行包及随包的 Vben 静态站点。它使用 Docker 数据卷保存程序版本、SQLite、备份和最近一次切换任务。Docker 镜像同时构建并保留一份 Vben 版本管理模块，从而支持 `0.8.1` 等尚未内置该模块的发行版。

## 启动本地实例

1. 在仓库根目录的 `.env` 设置并保留 `BOT_SECRET_KEY`。新实例可用 `openssl rand -hex 32` 生成。已有数据库使用原实例的 `SECRET_KEY` 和 `CONFIG_ENCRYPTION_KEY`，保证加密字段可解密。
2. 默认端口为 `2000`。本地已有服务使用该端口时，把 `BOT_HTTP_PORT` 设为 `2000–2020` 内已为 Bot 登记且空闲的端口。Compose 只发布到 `127.0.0.1`。
3. 构建并启动托管容器。首次启动安装 Fuwu `stable` 的版本。需要从某个历史版本起步时，可在首次启动前设置 `BOT_INITIAL_VERSION`，已有卷启动时继续使用已选中的版本。

   ```bash
   docker compose up -d --build --wait
   docker compose exec bot python -m bot_deploy manage createsuperuser
   ```

4. 在 Vben 侧栏打开「版本管理」，在模块内使用 Django 超级管理员登录。如果当前发行版还没有该菜单，在同一端口访问 `/version-management/#/admin/releases`，即可打开镜像中的同一个 Vben 模块。

Telegram Bot、Telegram 个人账号和 TRON 网络开关默认关闭。需要运行受托管的 `run_bot` 或 TRON 监控时，再显式设置对应开关。在线切换期间，由容器在切换前停止并在切换成功后重启这些进程。同一卷由一个托管容器管理。维护命令使用 `docker compose exec bot python -m bot_deploy manage …`，使数据库操作与版本切换互斥。

设置 `ENABLE_TRON_NETWORK=1` 后，托管容器自动启动 `scan_tron_blocks`，扫描需要在运行设置中配置可用的 TRON API Key。网络未开启时，托管进程会输出 `tron.scan_disabled` 并提示如何开启。资源巡检还需在运行设置中开启。

如需缓存，在 Compose 的 `.env` 中设置容器可访问的 `REDIS_URL` 和该数据库专用的 `REDIS_CACHE_KEY_PREFIX`。新版监督进程在启动后台任务前预热 TRON 地址缓存。所选发行版提供 `warm_tron_address_cache` 时便可预热，TRON 网络开关可保持关闭。Redis 故障会记录警告，服务继续启动。使用旧镜像的实例需要保留数据卷并重建镜像，才能启用该启动步骤。

TRON 私聊通知由 `deliver_tron_notifications` 发送。使用包含新版监督进程的镜像时，已启用 Telegram 网络且运行版本包含该命令，托管进程会自动启动发送器。已有旧镜像只切换应用版本时，需要保留数据卷并重建镜像，才能接管发送器。

私聊客服和地址实时查询由 `process_private_messages` 处理。包含该进程接线的镜像会在启用 Telegram 网络且发行版提供命令时启动它。地址实时查询同时使用 TRON 网络开关。客服管理员在 Vben 的机器人管理中配置，使用 Django 超级管理员会话。

## 执行升级或回退

在模块内核对当前版本和目标版本，经确认后提交。升级目标取自 Fuwu 的 `stable` 指针，回退选项取自 Fuwu 项目的历史发行目录。更新器在执行前复核目标和 SHA256，准备好发行归档和锁定依赖后才暂停服务。模块在当前页面显示任务进度，并在短暂 `503` 或连接中断后自动重连。

- **升级**会检查目标版本认识当前数据库中已应用的迁移，然后运行适用的正向迁移。
- **回退**切换 Django 和 Vben，继续使用最新的 SQLite 数据和迁移状态。如果旧版缺少已应用的迁移或需要执行迁移，回退会被拒绝，原版本继续提供服务。
- **恢复**使用切换前的 SQLite 快照。目标启动或检查失败时，托管进程恢复原版本并验证其 HTTP 和数据库可用性。切换途中容器重启时，托管进程根据磁盘上的任务和恢复日志完成恢复。

Fuwu 的 `stable` 渠道由发行流程管理。实例切换只使用匿名下载接口，对发布渠道没有写权限。当前可选版本以 Fuwu 目录为准。

## 数据卷和诊断

- `/var/lib/bot/data/db.sqlite3` 保存应用数据和 Django 登录会话。`/var/lib/bot/backups/` 保存每次切换前的 SQLite 备份，文件名对应任务 ID。可按实例的备份周期归档这些文件。
- `/var/lib/bot/releases/` 保存已下载的运行版本。停止或重建容器时保留命名数据卷。`docker compose down --volumes` 会删除数据库、备份和版本状态。
- `docker compose logs bot` 查看切换结果。`docker compose exec bot python -m bot_deploy health` 检查容器当前选中的版本及数据库。更换托管进程或 Docker 镜像时使用 `docker compose up -d --build`。

## 本地 Docker 验收

构建实际前端，并选用已登记且空闲的 Bot 端口运行演练。脚本使用隔离的 Docker 项目、临时登录凭据和 SQLite 卷。它从 Fuwu 安装正式 `0.8.1`，在私有制品源提供候选版本，通过 Chrome 提交升级和回退，并检查数据库记录、版本页权限、损坏归档拒绝及迁移中途失败后的恢复。演练完成后清理测试容器和测试卷。

```bash
pnpm --dir frontend --filter @vben/web-antd build
python3.12 deployment/tests/docker_smoke.py --port 2002
```

本机只有系统 Chrome 时，可传 `--chrome` 指定可执行文件。
