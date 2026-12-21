# Docker 在线升级与版本回退

Docker 托管进程从 Fuwu 安装 Bot 的 Python 发行包及随包的 Vben 静态站点。它使用 Docker 数据卷保存程序版本、SQLite、备份和最近一次切换任务。Docker 镜像同时构建并保留一份 Vben 版本管理模块，从而支持 `0.8.1` 等尚未内置该模块的发行版。

MySQL 部署使用 Django 标准进程并单独管理数据库备份。使用 Docker 托管在线升级和回退时，应用数据库使用 SQLite，Compose 环境中的 `DATABASE_URL` 需留空。若独立启动用的 `.env` 配置了 MySQL，可通过 `docker compose --env-file` 为托管实例指定单独的环境文件。 [独立部署 MySQL 配置](../README.md#mysql-配置)

## 发行源切换

从 `v2.6.7` 起，Fuwu 的 `bot` 项目使用组织仓库 `shiyi-work/bot`。托管更新器位于 Docker 镜像内，应用归档不包含它。首次切换要先核对没有正在执行的切换任务并备份数据，保留原镜像和数据卷。使用组织代码构建托管镜像，仅重建 `bot` 服务。生产已有 Compose 配置时应保留原有网络、挂载、Redis 和反代设置。

更新器默认访问 `https://fuwu.ylwg.me/api/downloads/bot`。重启后先验证当前应用版本、后台任务和旧版本目录，再检查版本管理页面能识别新的组织版。历史个人仓库清单只按版本和固定 SHA-256 兼容 `2.6.0` 至 `2.6.6`。回退应用请使用实例版本管理中的历史版本，保留新更新器。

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

## 平滑升级与回退

从 2.6.8 对应的托管镜像起，监督进程持续持有容器的 TCP 2000 监听端口。升级前用目标版本的 Django 对当前 SQLite 库做只读迁移预检。

- **没有待执行迁移**。旧站继续提供网页和 API。新 Gunicorn 的两个工作进程分别执行应用内健康检查，验证版本和数据库后等待放行。在线快照成功后，先停止旧后台任务，再原子替换版本指针并交接监听套接字。旧 Web 进程最多有 30 秒完成在途请求。新版可按需提供上一版本仍被已打开页面引用的带哈希静态资源。后台轮询、扫块和投递短暂停顿，旧任务退出后才启动下一组。
- **在线迁移**。先在线备份并暂停后台任务，旧站持续接收请求。全部待执行迁移都须显式声明 `bot_online = True`、原子执行且通过逐项检查。仅支持单条普通非唯一索引及无需默认值、约束、索引、外键或重建表的部分可空标量列。发布前须验证旧版和新版可同时读写，不依赖迁移信号或数据回填。
- **其他正向迁移**。删列、改列、数据脚本、重建表和混合计划等默认在预检后终止，原站继续运行。需执行时先安排维护、停写并备份 SQL 和持久 Redis。仅在维护窗口为托管进程设置 `BOT_ALLOW_MAINTENANCE_MIGRATIONS=1`，结束后撤销。已有 Compose 需显式转发该变量。该路径保留独占迁移和快照恢复流程，会中断访问。冲突、反向和历史不一致的迁移仍然拒绝。
- **失败与重启**。锁冲突或超时结束本次升级，恢复原后台进程。扩展成功后才预热新版 Web。若候选失败，保留已提交的扩展和在线写入。平滑切换不写维护恢复日志，进程重启时按版本指针恢复服务。若存在维护日志则按独占恢复规则处理。重试前检查任务终态和数据库结构。

在线迁移先在锁外生成和检查 SQL。动态请求从进入 Django 至响应关闭持有共享锁，WhiteNoise 直接提供的静态资源不参与。迁移通过卷内 `.schema-admission.lock` 暂缓新请求进入，最多等待约 350 毫秒取得入口和 `.schema.lock` 两把独占锁。SQLite 在 `BEGIN IMMEDIATE` 内复查历史与结构版本，写锁等待上限 250 毫秒，事务语句执行预算 1 秒，结构和迁移记录同时提交。磁盘同步耗时另计。动态请求可能短暂排队，健康检查照常查询数据库，更新器不重放请求。预计超时的大索引应另行安排维护。开启维护变量不会让在线扩展绕过超时限制。若在线重试仍超时，先在维护窗口关闭所有写入、停止 Web 和后台进程、备份并校验数据，在保留生产配置和原卷挂载的维护容器中确认现有数据库文件路径，进入已验证的目标发行目录，执行 `PYTHON_DOTENV_DISABLED=1 SQLITE_NAME=/var/lib/bot/data/db.sqlite3 .venv/bin/python manage.py migrate --noinput`。复核迁移记录、实际结构和旧应用兼容性后重新启动原版，重新提交升级时应显示无待执行迁移。

托管更新器的在线备份和维护快照都会先在匿名临时库中清除 `private_preview`，终止副本中带有预览的待投递任务，重建副本并检查完整性后才保存快照。清理失败时终止切换。实时库及设备测试任务不受影响。请预留临时库和重建所需的磁盘空间。手工备份也应先排空或按相同规则清理预览，避免把短期密文长期写入备份。

## 保留长连接更换托管镜像

适用于 Linux Docker Compose 项目中的 Caddy 和 Bot。Caddy 使用独立上游名 `bot:2000`，宿主机能直连容器内网，并经本机 443 用真实域名验证证书。Caddy 容器的 `/etc/hosts` 需要可写，且不能已有 `bot` 记录。确认该别名没有被其他服务复用。不要重载 Caddy、执行项目级重建或重启 Docker。

1. 确认没有版本任务，备份数据，记录镜像回退标签及 Caddy 进程、配置和 hosts 摘要。首次交接时，旧镜像的版本提交可能等待状态锁，交接期间不要提交升级。先在部署 Compose 中指定已核验的新托管镜像，保留其余配置和运行中的主容器。下例使用项目 `bot`、网络 `bot_default` 和当前应用 `2.6.8`，路径及版本以实际为准。设置 `BOT_HOST` 为证书域名，`TOOL` 指向 [switch_managed_image.py](../scripts/switch_managed_image.py)。
2. 在新镜像上临时运行**当前应用**，只启动 Web。它共享卷、配置和会话，预加载时锁定版本任务。确认临时站健康、与主容器挂载及清单一致，且没有公开端口、服务别名或第二组后台任务。

   ```bash
   set -eu
   : "${BOT_HOST:?}" "${TOOL:?}"
   bridge=bot-web-handoff
   release=/var/lib/bot/releases/2.6.8
   docker compose -p bot -f /opt/bot/compose.yml run --detach --no-deps --name "$bridge" \
     --workdir "$release" -e "BOT_BRIDGE_NAME=$bridge" -e "PYTHONPATH=/opt/bot-deploy:$release" \
     -e PYTHON_DOTENV_DISABLED=1 -e DJANGO_SETTINGS_MODULE=config.settings \
     -e SQLITE_NAME=/var/lib/bot/data/db.sqlite3 --entrypoint "$release/.venv/bin/python" \
     bot -m gunicorn --bind 0.0.0.0:2000 --workers 2 --preload --graceful-timeout 30 \
     --no-control-socket 'bot_deploy.bridge:create_application()'
   docker inspect --format '{{.State.Health.Status}}' "$bridge"
   ```

3. 开始持续探测外部和本机入口，记录连接是否被替换、HTTP/2 GOAWAY、首页、已登录只读 API 和健康检查的响应码及延迟。工具只在 Caddy 容器内给 `bot` 追加临时解析，等待入口返回临时健康标记，并连续确认旧端连接已排空。

   ```bash
   python3 "$TOOL" inspect --host "$BOT_HOST" --bridge "$bridge"
   python3 "$TOOL" pin --host "$BOT_HOST" --bridge "$bridge"
   ```

4. 仅在 `pin` 确认 `pinned=true`、`drained=true` 且探测正常后单独重建主容器。确认主容器健康、版本未变且后台进程仅一组，再执行 `unpin` 交还流量。

   ```bash
   docker compose -p bot -f /opt/bot/compose.yml up -d --no-deps --no-build --wait bot
   python3 "$TOOL" unpin --host "$BOT_HOST" --bridge "$bridge"
   python3 "$TOOL" inspect --host "$BOT_HOST" --bridge "$bridge"
   ```

5. 仅在 `unpin` 确认 `drained=true`、`inspect` 显示 `pinned=false` 和 `phase=idle`、代理健康响应无临时标记时执行 `docker stop --time 40 "$bridge" && docker rm "$bridge"`。确认 Caddy 进程、配置和 hosts 摘要恢复原值。临时进程退出自动释放版本锁，之后再单独提交应用升级。

任何一步失败都要保留可用后端和 `/opt/bot/.web-handoff` 状态。若重建失败，保持临时站接流，用原镜像和同一卷恢复主容器。两个后端都可检查后，使用相同参数 `inspect` 并重试相应动作。版本不匹配、60 秒未排空或配置被其他操作改动时禁止强制下线。工具只撤销自己核验过的完整尾行。若 Caddy 容器被替换，先复核实际流量和两个后端再人工恢复。

**临时站意外退出**时，先恢复同版本主容器。仅在原临时容器已退出或被移除、交接记录完整时，用 `python3 "$TOOL" recover --host "$BOT_HOST" --bridge "$bridge"` 恢复。工具核对原容器 ID、网络、主站版本、Caddy 身份、原 hosts 摘要和尾行，再撤销临时映射。入口连续验证成功才清理记录。失败可重试，不会指回失效的临时站。该故障可能引发访问中断，不能将故障恢复时间计作正常切换时延。

后续兼容应用升级无须重建容器或改动代理。验收时持续探测并轮询同一任务，检查新进程、扫块游标、队列、回退版本和备份完整性。

## 执行升级或回退

在模块内核对当前版本和目标版本，经确认后提交。升级目标取自 Fuwu 的 `stable` 指针，回退选项取自 Fuwu 项目的历史发行目录。更新器在执行前复核目标和 SHA256，准备好发行归档和锁定依赖后执行迁移预检。模块在当前页面显示任务进度，并在短暂 `503` 或连接中断后自动重连。

充值申请复核已移到 Vben 充值管理页，新版归档无需 Django 审核模板。解包器仍兼容含原审核模板的旧版归档。更换托管镜像时保留现有数据卷，需要持续服务时按上文先交接 Web。

首次升级到正式四角色版本前，检查 Django Admin 的组列表。若已有 `Bot 只读`、`Bot 运营` 或 `Bot 商城审核` 同名组，先给旧组另起名称并保留其成员和权限。初始化遇到冲突会终止本次升级。更名后重试，再由超管把确认过的账号分配到新建的角色组。

**升级到 2.7.0** 时，`0058` 新建兑换码表并为商品、订单添加默认字段，`0059` 更改流水约束并建立调账单。两者都须使用维护流程。核对目标版本、原库迁移状态和可用备份，在维护期间停止其他写入及任务，备份并检查 SQLite 与持久 Redis。托管实例只在本次窗口传入 `BOT_ALLOW_MAINTENANCE_MIGRATIONS=1`，通过更新器完成升级后撤销，重建主容器并复核配置。检查原有订单按余额支付展示、默认未启用 CDK、余额与流水一致，以及轮询和各消费任务只运行一份。保留新数据时采用向前修复。禁止用旧快照覆盖备份后的交易和调账。详见[版本记录](version-record.md)。

**历史版本的维护迁移要求**　进入维护窗口前停止写入并保存同一时间点的 SQL 与 Redis 备份。首次应用 `0026` 时，旧机器人用户关联保留原计数并标为已私聊，新建关联默认尚未私聊。升级至 `1.2.0` 会应用 `0029` 至 `0032`，初始化按钮回调文案、二级配置、分机器人目录和键盘布局摘要。历史群消息只按可归属的发言记录回填。升级至 `1.3.0` 时，迁移 `0033_usdt_price_button` 增加「实时 U 价」模块，保留已有菜单，不自动添加按钮。升级至 `1.4.0` 时，迁移 `0034_automatic_recharge` 为旧申请分配稳定订单号，保留原账本并增加自动充值订单字段和到账通知表。

升级至 `1.6.0` 需要完成 `botcore` 的两条迁移分支、`0040_merge_button_notifications` 和 `private_notices` 的两项迁移。升级后不能在线退回 `1.5.x` 及更早版本。需要恢复旧版时，先停写并核对备份后的业务记录，再恢复同一时间点的程序、数据库和持久 Redis 备份。详见[版本记录](version-record.md)。

升级到 `2.5.0` 前暂停旧版写入、轮询和私聊任务，备份数据库。迁移 `0051_telegram_broadcasts` 新增私聊身份、群发批次和投递记录，应用后无法直接在线回退到 `2.4.0`。重新开启私聊任务会继续投递待发批次，回退前请按[版本记录](version-record.md#群发的升级与回退)核对进度。

升级到 `2.4.0` 前暂停写入，停止旧版扫块、轮询和通知进程，成套备份 SQL 数据库和持久 Redis。迁移 `0050_modules_and_lightsail` 新增模块开关、AWS 账号及防重放操作记录，沿用原 Redis 前缀。应用后无法直接在线回退到 `2.3.0`。手工回退前需核对新表中的模块设置、加密 AWS 凭据和云端操作状态。关闭 TRON、商城或充值模块前需处理待核验回执与待到账订单，详见[模块开关与光帆的升级和回退](version-record.md#模块开关与光帆的升级和回退)。

升级到 `2.3.0` 前暂停写入，停止旧版扫块、轮询和通知进程，成套备份 SQL 数据库和持久 Redis。迁移 `0049_usdt_freeze_alerts` 扩展告警类型，沿用原 Redis 前缀。应用后无法直接在线回退到 `2.2.0`。手工回退前需处理待核验回执与待发通知，详见[USDT 冻结提醒的升级与回退](version-record.md#usdt-冻结提醒的升级与回退)。

升级到 `2.2.0` 前请停止旧进程并备份数据库。迁移 `0048_shop_product_layout` 按机器人原有私聊商品顺序分配独立行，下架商品保留位置。迁移后不能直接在线回退到 `2.1.0`。手动回退会删除行列配置，请先导出坐标，详见[商品行列排版版本记录](version-record.md)。

升级到 `2.1.0` 前请停止旧版下单和后台写入，备份数据库及对应的持久 Redis。迁移 `0044` 至 `0047` 增加人工处理状态、自定义预设、商品订阅及排序。旧版轮询不可混跑。应用迁移后不能在线回退到 `2.0.0` 或更早版本。需保留订阅和订单时应保留新结构，详见[升级与回退条件](version-record.md#升级验证与回退)。

升级至 `1.8.0` 需要执行 `0042_price_888_watch`、`0043_price_888_button_presets`。不能在线退回 `1.7.0` 及更早版本。手动回退前需处理新增按钮、预设覆盖、有效输入和待发报价。若需保留 +888 订阅，应保留新版数据库结构并向前修复。详见[版本记录](version-record.md)。

升级至 `1.7.0` 需要执行迁移 `0041_monitor_button_shortcuts`。回退到 `1.6.0` 时需先处理所有直达按钮及有效输入草稿，再停写并回退迁移，具体操作见[版本记录](version-record.md)。

升级至 `1.5.0` 时应用 `0035` 和 `0036`，增加 ID 查询按钮及默认资源阈值，保留已有订阅。此后无法在线切回 `1.4.0` 或更早版本。手动回退前请先备份两项默认阈值并处理全部 ID 查询按钮，详见[版本记录](version-record.md)。

除已核验的兼容扩展外，仅能在线回退到具有相同已应用迁移图的版本。应用 `0034` 后，`1.3.0` 和更早版本均不能在线回退。已有自动充值订单或新金额输入草稿时也不能手动反向迁移 `0034`，须保留账本、通知和 Redis 队列并向前修复。应用 `0033` 后，缺少该迁移的 `1.2.0` 和更早版本均会被拒绝，即使未配置 U 价按钮。优先向前修复。必须恢复旧版本时，停机恢复匹配的应用和成套备份，先核对备份后产生的交易、账本、回执和通知，避免重复处理。手动回退 `0033` 前，用新版处理完待发的行情查询或消息编辑回执，并转换或删除全部 U 价按钮（含停用项）。继续反向迁移可能丢失分机器人目录或私聊标记，回退前须检查所有按钮的自定义文案和二级配置，详见[版本记录](version-record.md)。旧 Redis 的核对与补齐步骤见 [Redis 存储与缓存](../README.md#redis-存储与缓存)。

若目标版本早于正式后台认证，先在反代关闭其公网入口，再执行回退。回退后的旧应用沿用其原有 API 权限。恢复公网前，切换到支持后台权限的版本并重新验证匿名拒绝。

- **升级**会检查目标版本认识当前数据库中已应用的迁移，仅在显式开启维护且计划需要时进入维护流程。
- **回退**切换 Django 和 Vben，继续使用最新的 SQLite 数据和迁移状态。旧版仅缺少 `0055` 至 `0057` 的连续尾部扩展，且前置历史、迁移记录数量、实际索引和可空列均符合定义时，允许保留这些扩展。回退至无法清理预览的旧应用前，须先完成投递或撤销授权以清除待发密文。若设备在未开启监听时已预选摘要或正文，先将其改回隐私，避免旧版开关监听后沿用旧授权。更新器在停止旧后台后再次核验，发现残留时继续运行当前版本。后台设置但尚未由本人确认恢复的设备须先在机器人核对并确认或解绑。已有单发通知记录时禁止跨 `0057` 回退，以免旧版将其当成群发。请保留记录并向前修复。其他未知迁移或待执行迁移均拒绝回退。
- **维护模式恢复**使用停写后的 SQLite 快照。目标启动或检查失败时，托管进程恢复原版本并验证其 HTTP 和数据库可用性。平滑切换期间的在线备份仅供核对和人工恢复，不自动覆盖实时数据库。

Fuwu 的 `stable` 渠道由发行流程管理。实例切换只使用匿名下载接口，对发布渠道没有写权限。当前可选版本以 Fuwu 目录为准。

## 数据卷和诊断

- `/var/lib/bot/data/db.sqlite3` 保存应用数据和 Django 登录会话。`/var/lib/bot/backups/` 保存每次切换前的 SQLite 备份，文件名对应任务 ID。可按实例的备份周期归档这些文件。
- `/var/lib/bot/releases/` 保存已下载的运行版本。停止或重建容器时保留命名数据卷。`docker compose down --volumes` 会删除数据库、备份和版本状态。
- `/var/lib/bot/previous.json` 记录最近一次成功切换的当前版本和上一版本。新任务失败后重启仍可为旧页面提供上一代静态资源。文件缺失或损坏不会阻止当前版本启动。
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
