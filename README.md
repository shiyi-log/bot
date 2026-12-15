# Telegram TRON Bot Template

可二次开发的 Telegram 机器人半成品模板。后端使用 Django 5.2 + Django REST Framework，前端基于 Vben Admin 5.7.0，内置欢迎消息、Telegram 用户/群组 ID 采集、Telegram 个人账号管理、TRON 地址只读监控和管理页面。

## 已实现

- 多机器人独立启停、令牌管理、欢迎文案与 URL 按钮配置
- 机器人可独立开启克隆权限。克隆复制欢迎配置和按钮，新机器人单独配置令牌，并预留收费接口
- Telegram `/start`、`/id`、`/chatid`，首次私聊及新成员入群欢迎
- Telegram 用户与群组公开信息持久化、搜索、分页和列表展示
- 群组成员仅在群组内发言时采集，用户名和姓名随下一次发言动态更新
- TRON 地址合法性校验、TRX/TRC20 USDT 余额、Energy/Bandwidth 资源与最近交易轮询、逐地址错误隔离及单地址检查
- 独立 TRON 扫块器：持久化区块游标，解析 TRX/TRC20 USDT 转账、标准 TRC20 `approve` 授权和 `AccountPermissionUpdateContract` 权限变动并幂等保存（只读）
- TRON 资源变动、合约授权与取消、账户权限变动和 TRC10 转账提醒流；管理页支持类型筛选、搜索、分页和前后快照查看
- Vben 机器人、按钮、用户、群组、群组成员、TRON 地址和运行设置页面
- Vben Telegram 账号管理页：手机号、验证码、二级密码三步登录，续登、状态检查、搜索和本地删除
- Docker 托管实例从 Fuwu 在线升级或回退，切换前备份 SQLite，目标启动失败时自动恢复
- 本地普通 Run 恢复已启用且有可用令牌的机器人轮询，开启 TRON 网络时自动运行扫块器
- 项目专属技能：`skills/telegram-tron-bot/`

## 技术栈

- 后端：Python 3.11+、Django 5.2、Django REST Framework 3.18、django-filter、SQLite（默认）或 MySQL
- Telegram：Telegram Bot API（自研只读 HTTP transport）、Telethon 1.43+（个人账号登录，独立开关控制）
- TRON：TRONGrid HTTP API，只读查询账户余额、Energy/Bandwidth 资源、交易和区块事件；使用 Python 标准库 `urllib`，不执行签名、转账、授权或支付
- 安全与配置：`cryptography`/Fernet 加密机器人令牌和 Telegram 账号敏感字段，`python-dotenv` 加载本地环境变量
- Redis：Django 短期缓存和 TRON 扫块、提醒及待发通知的持久存储
- 前端：Vue 3、Vben Admin 5.7.0、Ant Design Vue、Pinia、Vue Router、Vite、TypeScript
- 前端工程化：pnpm 10.33.0 workspace、Node.js 22.22.0、vue-tsc、Turbo 任务编排
- 质量保障：Django 测试、系统检查、迁移漂移检查、Vben typecheck 与生产构建；普通 CI 使用 GitHub 托管 `ubuntu-latest`，可信 `main` 可用一次性 macOS ARM64 自托管 Runner 做完整验收

## 本地启动

从 Fuwu 下载的发行归档可在解压目录运行 `uv sync --locked` 和 `uv run python manage.py check`。部署时由静态站点托管 `frontend-dist/`，并将同源 `/api` 转发到 Django。

首次运行时按 [`.env.example`](.env.example) 配置 `.env`。新环境可运行两次 `openssl rand -hex 32`，将两个值分别填入 `SECRET_KEY` 和 `CONFIG_ENCRYPTION_KEY`。Django 默认关闭 `DEBUG`。独立生产部署设置 `DJANGO_ENV=production` 和 `DEBUG=0`，启动检查会拒绝生产环境启用调试。本机回环启动时，可用 `DEBUG=1` 由 Django 开发服务器提供管理后台静态文件，并启用客服设置和数据库连接设置的免登录调试模式。

在 Git 检出的仓库根目录运行以下命令，或在 PyCharm 中以普通 Run 运行 `run.py`，脚本参数留空。启动器先完成数据库迁移，再启动 Django 和 Vite。两个服务均绑定回环地址时，Telegram 轮询监督进程也会在同一个控制台启动，并恢复已启用且有可用令牌的机器人轮询。

```bash
python3 run.py
```

`run.py` 调用 `./scripts/start-dev.sh`。默认前端为 `http://127.0.0.1:2000/`，后端为 `http://127.0.0.1:2001/`。首选端口被占用时，启动器会在 `2000–2020` 内为两个服务挑选不同的空闲端口、更新 `/api` 代理并打印实际地址。空闲端口少于两个时，启动器会报错退出。

普通启动以回环 IP 判断是否启动 Telegram 轮询监督进程，支持 `127.0.0.0/8` 和 `::1`。前后端都绑定回环 IP 时，开发启动器把实际选用的两个地址加入 Django 的允许列表，Vite 代理保留前端 Host。生产配置不会追加这些地址。使用 `BACKEND_HOST` 或 `FRONTEND_HOST` 配置其他地址或主机名时，可加 `--with-bot` 显式启动 Telegram 轮询。启动器单独为轮询子进程开启 Telegram Bot API 网络访问。

```bash
python3 run.py --with-bot
```

无参数启动和 `--with-bot` 共用按数据库区分的本机进程锁。同一个库已有启动器负责轮询时，后启动的进程在控制台提示一次并等待。原持有进程退出后，等候进程可以接管。同一个库的轮询只选本地启动器或独立 `run_bot` 其中一种入口。独立命令在本地启动器的锁范围之外。

### 自动启动 TRON 扫块器

在 `.env` 或 PyCharm Run 的环境变量中设置 `ENABLE_TRON_NETWORK=1`，运行 `run.py` 即可自动启动扫块器和资源采样进程。网络未开启时，控制台会说明扫块器为何跳过启动并提示如何开启。也可以在命令行启动时设置。

```bash
ENABLE_TRON_NETWORK=1 python3 run.py
```

扫块器使用「运行设置」中保存的 TRON API Key，未保存时兼容读取原环境变量。节点限流时，常驻扫描保留当前客户端并按退避时间恢复。遇到其他配置或扫块错误时，本地启动器等待 15 秒后重新读取配置并重试。使用同一数据库的本地启动器之间只运行一份扫块任务。对同一个库，选择自动启动或独立运行 `scan_tron_blocks` 其中一种方式。

常驻扫块每轮先读取链头，再根据 Redis 游标和积压量选择待扫区块。没有已保存的游标时，从最新可扫块开始。待扫 1～50 块时，默认每轮最多并行读取 4 块，按高度依次提交，按交易 ID、合约索引和类型去重。本轮成功提交后立即重读链头。无区块可扫或因游标竞争而未提交时，等待 3 秒再开始下一轮。「运行设置」的地址轮询间隔用于 `monitor_tron`。

普通扫块支持 gzip 压缩和未压缩响应。本轮扫到链头时，若 `getnowblock` 返回有效时间戳和完整的非空交易列表，就直接使用这份区块数据。其余情况通过 `getblockbynum` 按高度读取。链头数据只在本轮复用，充值仍独立核对固化交易。

