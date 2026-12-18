# Docker 在线升级与版本回退

Docker 托管进程从 Fuwu 安装 Bot 的 Python 发行包及随包的 Vben 静态站点。它使用 Docker 数据卷保存程序版本、SQLite、备份和最近一次切换任务。Docker 镜像同时构建并保留一份 Vben 版本管理模块，从而支持 `0.8.1` 等尚未内置该模块的发行版。

MySQL 部署使用 Django 标准进程并单独管理数据库备份。使用 Docker 托管在线升级和回退时，应用数据库使用 SQLite，Compose 环境中的 `DATABASE_URL` 需留空。若独立启动用的 `.env` 配置了 MySQL，可通过 `docker compose --env-file` 为托管实例指定单独的环境文件。 [独立部署 MySQL 配置](../README.md#mysql-配置)

## Bark 个人通知

执行完整迁移至 `0040_merge_button_notifications` 后，设置 `ENABLE_BARK_NETWORK=1` 并重新创建容器以启动独立投递进程。升级已有托管容器还需更新 Compose 和托管镜像。私聊提醒另需 `ENABLE_TELEGRAM_ACCOUNT_NETWORK=1`、本人登录和主动选择接收。地址监控提醒沿用已初始化的持久 Redis。旧发行版缺少该命令时托管进程跳过启动。保留原有 `CONFIG_ENCRYPTION_KEY`。详见 [个人 Bark 通知](../README.md#个人-bark-通知)。

## 启动本地实例

1. 在部署的 `.env` 中设置并保留 `BOT_SECRET_KEY` 和 `CONFIG_ENCRYPTION_KEY`。新实例可运行两次 `openssl rand -hex 32`，分别生成签名密钥和加密密钥。Compose 将 `BOT_SECRET_KEY` 交给 Django 作为 `SECRET_KEY`，并设置 `DJANGO_ENV=production` 和 `DEBUG=0`。升级已有实例时沿用原 `CONFIG_ENCRYPTION_KEY`。原配置若使用 `SECRET_KEY` 派生凭据密钥，先将原值原样填入 `CONFIG_ENCRYPTION_KEY`，验证旧凭据可读后再轮换 `BOT_SECRET_KEY`。
2. 默认端口为 `2000`。本地已有服务使用该端口时，把 `BOT_HTTP_PORT` 设为 `2000–2020` 内已为 Bot 登记且空闲的端口。Compose 只发布到 `127.0.0.1`。
3. 构建并启动托管容器。首次启动安装 Fuwu `stable` 的版本。需要从某个历史版本起步时，可在首次启动前设置 `BOT_INITIAL_VERSION`，已有卷启动时继续使用已选中的版本。

   ```bash
   docker compose up -d --build --wait
   docker compose exec bot python -m bot_deploy manage createsuperuser
   ```

4. 在 Vben 侧栏打开「版本管理」，在模块内使用 Django 超级管理员登录。如果当前发行版还没有该菜单，在同一端口访问 `/version-management/#/admin/releases`，即可打开镜像中的同一个 Vben 模块。

正式后台使用 Django 同源会话与角色授权。通过 HTTPS 反代对外提供界面时，在 Compose 环境配置 `BOT_ALLOWED_HOSTS` 和 `CSRF_TRUSTED_ORIGINS`。在 Django Admin 的用户页给运营、只读和商城审核分配对应组。商城审核员还需 Django 的 staff 标志，登录 Bot 控制台后在「充值管理」查询和复核历史申请。通用账号管理仍由超管执行。 [权限矩阵](access-control-matrix.md)

Telegram Bot、Telegram 个人账号和 TRON 网络开关默认关闭。需要运行受托管的 `run_bot` 或 TRON 监控时，再显式设置对应开关。在线切换期间，由容器在切换前停止并在切换成功后重启这些进程。同一卷由一个托管容器管理。维护命令使用 `docker compose exec bot python -m bot_deploy manage …`，使数据库操作与版本切换互斥。

设置 `ENABLE_TRON_NETWORK=1` 后，托管容器自动启动 `scan_tron_blocks`。启用扫描需配置可用的 TRON API Key，并完成下方的 Redis 初始化。运行设置中的 Key 列表优先。该设置为空且环境变量名使用默认值时，Compose 会将 `.env` 中的 `TRONGRID_API_KEY` 传给容器，多个 Key 可用逗号分隔。更新 Compose 环境变量后需要重新创建容器。网络未开启时，托管进程会输出 `tron.scan_disabled` 并提示如何开启。资源巡检还需在运行设置中开启。

从 `1.4.0` 起，扫块器每轮都检查积压，托管进程重启后也一样。待扫 50 块以内按游标继续，超过 50 块直接读最新可扫块。旧镜像传入的 `BOT_TRON_SCAN_RESUME_ONLY=1` 不再生效。普通扫块跳过时也会相应推进充值固化检查的起点。固化检查另按最新固化高度判断积压。升级或长时间停机后请人工核对跳过区间及此前尚未入账的订单。回退版本不会自动补回已跳过的区块。[扫块契约](backend-api.md#runtime-boundaries)

如需缓存，在 Compose 的 `.env` 中设置容器可访问的 `REDIS_URL` 和该数据库专用的 `REDIS_CACHE_KEY_PREFIX`。新版监督进程在启动后台任务前预热 TRON 地址缓存。所选发行版提供 `warm_tron_address_cache` 时便可预热，TRON 网络开关可保持关闭。Redis 故障会记录警告，服务继续启动。使用旧镜像的实例需要保留数据卷并重建镜像，才能启用该启动步骤。

TRON 私聊通知由 `deliver_tron_notifications` 发送。使用包含新版监督进程的镜像时，已启用 Telegram 网络且运行版本包含该命令，托管进程会自动启动发送器。已有旧镜像只切换应用版本时，需要保留数据卷并重建镜像，才能接管发送器。

私聊客服、地址实时查询和 +888 到价提醒由 `process_private_messages` 处理。包含该进程接线的镜像会在启用 Telegram 网络且发行版提供命令时启动它。地址实时查询同时使用 TRON 网络开关。客服管理员在 Vben 的机器人管理中配置，使用 Django 超级管理员会话。

+888 地板价、汇率和提醒默认跟随 Telegram 网络。若需保留设置并暂停行情读取和到价提醒，使用新版 Compose 设置 `ENABLE_PRICE_888_NETWORK=0` 并重新创建容器。详见[价格监控](../README.md#888-价格监控)。

## 后台登录限流

正式模式下，Vben、Django Admin、私聊客服和托管版本管理的密码登录共用每分钟限额。每个账号 12 次，每个直接连接来源 30 次，每个实例 120 次。通过 CSRF 校验的登录请求先占用额度，再进行密码校验。超额时返回 `429` 和 `Retry-After`。来源以服务端的直接连接地址为准，经同一反代到达的请求共用该地址的限额。

所有工作进程在同一专用 SQLite 文件里原子更新计数。文件权限为 `0600`，只记录摘要和短期计数，独立于业务数据库迁移和版本回退。托管容器默认使用 `/var/lib/bot/data/.bot-login-attempts.sqlite3`。独立部署默认使用项目目录中的同名文件，可用 `BOT_LOGIN_RATE_LIMIT_PATH` 指向服务账号可写的本地路径。多主机部署在共同的入口配置登录限流。计数文件不可用时，新密码登录返回 `503`，已有会话和注销仍可用。

## 首次切换 TRON 持久存储

1. 在 Compose 的 `.env` 中设置容器可访问的 `TRON_REDIS_URL` 和该实例专用的 `TRON_REDIS_PREFIX`。使用有备份和持久卷的 Redis，启用磁盘持久化并配置 `noeviction`。同一 Redis 服务上的各托管实例需要不同的前缀。省略 `TRON_REDIS_URL` 会使用 `REDIS_URL`，该服务也需满足持久化要求。 [Redis 存储契约](backend-api.md#tron-redis-storage)
2. 将 `ENABLE_TRON_NETWORK` 和 `ENABLE_TELEGRAM_NETWORK` 设为 `0`，以停止旧版扫块、资源巡检和通知进程。运行 `docker compose up -d --build --wait` 应用新的 Compose 配置。已有实例通过「版本管理」切换到提供 `import_tron_redis` 的发行版，切换时托管进程会备份 SQLite。首次安装时直接选择提供该命令的发行版。
3. 在新版本执行导入。它会保留 SQLite 历史并复制游标、事件、提醒和通知状态，空库也需运行此命令完成初始化。

   ```bash
   docker compose exec -T bot python -m bot_deploy manage import_tron_redis
   ```

4. 已有历史数据且新版本支持索引核对时，保持停写，运行 `docker compose exec -T bot python -m bot_deploy manage repair_tron_indexes` 预览。备份后按需加 `--apply` 补缺并再次核对。重复执行导入会保留已有 Redis 状态，无法替代索引核对。
5. 完成核对后按需恢复网络开关，运行 `docker compose up -d --wait` 应用配置。用 `docker compose logs bot` 查看扫块进度和通知任务的运行状态。

版本切换的 SQLite 备份仅覆盖切换时已有的数据。Redis 启用后，备份和恢复时需一并考虑 Redis。若回退到使用 SQLite 的版本，先停用 TRON 扫块和通知进程并保留 Redis 数据，避免旧游标重新投递已在 Redis 完成的通知。

## 执行升级或回退

在模块内核对当前版本和目标版本，经确认后提交。升级目标取自 Fuwu 的 `stable` 指针，回退选项取自 Fuwu 项目的历史发行目录。更新器在执行前复核目标和 SHA256，准备好发行归档和锁定依赖后才暂停服务。模块在当前页面显示任务进度，并在短暂 `503` 或连接中断后自动重连。

充值申请复核已移到 Vben 充值管理页，新版归档无需 Django 审核模板。解包器仍兼容含原审核模板的旧版归档。升级前保留现有数据卷，使用 `docker compose up -d --build --wait` 更新托管镜像。

首次升级到正式四角色版本前，检查 Django Admin 的组列表。若已有 `Bot 只读`、`Bot 运营` 或 `Bot 商城审核` 同名组，先给旧组另起名称并保留其成员和权限。初始化遇到冲突会终止本次升级。更名后重试，再由超管把确认过的账号分配到新建的角色组。

**升级和回退的迁移要求**　升级前停止写入并保存同一时间点的 SQL 与 Redis 备份。首次应用 `0026` 时，旧机器人用户关联保留原计数并标为已私聊，新建关联默认尚未私聊。升级至 `1.2.0` 会应用 `0029` 至 `0032`，初始化按钮回调文案、二级配置、分机器人目录和键盘布局摘要。历史群消息只按可归属的发言记录回填。升级至 `1.3.0` 时，迁移 `0033_usdt_price_button` 增加「实时 U 价」模块，保留已有菜单，不自动添加按钮。升级至 `1.4.0` 时，迁移 `0034_automatic_recharge` 为旧申请分配稳定订单号，保留原账本并增加自动充值订单字段和到账通知表。

升级至 `1.6.0` 需要完成 `botcore` 的两条迁移分支、`0040_merge_button_notifications` 和 `private_notices` 的两项迁移。升级后不能在线退回 `1.5.x` 及更早版本。需要恢复旧版时，先停写并核对备份后的业务记录，再恢复同一时间点的程序、数据库和持久 Redis 备份。详见[版本记录](version-record.md)。

升级到 `2.5.0` 前暂停旧版写入、轮询和私聊任务，备份数据库。迁移 `0051_telegram_broadcasts` 新增私聊身份、群发批次和投递记录，应用后无法直接在线回退到 `2.4.0`。重新开启私聊任务会继续投递待发批次，回退前请按[版本记录](version-record.md#群发的升级与回退)核对进度。

升级到 `2.4.0` 前暂停写入，停止旧版扫块、轮询和通知进程，成套备份 SQL 数据库和持久 Redis。迁移 `0050_modules_and_lightsail` 新增模块开关、AWS 账号及防重放操作记录，沿用原 Redis 前缀。应用后无法直接在线回退到 `2.3.0`。手工回退前需核对新表中的模块设置、加密 AWS 凭据和云端操作状态。关闭 TRON、商城或充值模块前需处理待核验回执与待到账订单，详见[模块开关与光帆的升级和回退](version-record.md#模块开关与光帆的升级和回退)。

升级到 `2.3.0` 前暂停写入，停止旧版扫块、轮询和通知进程，成套备份 SQL 数据库和持久 Redis。迁移 `0049_usdt_freeze_alerts` 扩展告警类型，沿用原 Redis 前缀。应用后无法直接在线回退到 `2.2.0`。手工回退前需处理待核验回执与待发通知，详见[USDT 冻结提醒的升级与回退](version-record.md#usdt-冻结提醒的升级与回退)。

升级到 `2.2.0` 前请停止旧进程并备份数据库。迁移 `0048_shop_product_layout` 按机器人原有私聊商品顺序分配独立行，下架商品保留位置。迁移后不能直接在线回退到 `2.1.0`。手动回退会删除行列配置，请先导出坐标，详见[商品行列排版版本记录](version-record.md)。

升级到 `2.1.0` 前请停止旧版下单和后台写入，备份数据库及对应的持久 Redis。迁移 `0044` 至 `0047` 增加人工处理状态、自定义预设、商品订阅及排序。旧版轮询不可混跑。应用迁移后不能在线回退到 `2.0.0` 或更早版本。需保留订阅和订单时应保留新结构，详见[升级与回退条件](version-record.md#升级验证与回退)。

升级至 `1.8.0` 需要执行 `0042_price_888_watch`、`0043_price_888_button_presets`。不能在线退回 `1.7.0` 及更早版本。手动回退前需处理新增按钮、预设覆盖、有效输入和待发报价。若需保留 +888 订阅，应保留新版数据库结构并向前修复。详见[版本记录](version-record.md)。

升级至 `1.7.0` 需要执行迁移 `0041_monitor_button_shortcuts`。回退到 `1.6.0` 时需先处理所有直达按钮及有效输入草稿，再停写并回退迁移，具体操作见[版本记录](version-record.md)。

升级至 `1.5.0` 时应用 `0035` 和 `0036`，增加 ID 查询按钮及默认资源阈值，保留已有订阅。此后无法在线切回 `1.4.0` 或更早版本。手动回退前请先备份两项默认阈值并处理全部 ID 查询按钮，详见[版本记录](version-record.md)。

升级后仅能在线回退到具有相同已应用迁移图的版本。应用 `0034` 后，`1.3.0` 和更早版本均不能在线回退。已有自动充值订单或新金额输入草稿时也不能手动反向迁移 `0034`，须保留账本、通知和 Redis 队列并向前修复。应用 `0033` 后，缺少该迁移的 `1.2.0` 和更早版本均会被拒绝，即使未配置 U 价按钮。优先向前修复。必须恢复旧版本时，停机恢复匹配的应用和成套备份，先核对备份后产生的交易、账本、回执和通知，避免重复处理。手动回退 `0033` 前，用新版处理完待发的行情查询或消息编辑回执，并转换或删除全部 U 价按钮（含停用项）。继续反向迁移可能丢失分机器人目录或私聊标记，回退前须检查所有按钮的自定义文案和二级配置，详见[版本记录](version-record.md)。旧 Redis 的核对与补齐步骤见 [Redis 存储与缓存](../README.md#redis-存储与缓存)。

若目标版本早于正式后台认证，先在反代关闭其公网入口，再执行回退。回退后的旧应用沿用其原有 API 权限。恢复公网前，切换到支持后台权限的版本并重新验证匿名拒绝。

- **升级**会检查目标版本认识当前数据库中已应用的迁移，然后运行适用的正向迁移。
- **回退**切换 Django 和 Vben，继续使用最新的 SQLite 数据和迁移状态。如果旧版缺少已应用的迁移或需要执行迁移，回退会被拒绝，原版本继续提供服务。
- **恢复**使用切换前的 SQLite 快照。目标启动或检查失败时，托管进程恢复原版本并验证其 HTTP 和数据库可用性。切换途中容器重启时，托管进程根据磁盘上的任务和恢复日志完成恢复。

Fuwu 的 `stable` 渠道由发行流程管理。实例切换只使用匿名下载接口，对发布渠道没有写权限。当前可选版本以 Fuwu 目录为准。

## 数据卷和诊断

- `/var/lib/bot/data/db.sqlite3` 保存应用数据和 Django 登录会话。`/var/lib/bot/backups/` 保存每次切换前的 SQLite 备份，文件名对应任务 ID。可按实例的备份周期归档这些文件。
- `/var/lib/bot/releases/` 保存已下载的运行版本。停止或重建容器时保留命名数据卷。`docker compose down --volumes` 会删除数据库、备份和版本状态。
- `docker compose logs bot` 查看切换结果。`docker compose exec bot python -m bot_deploy health` 检查容器当前选中的版本及数据库。更换托管进程或 Docker 镜像时使用 `docker compose up -d --build`。

## 本地 Docker 验收

构建实际前端，确认本地有 `v2.4.0`、`v2.3.0`、`v2.2.0`、`v2.1.0`、`v2.0.0`、`v1.9.0`、`v1.8.0`、`v1.7.0`、`v1.6.0`、`v1.5.1`、`v1.5.0`、`v1.4.0`、`v1.3.0`、`v1.2.0`、`v1.1.0`、`v1.0.2`、`v1.0.0` 和 `v0.8.1` 标签，并选用已登记且空闲的 Bot 端口运行演练。脚本使用隔离的 Docker 项目、临时登录凭据和 SQLite 卷，由私有制品源提供归档。候选制品使用当前提交和原始前端构建，提交版本与候选版本不一致时停止演练。

Chrome 验证从 `1.3.0` 升到候选 `2.5.0`，再升级到合成的同迁移图 `2.5.1` 并回退至候选。随后验证拒绝缺少所需迁移的 `2.4.0`、`2.3.0`、`2.2.0`、`2.1.0`、`2.0.0`、`1.9.0`、`1.8.0`、`1.7.0`、`1.6.0`、`1.5.1`、`1.5.0`、`1.4.0`、`1.3.0`、`1.2.0`、`1.1.0`、`1.0.2`、`1.0.0` 和 `0.8.1`，拒绝损坏归档 `2.5.2`，以及 `2.5.3` 迁移中途失败后的恢复。合成版本仅用于本地演练。

基线版本写入旧键盘、实时 U 价按钮和群发言，升级后核对分机器人资料和群消息计数，保存自定义回调文案、二级菜单和键盘摘要。超管在候选版本的 Vben「充值管理」复核一笔升级前的合成申请。脚本另用一笔合成固化凭证重复核对同一笔自动订单，验证两笔充值各入账一次及自动订单的待发通知保留。脚本在回退与恢复后核对 +888 直达按钮、三级预设、无 4 号码的美元阈值与已提醒状态、资源监听子按钮和上级、私聊标记、键盘配置、目录、SQLite 余额、流水和所选版本的前端首页。演练时关闭 AWS 光帆、Telegram、TRON、实时 U 价、+888 行情、Bark 和私聊第三方通知网络。演练完成后清理测试容器和测试卷。

```bash
pnpm --dir frontend --filter @vben/web-antd build
python3.12 deployment/tests/docker_smoke.py --port 2002
```

本机只有系统 Chrome 时，可传 `--chrome` 指定可执行文件。