**每轮待扫超过 50 块，直接读取最新可扫块。** 待扫数按「链头高度 − 确认深度 − 下一待扫高度 + 1」计算。例如上次已扫到 100，确认深度为 0，链头为 150 时从 101 继续，链头为 151 时只扫 151，跳过 101 至 150。首次启动、运行中、故障重试、托管重启和 `--once` 使用同一规则。旧环境变量 `BOT_TRON_SCAN_RESUME_ONLY` 不再生效。待到账订单不会阻止跳过。

发生跳过时，扫块器在同一笔 Redis 事务中提交最新可扫块的结果、更新普通游标，并将充值固化检查的起点至少推进到该块。固化高度尚未到达时等待。提交成功后，控制台会给出跳过范围。系统不会自动回补这段历史的提醒或商城凭证。取块失败或确认写入失败时保留原游标。提交结果未知时重读持久游标，下一轮重新判断积压。

零确认模式下，提醒和商城扫块凭证可能来自尚未固化的区块。扫块器当前不会因链重组回撤已处理的事件。自动充值另查固化交易和执行回执，并按最新固化高度独立检查付款窗口。付款窗口内待查超过 50 块时，固化检查直接处理最新固化块，普通游标不受影响。已入队的交易核验和通知继续重试。

资源采样由独立的 `monitor_tron --local-launcher` 执行。运行设置需开启 TRON 监控，配置可用的节点 Key，并初始化持久 Redis。采样先处理从未检查的地址，再按上次检查时间从早到晚轮转。普通地址错误计入检查时间。共享限流会结束本轮，保留被限流及未检查地址的原状态，下轮优先继续。临时数据库错误会在 15 秒后重试。Unix 本机的手动常驻采样与自动采样共用同库锁，后启动者等待接管。首次有效快照只建立基线。手动检查和单次采样仍可独立执行。

### 启动 TRON 通知投递

`python3 run.py --with-tron-notifications` 会启动投递进程并开启该子进程的 Telegram Bot API 网络。投递使用已初始化的持久 Redis，会处理已到期的提醒，包括积压。停止启动器时会同时停止投递。投递进程异常退出时，会在控制台报告，Web 和扫块继续运行。

排查资源提醒时，先在「TRON 地址」确认最近检查成功、采样时间持续更新，再核对「资源监听」是否生效及能量、带宽阈值。权限更新、授权和代币转账需检查扫块日志里的链头、已提交高度和交易时间。最后确认投递进程运行、订阅所属 Bot 已启用且用户已在该 Bot 开启私聊。测试群管理员权限不会改变私聊收件人。

投递进程在批次汇总前逐条打印已发送通知的机器人编号、通知编号、通知人和事件。通知人显示对应机器人的公开昵称和可用的 `@用户名`，缺少两者时显示本地用户编号。发送失败的日志也包含通知人和事件。合并提醒只列实际发送的变动类型，日志省略消息正文、地址、金额和私人备注。

转账和资源提醒统一使用「🔔账户变化」简版，地址单独成行，点击可复制。时间均为北京时间。简版省略备注和每日收支。旧队列或来源数据缺失、不匹配时，投递进程沿用原文，并附上当前订阅的备注（如有）。

「转账监听」接收 TRX 和 USDT 转账提醒。单项提醒标题标明币种和方向，例如「🔔账户变化 → [ TRX 收入 ]」。在交易金额和时间之间依次显示监听地址的「💵TRX可用余额」和「💵USDT可用余额」。只显示核验通过的余额，零余额显示为 0.00。交易金额不带正负号，至少显示两位小数，按实际精度最多显示六位。扫块器仍按北京时间、订阅和币种累计已监听的收支，低于阈值的转账和仅入账模式下的支出也计入，排除自转账和手续费。暂停期间和跳过区块中的转账不补算。

**同笔交易只发一条**。扫块器按订阅和有效交易哈希合并提醒。不同收付款方、TRC10、授权及权限变动在同一条消息内分段列出，共用交易时间和详情按钮。每个段落发送前都会复核所属监听开关。过长时保留完整段落，提示还有多少项可以在详情中查看。不同交易、订阅及独立采样不互相拼接。

同一订阅下，**多资产提醒**只合并交易哈希有效且相同、收付款双方也相同的记录。至少一笔转账符合方向和金额条件，且 TRX、USDT、能量、带宽中至少两项达到各自阈值时，发送「🔔账户变化 → [ 资产收入 ]」或「🔔账户变化 → [ 资产支出 ]」。同币种的达标金额相加，收入带 `+`，支出与资源消耗带 `-`。仅一项达标或自转账时仍按单项发送。

仅当发起人同时开启转账和资源监听，且全部合约都能归属同一对收付款地址时，才会附上成功回执中的能量（`energy_usage`）和带宽（`net_usage`）消耗。收款人不会收到发起人的消耗数据。定时或手动采样的提醒独立发送，即使采样时间与交易时间相同也不会合并。

合并提醒中的「变化时间」取交易所在区块的时间。单项和合并提醒的「可用」显示扫块器查询当时的余额或剩余资源，不能据此还原交易发生时的精确余额。只有查询前后该地址的最新交易哈希和区块高度都与目标交易一致时，才展示查到的可用值。缺失的项目会省略，转账照常提醒。每个区块的回执和可用值查询共用 8 秒请求预算。

在后台「运行设置 → TRON 监控」可以分别设置**默认能量阈值**和**默认带宽阈值**。两项初始值均为 `1`，设为 `0` 时任何非零变化都会触发提醒。比如能量阈值设为 `500`，可用能量增加或减少 500 及以上才会触发。首次通过转账监听或资源监听创建地址订阅时，所有机器人都读取这两个默认值。已有订阅的个人阈值保持不变，追加监听类型、暂停和恢复也不会重置。用户可在「监听阈值设置」单独修改。

「资源监听」统一控制下列提醒，暂停或恢复时一起生效。原有订阅无需重新开启。

| 提醒 | 触发条件与显示内容 |
| --- | --- |
| 能量和带宽 | 首次有效采样静默建立基线。可用量变化达到对应阈值时触发提醒。只有一项达到阈值时，标题标明增减方向，例如「🔔账户变化 → [ 能量 减少 ]」。监听地址上方留一空行。能量和带宽同时达到阈值时合并为一条，依次列出「变动带宽」「变动能量」「可用带宽」「可用能量」。变动量为本次可用量减上次可用量，带 `+` 或 `-`。「变化时间」只显示检测到变化的本次采样时间。 |
| 账户权限 | 扫到成功的权限更新时，与已保存的权限快照比较阈值、签名人、权重和操作范围。签名地址可复制。没有旧快照时标明并展示当前权限。 |
| TRC20 合约授权及取消 | 监听地址发起的标准 `approve` 调用成功时，正额度显示授权，零额度显示取消。主网 USDT 额度显示两至六位小数，其他合约保留原始整数。取消时，监听地址、合约地址和被授权地址各与标签隔一空行，原额度前加负号，例如 `- 111.00 USDT`。 |
| TRC10 代币转账 | 直接的 `TransferAssetContract` 在标题标明收入、支出或自转账，正文显示转账和收款地址、代币 ID 和不带正负号的原始整数数量。自转账只提醒一次。 |

取消授权提醒中的负数表示同一监听地址、合约和被授权地址上一次成功 `approve` 设置的额度，不代表实时剩余额度或扣款。仅在资源订阅生效且额度清零时，扫块器才查找原额度。先按当前区块内的交易顺序查找，找不到时再通过 TRONGrid 只读查询该地址更早发起的交易。每次按时间倒序最多查 3 页，每页 100 笔，同一区块的历史请求共用 6 秒预算。上次已清零、历史区块内多笔授权无法确定先后顺序、查询超时或无法确认时，仍发送取消提醒并显示「原额度未知」。投递重试沿用首次记录的结果。

资源采样由 `monitor_tron` 或手动检查触发，点击「查询地址详情」可打开 TRONSCAN 地址页。其他三类由 `scan_tron_blocks` 读取成功交易触发，不依赖首次采样，也不受能量、带宽、TRX、USDT 阈值或「仅入账」设置影响。所有链上交易提醒均显示交易时间，交易哈希有效时可点击「查询交易详情」前往 TRONSCAN。消息由 `deliver_tron_notifications` 发送。TRC10 不参与商城收款及 TRX、USDT 日统计。

### 个人 Bark 通知

Bark 为可选渠道，默认关闭。部署方在 `.env` 或 PyCharm 运行配置中设置 `ENABLE_BARK_NETWORK=1` 并重启。使用本机启动器或新版 Docker 托管进程时，独立的 `deliver_bark_notifications` 任务会处理个人推送。手动部署可运行 `python manage.py deliver_bark_notifications`。加 `--once` 只处理一批已入队的提醒，不连接个人账号。

1. 在机器人私聊发送 `/bark`，或进入「地址监控 → Bark 通知」。要绑定设备，发送 `/bark <设备密钥>` 或 `/bark https://api.day.app/<设备密钥>`，把占位符替换为自己的值。请勿在群里或以普通客服消息单独发送密钥。绑定后删除含密钥的私聊消息。
2. 点击「测试推送」检查设备。绑定后，本机器人下本人订阅的转账、能量、带宽、权限、授权及 TRC10 提醒会同时发往 Bark。监控继续使用已初始化的持久 Redis 和原有阈值，同一笔交易按订阅合并。推送正文会经过 Bark 官方服务，可能包含地址与金额。Telegram 仍按原队列投递。
3. 要接收本人 Telegram 账号的新私聊提示，部署方还需开启 `ENABLE_TELEGRAM_ACCOUNT_NETWORK=1`，本人在后台完成账号登录，再在 `/bark` 中点「开启私聊提醒」。匹配依据是本人的 Telegram 用户 ID。每个已登录账号只能选择一个 Bark 设备接收私聊提醒。若在 `/notifications` 中关闭了「私聊第三方提醒」，这里也会暂停。提示仅含收到消息的时间，不含发送者、正文或验证码。仅处理在线期间新收到的真人私聊，不读历史、不标记已读，不提醒自己发出的消息、群组、频道、机器人或系统通知。
4. 可暂停、恢复、关闭私聊提醒或确认解绑。重新发送绑定命令可更换设备，旧任务不改投新设备，新设备需重新开启私聊提醒。已经发出的请求无法撤回。卸载或回退前应先关闭 Bark 任务。

### 通知管理与私聊提醒

在自己的机器人私聊中发送 `/notifications`，或让管理员在「按钮设置」添加「通知管理」模块，放在消息按钮或底部键盘。每人可按机器人分别开关 TRX / USDT 转账、TRC10 转账、能量与带宽、合约授权与取消、账户权限变更、私聊第三方提醒。无需连接个人账号就能管理地址提醒。

- 关闭其中一项保留地址、阈值和监听状态，待发交易逐项过滤。关闭能量与带宽后，转账提醒也会隐藏本笔资源消耗。重新开启只提醒之后的新事件。已开始的外部请求无法撤回。
- 私聊总开关本身不会授权外发。它只控制主动开启的渠道。关闭后取消待发私聊提醒，保留渠道选择。商城入账回执、客服和用户主动发起的查询不受影响。

#### 接收自己 Telegram 账号的新私聊提醒

1. 管理员在 [@BotFather](https://t.me/BotFather) 开启 [Secretary Mode](https://core.telegram.org/bots/features#business-bots)，应用数据库迁移，配置持久加密密钥。开启 `ENABLE_TELEGRAM_NETWORK=1` 和 `ENABLE_PRIVATE_NOTICE_NETWORK=1`，重启机器人轮询和投递进程。此路径无需后台登录个人账号，不需要 Telegram 登录验证码、密码或 Session。
2. 用户在 Telegram 设置的 Chat Automation 中连接机器人，只选择愿意授权的私聊。通知无需代回复、标为已读或删除消息权限。已连接但机器人未显示连接时，可在确认轮询运行后重新连接。
3. 在与机器人的私聊中发送 `/notify`。选择一个渠道，按提示发送 `/notify bind <渠道> <密钥或绑定码>`。仅向可信机器人发送完整命令，随后删除含密钥的消息。每个渠道仅绑定一个目标。换绑会移除旧目标和投递记录。
4. 点击「发送测试通知」，核对接收方。测试只发固定消息。选择隐私、摘要或正文，再确认同意，才会发送后续新私信提醒。各渠道独立确认。隐私仅提示有新私信，摘要包含显示名、北京时间与消息类型，正文模式再附最多 1000 字的文字或媒体说明。不会发送附件。请在启用前核对第三方的数据处理方式和接收范围。
5. 使用 `/notify include 紧急 订单`、`/notify exclude 广告` 设置包含和排除词，每组最多 10 个，排除优先。`/notify quiet 22-8` 表示按北京时间从 22 点到次日 8 点免打扰。用 `off` 替换参数可清除该项。更改规则会取消旧的待发通知。
6. 在 `/notify` 中查看记录、暂停、解绑或清除。Telegram 断开连接会清除渠道、规则和队列。重新连接或变更授权范围后需重新确认。仅处理新收到的普通私聊内容，跳过本人发出、机器人、受保护内容以及编辑、删除事件，不读取历史。

| 渠道 | 用户绑定参数 | 部署配置 |
| --- | --- | --- |
| `bark` | Bark 设备密钥 | 另设 `ENABLE_BARK_NETWORK=1`，使用 Bark 官方服务 |
| `pushplus` | 独立消息令牌 | 使用 PushPlus 微信文本通道，先核对平台转发规则 |
| `email` | 管理员单独分发的绑定码 | `PRIVATE_NOTICE_EMAILS` 加上 `PRIVATE_NOTICE_SMTP_HOST`、`PRIVATE_NOTICE_SMTP_PORT`（默认 465）、`PRIVATE_NOTICE_SMTP_USER`、`PRIVATE_NOTICE_SMTP_PASSWORD`、`PRIVATE_NOTICE_SMTP_FROM`，使用 SMTP over TLS |
| `webhook` | 管理员单独分发的绑定码 | `PRIVATE_NOTICE_WEBHOOKS` 配置 HTTPS 接收端，接收 JSON POST，按 `event_id` 去重 |

邮箱与 Webhook 分别使用 JSON 对象将专用绑定码映射到确切收件地址或 HTTPS URL。绑定码应随机生成，使用 16 至 64 个字母、数字、下划线或短横线，按密钥保护。不要让不同接收方共用绑定码。替换映射中的目标会使原绑定失效，需重新绑定确认。所有进程使用同一数据库、密钥和渠道配置，不要将真实配置提交到仓库。

本地启动器和新版托管环境按开关启动独立投递进程。也可分别运行 `uv run python manage.py run_bot` 和 `uv run python manage.py deliver_private_notices`。后者支持 `--once` 和禁网清理 `--prune-only`。停用进程前应清理或撤销待发消息，停机期间数据库不会自行清理。后台「Telegram 管理 → 私聊通知」显示统计，渠道受理成功无法证明手机收到推送。详见[接口和重试约定](docs/backend-api.md#private-notices)。

### 调试与手动启动

启动器用中文报告迁移、实际选择的地址和退出状态。可用 `run.py --debug` 增加端口选择、子进程 PID 和后台任务批次的终端日志。Django 的调试模式由 `DEBUG` 环境变量控制。Django 与 Vite 的原生输出继续显示在同一终端。`BACKEND_PORT` 和 `FRONTEND_PORT` 可指定范围内的首选端口，也可以按下面的命令分别启动两个 Web 服务。

```bash
uv sync
uv run python manage.py migrate
uv run python manage.py runserver 127.0.0.1:2001
```

另开终端：

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm --filter @vben/web-antd dev --host 127.0.0.1
```

手动启动时访问 `http://127.0.0.1:2000/`。如果手动更改了 Django 监听地址，启动 Vite 时设置 `BOT_DEV_BACKEND_URL` 为对应的后端 URL。

### 在运行设置录入数据库连接

打开「运行设置 → 数据库与 Redis 连接」，可录入 MySQL 连接 URI 和 TRON Redis 连接 URI。本机回环启动器可直接录入，独立部署使用 Django 超级管理员会话。保存后的页面仅显示配置状态。要更新连接，重新填写完整 URI。

连接写入仓库根目录的 `.runtime-connections.json`，文件权限为 `0600`。显式传入进程的 `DATABASE_URL` 和 `TRON_REDIS_URL` 优先，在页面上显示为部署管理。页面保存的设置优先于 `.env`。清除 MySQL 连接后使用 SQLite。清除 TRON Redis 连接后，按 `REDIS_URL` 的现有配置回退。

页面保存时检查 URI 格式。停止旧服务并重新启动 Bot 的 Web 和后台进程后，统一使用保存的连接。用 `run.py` 启动时，开发期间修改 Python 代码也需要重新启动这组进程。单独运行 `manage.py runserver` 时可使用 Django 的代码自动重载。切换已有数据库前，先按下文迁移数据并保留原 Redis 前缀。若连接填写有误导致应用无法启动，停止进程，将 `.runtime-connections.json` 移到权限受限的位置，再从 `.env` 或启动环境恢复连接。Fuwu 托管实例在托管配置中管理连接。

### MySQL 配置

本地启动器和独立 Django 部署支持 MySQL 8.4。准备使用 InnoDB、`utf8mb4` 字符集且启用严格 SQL 模式的数据库，将 `DATABASE_URL` 写入本地 `.env`。数据库账户需能在该库执行 Django 迁移。未配置 `DATABASE_URL` 时使用 SQLite。 [Django 数据库文档](https://docs.djangoproject.com/en/5.2/ref/databases/#mysql-notes)

```dotenv
DATABASE_URL=mysql://bot:replace-with-url-encoded-password@127.0.0.1:3306/bot
```

用户名或密码含 `@`、`#`、`/` 等 URL 保留字符时，先进行百分号编码。安装 `mysqlclient` 需要编译工具、MySQL 客户端开发库及 `pkg-config`。 [mysqlclient 安装说明](https://pypi.org/project/mysqlclient/)

```bash
uv sync --locked --extra mysql
uv run --no-sync python manage.py migrate
uv run --no-sync python run.py
```

全新 Redis 命名空间按下文运行 `import_tron_redis` 初始化。Fuwu 托管容器的在线升级与回退使用 [SQLite 快照流程](docs/managed-deployment.md)。

#### 将已有 SQLite 实例迁到 MySQL

停止服务并备份 SQLite。使用同一套凭据加密设置及原有 `TRON_REDIS_PREFIX`，使已保存的凭据可解密，扫块继续使用原 Redis 游标。SQLite 使用自动生成的前缀时，可先读取当前值，再把它显式写入 `.env`。

```bash
DATABASE_URL='' uv run --no-sync python manage.py shell -c 'from django.conf import settings; print(settings.TRON_REDIS_PREFIX)'
```

在 MySQL 配置生效且目标库为空的情况下，执行以下命令复制业务数据。导出文件包含业务配置，放在权限受限的目录中。`SQLITE_NAME` 可指定备份后的 SQLite 副本。

```bash
umask 077
transfer_dir=$(mktemp -d)
DATABASE_URL='' uv run --no-sync python manage.py migrate
DATABASE_URL='' uv run --no-sync python manage.py dumpdata auth.Group --all --natural-foreign \
  --natural-primary --output "$transfer_dir/groups.json"
DATABASE_URL='' uv run --no-sync python manage.py dumpdata --all --natural-foreign \
  --exclude contenttypes --exclude auth.permission --exclude auth.group --output "$transfer_dir/bot.json"
uv run --no-sync python manage.py migrate
BOT_GROUPS_FIXTURE="$transfer_dir/groups.json" BOT_DATA_FIXTURE="$transfer_dir/bot.json" \
  uv run --no-sync python manage.py shell <<'PY'
import json
import os
from pathlib import Path

from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction

groups_fixture = Path(os.environ["BOT_GROUPS_FIXTURE"])
group_names = {row["fields"]["name"] for row in json.loads(groups_fixture.read_text(encoding="utf-8"))}
with transaction.atomic():
    group_names.update(Group.objects.values_list("name", flat=True))
    call_command("loaddata", str(groups_fixture))
    missing = group_names - set(Group.objects.values_list("name", flat=True))
    if missing:
        raise CommandError(f"MySQL 无法区分这些组名 {sorted(missing)!r}，请在 SQLite 副本中重命名后重新导出。")
    call_command("loaddata", os.environ["BOT_DATA_FIXTURE"])
PY
```

组按名称与目标库预建的角色组合并，用户和业务记录保留原主键。遇到 MySQL 排序规则下等同的不同组名时，本次导入会回滚。核对组成员、角色、机器人、地址、订阅和原 Redis 游标后启动服务。确认备份可恢复后，按本地凭据文件的保管方式处理导出文件。

### Redis 存储与缓存

TRON 常驻扫块和通知投递使用支持持久化的 Redis。在本机开发时，可在确认 `2020` 已登记给本项目且空闲后启动 Redis。

```bash
docker run --name bot-redis --publish 127.0.0.1:2020:6379 \
  --volume bot-redis-data:/data redis:7.4-alpine redis-server \
  --appendonly yes --appendfsync always --maxmemory-policy noeviction
```

在 `.env` 中配置持久库地址和独立前缀。按需配置 `REDIS_URL` 以启用仪表盘与监控地址缓存。

```dotenv
REDIS_URL=redis://127.0.0.1:2020/0
REDIS_CACHE_KEY_PREFIX=telegram-tron-bot:local
TRON_REDIS_URL=redis://127.0.0.1:2020/1
TRON_REDIS_PREFIX=telegram-tron-bot:local
```

升级时先停止轮询、扫块、地址监控和通知进程，暂停商城审核，备份 SQL 数据库和对应的 Redis 命名空间。用新版本执行数据库迁移和 Redis 导入，完成索引核对后再启动服务。导入命令一并保存旧游标、转账、提醒和待发通知。新库也执行这两个命令以初始化存储。

```bash
uv run python manage.py migrate
uv run python manage.py import_tron_redis
```

**升级旧版 Redis 索引**　在已初始化的命名空间运行 `uv run python manage.py repair_tron_indexes`，默认只预览。核对输出中的缺失索引、冲突记录编号和缺少链上凭证的待审核申请编号。确认已停写并备份后，手动运行 `uv run python manage.py repair_tron_indexes --apply`，再预览一次。

- 命令只从已保存的事件和链上提醒补齐缺失索引。保留原键和全部历史编号。每批最多提交 100 组，中断后可重复运行。跨页汇总编号所需内存随历史记录数增长。
- 无论是否存在待审核申请，命令都会校验事件编号和凭证字段。同笔交易中任一来源格式无效时，预览和执行都会报告并跳过该交易的事件索引，保留已有索引。若告警编号不符，命令跳过可识别的同键告警组。人工核对并处理异常来源后可重跑。
- 旧版混合大小写的交易哈希可能无法直接查到。先完成核对和补齐，再重放旧区块或审核历史凭证。来源冲突的记录交人工核对，不自动选择入账依据。
- 未采集到的区块没有可补的来源。命令不会重扫、修改游标、账本或通知，也不会补发消息。需要恢复时使用同一时间点的 SQL 和 Redis 备份。 [索引契约](docs/backend-api.md#tron-redis-storage)

持久记录无自动过期。部署使用带持久卷和备份的私有 Redis，凭据留在环境变量或配置文件中。数据恢复使用与 SQLite 配置相配的 Redis 备份。Redis 未初始化或不可用时，扫块器和通知进程等待或报错，游标不会推进。 [Redis 持久化](https://redis.io/docs/latest/operate/oss_and_stack/management/persistence/)

需要减少通知历史占用时，备份对应的 Redis 命名空间后，可手动运行 `uv run python manage.py prune_tron_notifications --days 30`。命令从已初始化的持久库清理超过保留期的已结束通知及过期机器人退避，保留待发通知、通知去重索引及链上历史。 [保留和恢复规则](docs/backend-api.md#tron-redis-storage)

`REDIS_URL` 对应的仪表盘统计缓存 10 秒，监控地址缓存 60 秒。监控地址缓存可用 `uv run python manage.py warm_tron_address_cache` 手动重建。扫块时实时读取数据库中的有效地址及订阅设置，并将每块的游标、命中记录和待发通知一并提交到 Redis。

## 机器人与监控

在管理后台的“机器人管理”页面录入、替换或清除令牌。保存后由后端加密，页面只显示配置状态和来源。已有机器人可以继续使用原令牌环境变量。数据库令牌优先，清除后会回退到仍有效的环境变量，无法解密已保存的令牌时该机器人不会启动。

在「机器人管理」通过「启动」和「停止」保存 `enabled`。轮询监督进程启动时读取数据库，恢复所有已启用且有可用令牌的机器人，跳过已停用的机器人。旧库中已经保存为启用的机器人也会恢复。程序退出只停止本次运行的线程，数据库中的启停状态会保留。常驻进程约每 2 秒读取一次配置，没有可运行的机器人时继续等待。在页面点击「停止」或替换令牌时，已开始的请求或更新处理可能先完成。页面显示已保存的启停状态，控制台记录实际轮询状态。

每次开始常驻轮询时，机器人通过 Telegram `getMe` 获取公开身份，常驻期间约每 5 分钟同步一次。机器人列表显示同步到的 Telegram 显示名、`@用户名` 和 Telegram ID，并保留本地别名。列表可见时约每 10 秒读回已保存的信息。停用机器人保留上次资料，重新启用时自动同步。

首次 `getUpdates` 成功返回后，即使结果为空，普通 Run 控制台也会打印启动成功日志，包含本地编号和 Telegram 公开身份。公开机器人 ID 也用于区分更新来源。首次身份查询或轮询失败沿用原有重试。运行中的资料同步失败时保留上次结果，消息轮询继续。`--once` 仍直接请求一批更新。

控制台记录页面启停保存、实际启动、停止请求、令牌变更触发重启和实际退出。没有可轮询的机器人时，轮询进程输出警告并等待配置。消息处理日志用单行中文显示会话类型、发送者显示名、可用的 @用户名和 Telegram 用户 ID，以及命令、消息类型或所点击的按钮、发送成功的回复数和耗时。匿名或以频道身份发送时，使用 Telegram 提供的发送方会话名称。日志省略令牌、消息正文、媒体标识和会话 ID。通过 `--debug` 或 `run_bot --verbosity 2` 可查看包括空轮询在内的批次耗时、更新和回复数量。

迁移 `0026` 将旧机器人与用户的关联统一标记为已私聊，包括仅在群里出现过的旧用户，升级后不补发首次欢迎。新关联按机器人独立记录首次有效私聊。群里发言或入群不会消耗首次私聊机会，自己入群只计一次。欢迎开启时仍可发送 `/start` 或 `/start referral`。机器人知道自身用户名时，仅处理未指定目标或发给自己的命令。

轮询进程持久化更新处理和回复进度。重放不会重复增加用户、群组或成员计数，部分发送失败时会继续处理尚未确认的回复。超时或进程中断可能使 Telegram 已接收的那一条回复再次发送。状态、保存周期和失败语义见[后端 API 契约](docs/backend-api.md#runtime-boundaries)。

机器人令牌使用 `CONFIG_ENCRYPTION_KEY` 加密。所有环境必须设置 `SECRET_KEY`，关闭 `DEBUG` 时同时要求 `CONFIG_ENCRYPTION_KEY`。显式开启 `DEBUG` 的开发环境可在缺少 `CONFIG_ENCRYPTION_KEY` 时按旧规则从 `SECRET_KEY` 派生。TRON API Key 可在“运行设置”中录入，或使用配置的环境变量作为兜底。直接运行 Telegram 或 TRON 管理命令仍需显式开启相应网络环境变量，并提供所需凭据。

`SECRET_KEY` 管理 Django 签名，`CONFIG_ENCRYPTION_KEY` 管理已保存的令牌和账号凭据。若数据库原来使用 `SECRET_KEY` 派生加密密钥，先将**原签名密钥的精确值**配置为 `CONFIG_ENCRYPTION_KEY`，确认旧凭据可读取后再独立更换 `SECRET_KEY`。恢复数据库时保留与密文对应的 `CONFIG_ENCRYPTION_KEY`。更换加密密钥时，需安全地重新加密或重新录入对应的凭据。

```bash
ENABLE_TELEGRAM_NETWORK=1 uv run python manage.py run_bot
ENABLE_TELEGRAM_NETWORK=1 uv run python manage.py run_bot --bot-id 2
ENABLE_TRON_NETWORK=1 uv run python manage.py monitor_tron
ENABLE_TRON_NETWORK=1 uv run python manage.py scan_tron_blocks --once
ENABLE_TELEGRAM_NETWORK=1 uv run python manage.py deliver_tron_notifications
ENABLE_TELEGRAM_NETWORK=1 ENABLE_TRON_NETWORK=1 uv run python manage.py process_private_messages
```

个人 Telegram 账号登录需要另外配置 `TELEGRAM_API_ID`、`TELEGRAM_API_HASH` 或运行设置中的对应值，并显式开启 `ENABLE_TELEGRAM_ACCOUNT_NETWORK=1`。账号会话、验证码哈希和 API Hash 使用上述凭据加密设置保存。接口返回公开身份、状态和脱敏预览。测试使用假 Telegram 客户端。

独立 `run_bot` 默认并发运行全部已启用且有可用令牌的机器人。`--bot-id` 可重复指定范围，`--once` 只读取当前配置并获取一批更新。两个选项均要求 `ENABLE_TELEGRAM_NETWORK=1`。

「运行设置」按单列展示。Telegram API、TRON 监控和数据库与 Redis 连接分别保存。提交一张卡片时，其他卡片的输入不会被校验、提交或清空。可配置 TRON API 地址并追加 API Key，页面仅显示已保存密钥的脱敏预览。未保存时仍按旧配置读取环境变量，默认是 `TRONGRID_API_KEY`。界面不再编辑变量名。首次追加后只使用数据库内的密钥。两处都支持空白、逗号或分号分隔，也支持中文逗号和分号。客户端每次发起请求轮换到下一把可用 Key，遇到 HTTP 401 暂时跳过被拒绝的 Key 并尝试下一把。

需要 API Key 鉴权的自定义节点应配置最终的 TRON API 地址。密钥随发往配置端点的初始请求发送，重定向请求会省略该密钥头。

HTTP 429 或带有效 `Retry-After` 的 HTTP 403 会暂停当前客户端发起新请求，已发出的请求可能继续完成。客户端接受秒数或 HTTP 日期，429 没有有效等待时间时使用有上限的指数退避并加入随机抖动。等待结束后优先使用轮换中的下一把可用 Key。同一 TronGrid 账号下的 Key 共享限流额度。

`scan_tron_blocks --confirmations N` 可设置落后链头的区块数，默认为 0。`--fetch-workers` 控制取块并发数，接受 `1` 到 `4`，默认为 `4`。常驻模式也用该值限制每轮处理的区块数。`--once` 以初次采样的链头减去确认深度作为固定上限，可分批处理到该高度，`--batch-size` 仅限制 `--once` 的总提交数量。遇到节点限流时，`--once` 报错退出。

`monitor_tron` 每轮读取开关、密钥、节点和轮询间隔。关闭监控或暂缺密钥时按当前间隔等待，恢复配置后自动继续。正在进行的一轮可以完成。手动检查和定时资源采样都要先确认持久 Redis 已初始化。存储不可用时，手动检查返回 `503`，单次命令失败退出，常驻任务等待下一轮。单个地址的节点错误会保留上次有效数据和资源基线。

`monitor_tron` 首次保存资源基线，后续 Energy/Bandwidth 快照变化会写入 Redis 提醒流。满足订阅阈值的转账和资源变动会加入 Redis 待发队列，由 `deliver_tron_notifications` 发到订阅者在对应机器人的私聊。TRON 功能仅进行只读查询，不包含私钥、签名、转账、链上授权或支付执行。

按钮设置、用户、群组、群组成员均按当前机器人展示，按名称和本地编号区分同名副本。编辑或删除按钮会核对原机器人及打开页面时的版本。提示按钮已移交、删除或修改时，刷新列表并核对当前内容后重试。机器人、监控地址和运行设置只提交实际修改的字段。多人修改同一字段时仍以最后一次成功写入为准。

在「按钮设置 → 新增按钮」可选自定义菜单、自定义链接、地址监控、实时 U 价、通知管理、查询用户 ID、查询群组 ID、查询频道 ID、个人中心、充值、余额明细、我的订单、商城、欢迎消息或机器人克隆，再用「显示位置」选择「消息按钮」或「底部键盘」。个人中心、充值、余额明细、我的订单和商城只在私聊中显示。首次私聊欢迎和 `/start` 直接携带已启用的底部键盘，不再额外发送一条菜单。没有配置可用底部键时，沿用原有消息按钮。群组欢迎仍使用消息按钮。按下底部按键会发送按键文字，机器人随后执行对应功能或回复配置的链接。

在新增或编辑弹窗选择「上级键盘或按钮」。一级入口选 `/start`，子项可挂在本机器人任意非链接按钮下。例如先新建「查询工具」自定义菜单，再把「查询用户 ID」「查询群组 ID」的上级设为「查询工具」。每层可重复使用相同行列，启用的底部按键文字在同一机器人内仍须唯一。子菜单提供「↩️ 返回上级」，私聊发送 `/start` 可直接回首页。删除上级前请先移动或删除下级。

要在私聊中直接打开监控功能，在「按钮类型」里选「转账监听」「资源监听」「gram地址监听」「888价格监听」「监听阈值设置」「地址管理」或「Bark 通知」。例如把「资源监听」设为「底部键盘」，上级选 `/start`，用户点击后就能直接输入 TRON 地址。也可以把「地址管理」设为「消息按钮」，挂到「个人中心」下。无需先创建「地址监控」按钮。

直达按钮和原「地址监控」菜单的二级按钮分别配置。用户等待输入地址、阈值或备注时，可以直接点击当前底部键盘上的其他监控功能切换操作。直达按钮的回调文案默认加在功能提示之前，可用 `{content}` 指定提示的位置。`gram地址监听` 和 `888价格监听` 沿用现有输入提示，暂不创建订阅。

选择机器人后，可用「显示底部键盘」和「显示消息按钮」两个开关控制整体显示。关闭会保留配置和各按钮的启停状态，重新打开后恢复已启用的按钮。按钮设置保存后无需重启。每次点击读取当前按钮和二级配置，机器人总开关由常驻轮询约每两秒刷新。键盘布局在下一条可携带键盘的私聊回复里更新或收起，不覆盖业务菜单。发送 `/start` 可立即刷新。已发送的历史消息保留原样。

在按钮的「编辑」中分别填写按钮文字和回调文案。回调文案留空使用默认回复，支持用一次 `{content}` 嵌入原文。省略占位符时，地址监控和欢迎入口使用自定义文案，钱包、商城及克隆等入口保留实时数据或确认提示。直接打开网址的消息按钮没有回调。回调文案不改变首次欢迎和 `/start` 的欢迎模板。

地址监控、个人中心、商城和机器人克隆提供二级按钮预设，可调整文字、行列和启用状态，也可恢复默认。停用后再点击旧消息中的对应入口会收到提示。开启克隆权限后，可用「添加克隆键盘」快捷创建私聊入口。

- **地址监控** 在私聊打开「地址监听」，选择「转账监听」或「资源监听」并发送 TRON 地址，即可开启对应订阅。每位用户在每个机器人下最多保存 10 个地址。通过「地址管理」可以编辑私有备注、切换仅入账或收支双向提醒、暂停、恢复或删除订阅。用「监听阈值设置」选择地址和指标。转账金额达到阈值时提醒，可用能量或带宽的增减达到阈值时也提醒。`gram地址监听` 和 `888价格监听` 保留输入提示。发送 `/monitor <TRON地址>` 可继续查询最近一次成功监控的 TRX、USDT 和快照时间。
- **实时 U 价** 在消息按钮、底部键盘或私聊输入「实时 U 价」「U价」打开。私聊和群聊均可发送 `/uprice`。默认显示买入 USDT 时的人民币参考价，点「卖出 USDT」切换方向。点「全部」「银行卡」「支付宝」「微信」原地筛选，再次点击可刷新。每次显示欧易对应盘口中符合条件的前 10 条挂单和北京时间。
  - 发送 `/uprice 1000` 或 `/uprice 卖出 1000`，按当前列表首条单价计算 1,000 元人民币对应的 USDT 数量，保留两位小数。未填金额时显示 0。挂单有各自的成交限额和条件，换算仅供参考。
  - 机器人按需读取[欧易公开 C2C 盘口](https://www.okx.com/zh-hans/p2p-markets/cny/buy-usdt)。买入看商家卖单，卖出看商家买单。金额和筛选在本地处理，不向欧易发送用户信息，不下单。开关 `ENABLE_USDT_PRICE_NETWORK` 默认跟随机器人网络，设为 `0` 可单独关闭。每个方向在轮询进程内复用 10 秒，获取失败后等待 3 秒再接受新查询，不用过期报价补缺。
- **个人中心** 显示本人资料、监听地址数、商城余额和订单数。下方可打开「我的钱包」「充值」「余额明细」「我的订单」。钱包显示双币余额和待到账笔数，并提供充值记录与进度刷新。
- **充值** 选择币种并输入金额，按订单精确金额转账，系统确认后自动入账并发送私聊通知。可单独配置，无需上架商品。
- **余额明细** 查看 TRX、USDT 可用余额和带正负号的流水。入账附充值订单号，订单扣款附商品、数量和订单号。未入账的订单只出现在充值记录中。
- **我的订单** 按下单时间从新到旧查询本人订单。点击订单号查看下单时的商品、单价、数量和实付金额，点击「刷新状态」查询交付结果。
- **商城** 在私聊浏览商品、用已有储值余额下单，并查看自己的订单和充值记录。
- **欢迎消息** 使用该机器人当前启用的欢迎文案，并按点击者填充模板。
- **机器人克隆** 在私聊确认后复制欢迎配置和按钮，创建默认停用的副本。同一用户对同一原机器人只保留一个现存副本，由管理员另行配置令牌和启用。

机器人列表的“克隆”操作只复制欢迎配置和按钮。克隆保留键盘层级、二级布局和回调文案，不复制用户、群组、令牌或余额。副本默认停用，在编辑中填写独立机器人令牌并启用，已运行的常驻轮询会自动接管。`POST /api/bots/{id}/clone/` 已预留 `billing_plan` 字段和计费状态返回，当前不执行收费或支付。

### 商城配置和自动充值

1. 升级前停止旧进程，备份数据库和对应的持久 Redis。执行 Django 迁移并按上文初始化持久 Redis。运行设置中配置可信的 TRON 主网 HTTPS 节点和 API Key，节点须支持 `/walletsolidity` 查询。自定义节点还要支持读取高度 0 的主网创世块。
2. 本地通过 `ENABLE_TRON_NETWORK=1 python3 run.py --with-bot` 启动，或分别运行 `run_bot`、`scan_tron_blocks`、`process_private_messages` 并显式开启相应网络开关。托管环境需同时启用 Telegram 与 TRON。仅启动网页、轮询或普通地址提醒投递无法完成整个流程。
3. 在「按钮设置」启用目标机器人的「充值」或「商城」入口。通过员工超级管理员登录「充值管理 → 收款设置」，核对机器人身份和专用 TRON 主网收款地址后启用。无需把收款地址添加为普通监控订阅。更换或停用地址只影响新订单，请保留接收旧订单款项的能力。
4. 用户在私聊打开「充值」或发送 `/shop_recharge`，选择 TRX 或 USDT（TRC20），10 分钟内输入最多两位小数的正金额。每单有独立订单号和 30 分钟付款期。最多同时保留 10 笔有效待到账订单。点击「刷新进度」只查单。
5. 例如输入 100 USDT 后，若订单显示 100.0037 USDT，应在截止时间前让**单笔链上实际到账金额**等于 100.0037 USDT，系统也会入账 100.0037 USDT。交易所提现请核对扣费后的到账金额及可保留的小数位。支持普通 TRX 直接转账和标准主网 USDT 的直接 `transfer`，不按付款地址认领。请勿使用内部转账、合约批量分发、拆单、舍入或重复支付。
6. 系统按订单地址、币种、精确金额和链上时间匹配。扫块发现候选后，等固化交易和回执通过核验才记入本机器人下的余额。已发现的款项只要按时上链，确认较晚也能自动入账。交易所受理时间不算上链时间。错币、错额或过期后才上链的转账无法凭订单自动归属。
7. 余额、流水、订单和待发通知一并提交。Telegram 私聊通知失败会自动重试，可在「充值管理」查看状态和失败原因。网络超时且 Telegram 已接收时，可能再次收到同一订单的通知，余额只增加一次。用户可从充值记录或余额明细核对订单。旧交易哈希仅可查询本人已有记录，历史待审核申请在当前控制台「充值管理」的详情中核对凭证、通过或驳回。

本机免登录控制台可直接打开「充值管理」查看充值记录、明细和到账通知。正式环境沿用后台统一登录，充值页无需再次登录。复核历史申请和修改收款地址仍需相应的员工权限。旧 Django 管理后台已移除收款地址和充值申请入口。自动充值单只读。充值详情打开期间，待到账及待通知状态每 10 秒刷新，切换到后台或关闭详情即暂停。

「充值管理」和「商城订单」可按币种和北京时间创建日期筛选，汇总覆盖筛选后的全部页。充值仅计已入账金额，订单统计已支付和已交付总额。详情可核对关联流水。员工超级管理员在「用户列表」选定机器人后可查看该机器人当前身份下的 TRX、USDT 可用余额，未建钱包显示 0，未绑定机器人身份显示「—」。

升级后请勿按旧消息中的收款地址直接转账。未付款的用户请重新创建订单。已经按旧提示转账的用户请勿重复付款，可在充值记录中核对旧申请，没有记录时请联系客服核实。

**跳过区块后的人工核对**　两条扫描路径都错过的交易不会自动入账。收到跳过警告后，按日志高度范围和订单付款窗口核对链上转账、后台充值记录与余额流水。普通扫块跳过时还要核对此前尚未入账的订单，因为固化检查原先可能落后于普通扫块。先确认已发现交易的核验结果，避免重复入账。漏单交由人工处理，后台不提供自动订单手工入账入口。

同一收款地址和币种下，已分配的金额永久保留，防止迟到款项落到新用户。系统优先使用四位小数，用完后逐步增加至六位。同一输入金额有 9,999 种尾数，耗尽后提示改用其他输入金额。商城只接受主网标准 USDT 合约，普通地址的 `TRON_USDT_CONTRACT` 设置不影响充值。

商品仍在 Django 管理后台配置。价格以最小单位填写，`1000000` 代表 1 TRX 或 1 USDT，库存留空表示不限。用户确认购买后，储值扣款、扣库存、写订单和流水一起提交。充值不会代替用户确认购买。员工超级管理员可在「商城订单」查单并在实际交付后标记交付。

### 查询 Telegram ID

- **查询用户 ID** 会显示自己的 ID。在私聊也可以点「选择用户」查询分享的用户。
- **查询群组 ID** 在群里显示当前群的 ID。私聊中点「选择群组」，确认分享后即可复制群 ID。
- **查询频道 ID** 在私聊中点「选择频道」。选择完成后恢复当前机器人原有的底部键盘。
- 无需先点按钮，私聊转发带来源的消息或分享带 Telegram 用户 ID 的联系人即可自动查询。只展示 Telegram 提供的 ID。转发普通群成员发言时，可能只能查到发言人。隐藏来源时会提示重新选择。

私聊中带转发来源的文字、图片和其他媒体用于查询 ID，不会作为普通消息转交客服，也不会执行其中的命令或填写监听地址。正在输入充值金额时会提示直接输入或取消。管理员引用客服消息或已点「回复用户」时，可转交的文字和媒体仍优先回复给用户。原生选择器回执不会发给用户或消耗客服草稿。

### 私聊客服和 TRON 实时查询

在「机器人管理 → 客服设置」为选中的机器人添加一个或多个管理员 Telegram 私聊 ID。使用 `run.py` 以默认回环 IP 启动 Django 和 Vite 时，调试环境可直接打开并保存客服设置。非调试运行及带代理转发标头的请求使用 Django 超级管理员会话。管理员先在 Telegram 打开该机器人并发送 `/start`，才能收到客服消息。清空名单会关闭该机器人的转发。

用户在私聊中单独发送一个有效 TRON 地址，会收到一条「🔔账户查询 → [ TRON ]」。各字段之间空一行，查询地址和签名地址各自另起一行，点击可复制。

- 卡片列出账户类型、创建时间、最后活跃时间、TRX 和 USDT 余额，以及本人质押的 TRX 总额。自有质押包含向外委托的部分，排除他人委托给该地址的部分。能量、质押带宽、免费带宽分别显示可用量与上限。
- 普通账户配置了多组 Active、多个签名地址或大于 1 的阈值时标为「多签账户」。每组权限单独列出名称、阈值和各签名地址的权重。某组阈值为 1 时，单个签名就可能满足该组要求。权限过多时可点「链上查询详情」查看完整信息。
- 从最近 20 条指定 USDT 合约记录和最近 200 条账户操作中筛选已确认转账，按时间合并展示最多 5 笔。USDT 收支笔数仅统计本次查得的转账，自转单列。委托等操作较多时可能漏掉较早的 TRX 转账。点击金额打开单笔详情，点「查询转账记录」查看更多。

普通文字和常用媒体可转给客服，匹配到底部键盘的文字执行按钮功能。管理员可以引用客服标题或消息副本，也可以点击「回复用户」发送下一条回复。群组继续走原有命令和欢迎规则。

`process_private_messages` 分开处理客服待发、实时查链和商城充值到账通知。显式运行 `python3 run.py --with-bot` 会同时启动这个进程并处理已有待发任务。仅靠双回环自动轮询时不会启动它，仍可使用独立命令。Unix 本机的启动器和独立常驻命令按数据库互斥，等待者在原进程退出后接管。托管容器使用包含新版监督进程的镜像时会按网络开关启动该进程。实时查询需要现有 TRONGrid Key，不要求启用定时监控。监听登记和 `/monitor` 快照查询仍使用各自的入口。

### 日志管理

本地启动器、Telegram 轮询和 TRON 后台命令默认输出单行中文日志。TRON 扫块进度和完成日志均显示「最新区块」和「当前区块」，分别对应本轮采样的链头高度和最近已提交的 Redis 游标高度。当前区块未知时显示「无」。持续扫到区块时，进度日志最多每 10 秒输出一次。完成日志还显示已扫描区块数、转账事件、匹配事件和新增通知任务。失败时会显示错误类型、耗时和适用的重试等待时间。原有日志采集脚本可用 `BOT_RUNTIME_LOG_FORMAT=structured python3 run.py` 启动，继续读取事件名和英文字段。独立管理命令也支持同一环境变量。

在后台侧栏打开「日志管理」，可查看最近的后台操作记录，使用「打印当前页」打开浏览器打印对话框。操作日志开关默认开启，控制新增记录和 Django 控制台的 `operation.completed` 输出。关闭期间已有记录仍可查询和打印。

操作日志记录机器人和按钮管理、Telegram 账号登录与检查、TRON 地址管理与手动检查，以及运行设置修改的 HTTP 结果。每条记录包含操作时间、模块、动作、状态码和耗时，最多保留最近 1,000 条。接口和字段见[后端 API 契约](docs/backend-api.md#operation-logs)。

「输出 TRON 扫块器日志」默认开启，控制 `scan_tron_blocks` 的常规启动、批次和停止输出。常驻扫块器会在下一条常规事件输出前读取设置，无需重启。跳过启动的原因、跳过区块的警告、配置错误和扫块失败会照常输出。

## 开发与维护

新增功能和提交评审遵循 [项目开发规范](docs/development-standards.md)。现有代码的审查结果、改造顺序和验收条件见 [重构计划](docs/refactor-plan.md)。涉及 API 的变更同步更新 [后端 API 契约](docs/backend-api.md) 和前端调用。

Docker 部署及版本切换见 [在线升级与版本回退](docs/managed-deployment.md)。

## 验证

离线回归、浏览器验收、数据恢复和对外发布门槛见 [全量测试计划](docs/test-plan.md)。

```bash
uv run python manage.py test botcore.tests
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
cd frontend
pnpm --filter @vben/web-antd typecheck
pnpm exec vitest run apps/web-antd/src/views/telegram \
  apps/web-antd/src/api/bot-api-error.test.ts \
  apps/web-antd/src/api/private-support.test.ts \
  apps/web-antd/src/api/request-csrf.test.ts \
  packages/@core/ui-kit/form-ui/__tests__
pnpm --filter @vben/web-antd build
```

## 持续集成

`.github/workflows/ci.yml` 在向 `main` 推送、提交拉取请求或手动触发时使用 GitHub 托管的 `ubuntu-latest` Runner 运行三项检查。

- Django SQLite 检查使用 Python 3.12，执行 `botcore.tests`、发行工具测试、托管部署测试、系统检查和迁移漂移检查。
- Django MySQL 检查使用 MySQL 8.4，执行迁移、数据库系统检查和 `botcore.tests`。
- Vben 检查使用仓库指定的 Node 22.22.0 和 pnpm 10.33.0，执行冻结锁文件安装、类型检查、管理流程和表单定向测试及生产构建。

工作流只请求只读仓库权限，不注入业务密钥；Telegram Bot、Telegram 个人账号、Bark 和 TRON 网络开关均显式关闭。CI 仅执行无真实凭据的离线逻辑与构建，不等于真实 Telegram、TRON、浏览器或生产验收。公开仓库的外部 PR 使用 GitHub 托管 Runner，避免不受信任代码接触长期复用的自托管主机。当前默认分支为 `main`。

`.github/workflows/self-hosted-acceptance.yml` 仅允许在仓库 `main` 分支手动触发，要求标签为 `self-hosted`、`macOS`、`ARM64`、`repo-bot-acceptance` 的 Runner。该作业覆盖 macOS 上的 SQLite 后端检查、Vben 定向测试、类型检查和构建。公开仓库验收使用一次性 ephemeral Runner，作业完成后自动注销。该工作流仅手动触发，业务网络开关保持关闭。

Bot 正式版通过 GitHub Actions 打包，随后由 Fuwu 导入和托管。版本准备、制品校验和同步步骤见 [Fuwu 发行说明](docs/fuwu-release.md)。

正式后台用 Django 会话登录，按超管、运营、只读和商城审核权限处理。首次部署时先运行迁移初始化角色组，再用 `createsuperuser` 建立首个管理员并分配角色。升级旧库前，检查并重命名同名的旧组 `Bot 只读`、`Bot 运营` 和 `Bot 商城审核`，保留原组的成员和权限。HTTPS 入口的完整 origin 配置到 `CSRF_TRUSTED_ORIGINS`。 [权限矩阵](docs/access-control-matrix.md) · [后端 API 契约](docs/backend-api.md)

群组成员采集只处理群组或超级群组中的普通内容消息。入群事件、私聊、频道消息和匿名管理员消息不创建成员记录。

重装系统前的代码备份、机密数据分离及重装后恢复步骤见 [`docs/reinstall-recovery.md`](docs/reinstall-recovery.md)。GitHub 和 Git bundle 不包含本地 `.env` 或数据库，重装前须另行校验独立介质上的备份。

## 开源与安全

本项目根目录代码以 MIT License 发布，详见 [`LICENSE`](LICENSE)。前端目录保留 Vben Admin 的上游 MIT License（见 [`frontend/LICENSE`](frontend/LICENSE)），第三方依赖继续遵循各自许可证。

独立网络命令默认关闭真实网络访问。本地启动器按上文所述为轮询进程开启 Bot API 网络。机器人令牌可通过管理页保存，其他凭据按对应的运行设置或环境变量配置。不要把凭据写入源代码、日志、Issue 或 Pull Request。
