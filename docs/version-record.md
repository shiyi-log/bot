# 版本记录

## v0.8.5 - 2026-12-10

### 后台日志管理

Vben 侧栏新增「日志管理」入口 `/admin/logs`，提供操作日志开关、分页查询和当前页打印。后台保存允许记录的写请求结果，同步输出脱敏控制台事件。历史保留最近 1,000 条，关闭时仍可查看。日志写入失败时原请求保持其结果。

同页可独立控制 TRON 扫块器的启动、批次和停止输出。两个日志开关默认开启并保存到数据库。常驻扫块器在打印常规事件前读取最新设置，配置错误和扫块失败始终输出。

新增迁移 `0017_operation_logs`，仅创建配置与历史两张表。升级沿用现有业务数据。已应用该迁移的 Docker 托管实例需使用与 `0.8.4` 兼容的 SQLite 备份回退。手动回退到 `0016_telegrambot_button_modules` 会移除新增两表和其中的记录。

基于 `v0.8.4` 的本地验收通过 223 项 Django 应用测试、32 项部署测试、18 项发行工具测试、迁移漂移检查、41 项前端定向测试和 Vben 生产构建。隔离 SQLite 升级和回退均保留已有的机器人资料和模块按钮。

## v0.8.4 - 2026-12-10

### 依赖安全更新

2026-12-10 以 `main` 的 `72fba68` 为基线，逐条检查直接依赖范围与锁文件中的所有版本。更新后，Python 的 22 条告警和前端的 245 条告警均无受影响版本命中。另用 npm registry 执行 `pnpm audit`，结果为 0 条告警。安全修复合入 `main` 的 `dc5c7ef` 后，GitHub 将原有 267 条告警全部标记为已修复，开放告警数为 0。[安全修复 PR](https://github.com/shiyi-log/bot/pull/8) · [GitHub Dependabot 告警](https://github.com/shiyi-log/bot/security/dependabot)

- 安全修复提交的 `uv.lock` SHA-256 为 `bc96edca4b58bab928a263a426d486b4e8d3b84945ed8c4bd783142bc9413557`。发行提交仅将锁文件中的项目版本更新为 0.8.4。
- `frontend/pnpm-lock.yaml` 的 SHA-256 为 `23996549ad279e0a128b998ce99f4f3fcc7617d80282f56512eb8d6cfd34a14a`。

后端锁定 Django REST Framework 3.18.3、`cryptography` 50.0.2 和 `pyasn1` 0.6.5。前端统一更新 Vue、Vue I18n 和 Tiptap 相关依赖，并适配 Zod 4 的字段校验、错误提示和默认值。新版 `tar` 要求 Node.js 22 或更高版本，前端支持 Node.js 22.x（22.18 起）和 24.x。Intel Mac 安装 `cryptography` 需要从源码构建。

本地通过 213 项 Django 应用测试、32 项部署测试、18 项发行工具测试、系统检查和迁移漂移检查。使用 Node.js 22.22.0 和 pnpm 10.33.0 通过冻结安装、41 项 Vben 管理流程和表单定向测试、类型检查、生产构建及 VitePress 构建。Docker 的 `version-ui` 构建目标通过。全量前端单元测试有一项偏好设置快照失败，已在基线复现。

本次无需新增数据库迁移。应用程序回退可撤销本次提交并按原锁文件重建，对应依赖漏洞会重新暴露。

## v0.8.3 - 2026-12-10

### Telegram 模块按钮

「新增按钮」及「编辑按钮」可选择链接、地址监控、欢迎消息和机器人克隆。模块按钮发送 Telegram 原生回调。地址监控在私聊查询已有快照，欢迎消息复用现有模板，克隆在私聊确认后创建停用模板。确认签名绑定来源机器人、按钮和发起人。重复更新沿用收据与待发回复，机器人副本由数据库按来源和请求者去重。

新增 `0016_telegrambot_button_modules`，依赖 `0015_telegrambot_telegram_name`。原有链接按钮按链接类型迁移。升级时先迁移再重启轮询。回退到只支持链接的版本前，先停止轮询，将模块按钮停用或改为链接，再回退迁移和代码。移除去重记录时已创建的副本仍保存在机器人列表中。

213 项 Django 离线测试、系统检查、迁移漂移检查、21 项 Vben 定向测试、类型检查和生产构建通过。浏览器使用模拟 API 验证模块选择、按钮保存目标和链接互切。假 Telegram 传输覆盖点击、确认校验、失败重试和重复投递。

### 机器人资料自动同步

已启用且有可用令牌的机器人在常驻轮询启动时从 `getMe` 保存 Telegram 显示名、用户名和 ID，之后约每 5 分钟刷新。列表显示 Telegram 资料和本地别名，可见时定期读回数据库。同步失败保留上次结果，消息处理继续。停用后保留最近资料，重新启动时重新同步。

新增 `0015_telegrambot_telegram_name` 迁移。旧记录继续使用原本地名称，首次成功同步后填写新字段。升级时先执行迁移，再启动新版应用。回退代码可保留新增列，已同步的用户名和 ID 继续保存在原字段中。

本地通过 197 项 Django 测试、系统检查和迁移漂移检查，以及 21 项 Vben 定向测试、类型检查和生产构建。隔离 SQLite 验证保留旧机器人资料、启停状态和已有的历史列。Chromium 使用模拟 API 验证列表静默刷新、保留当前筛选及分页、失败后保留已有资料和离开页面停止刷新。

运行中的 SQLite 应用 `0015` 和 `0016` 后，Docker 版本管理会拒绝直接回退到缺少这些迁移的版本。回退运行实例时需使用与目标版本兼容的数据库备份。Fuwu 渠道回退只切换下载指针。

## v0.8.2 - 2026-12-10

### Docker 在线升级与版本回退

Docker 通过独立托管进程运行 Fuwu 中的 Django 和 Vben 制品。Vben 的独立「版本管理」模块内完成 Django 超级管理员登录、目标确认和任务跟踪。Docker 镜像保留同一个 Vben 模块，在运行不含版本管理菜单的旧发行版时可访问 `/version-management/#/admin/releases`。升级读取 `stable`，回退读取已发布历史版本。切换会保留运行配置、SQLite 和 Telegram 更新收据。回退前检查已应用迁移和目标版本的兼容性，目标启动失败时恢复切换前的 SQLite 快照及程序版本。

本次改动无需新增应用数据库迁移，保留现有 Bot REST 路径。部署方式、持久卷和故障恢复见 [在线升级与版本回退](managed-deployment.md)。

2026-12-10 在本机 Docker 和 Chrome 从 Fuwu 安装正式 `0.8.1`，升级到隔离制品源的 `0.8.2`，从 Vben 侧栏独立模块发起回退。浏览器核对了两个版本的静态资源、健康接口、SQLite 测试记录和管理员会话。损坏归档被拒绝，非原子迁移写入后失败时恢复原版本和原始记录。另通过 218 项 Django 与部署测试、18 项发行工具测试、16 项 Vben 定向测试、Vben 类型检查和生产构建。候选制品仅用于本地验收。

Vben 同页操作验收中，Chrome 检查登录、升级和回退期间当前页面地址不变，也没有打开新页面。回退后，Docker 镜像中的 Vben 模块仍显示 `0.8.1` 和可用升级目标。221 项 Django 与部署测试及 20 项 Vben 定向测试通过，覆盖管理员权限、CSRF、服务重启重连和提交超时后的任务核对。

## v0.8.1 - 2026-12-10

`shiyi-log/bot` 的 `main` 可手动运行 `Bot Fuwu Release`。工作流使用当前提交通过 Django 和 Vben 离线检查，并产出 Bot Python 归档、Fuwu v1 manifest 和 `SHA256SUMS`。GitHub 草稿的标签提交及附件摘要核对成功后才转为正式 Release。Fuwu 项目 `bot` 通过现有发行同步入口导入该正式版并更新 `stable` 指针。

本版引入 Fuwu 发行，沿用 `v0.8.0` 的数据库迁移和 Bot API。工作流可通过回退接入提交停用，Fuwu 已发布版本的渠道回退由现有管理权限执行。操作与校验见 [Fuwu 发行说明](fuwu-release.md)。

接入原型使用实际构建归档在 Fuwu `v0.1.2`、`origin/main` 和本地异步同步实现中验证首次发布、重复同步与四个匿名下载对象的摘要。验收使用模拟 GitHub 读取、临时 SQLite 和 Fuwu 内存对象存储。正式制品由同一提交的 GitHub 工作流构建及校验。

## v0.8.0 - 2026-12-10

### 后端模块拆分

Telegram Bot 的传输、轮询、更新和机器人克隆归入 `botcore/bot/`。TRON 的地址校验、TRONGrid 适配、快照监控和确认区块扫描归入 `botcore/tron/`。更新与回复两条处理链统一在 `botcore/middleware/` 组装。日志格式化、限频和脱敏由 `botcore/runtime_logging/` 管理。REST 路由、分页、视图和序列化器集中到 `botcore/api/`，按 Bot、个人账号、TRON 和系统分目录。

本次沿用原 REST 路径、路由名称、响应结构、Django 命令及其参数、日志事件和数据库模型。Telegram 的更新收据与待回复恢复、TRON 的快照规则与扫块事务沿用现有实现。回退此项时撤销代码拆分提交即可，数据库无需回退迁移。

189 项 Django 离线测试、系统检查和迁移漂移检查通过。对比拆分前后的 52 条 API 路由规则，路径、路由名和 HTTP 方法映射一致。启动脚本通过 Bash 语法检查和 ShellCheck。

### 普通 Run 的机器人轮询与启停日志

本地启动器从 `pyproject.toml` 读取项目版本并在迁移前输出。两个 Web 服务均绑定回环 IP 时，无参数运行 `run.py` 会在迁移后启动 Telegram 轮询监督进程。任一绑定为非回环地址时，可使用 `--with-bot` 显式启动同一个监督进程。独立 `run_bot` 继续要求 `ENABLE_TELEGRAM_NETWORK=1`，包括单次与按机器人选择的模式。

管理 API 和轮询监督进程统一使用已保存的 `TelegramBot.enabled`。重启会恢复已启用且有可用令牌的机器人，跳过已停用记录。退出监督进程保留启停状态。本次使用既有数据库结构和 JSON 契约。

同一个 SQLite 库的本地启动器轮询进程互斥，等待者收到一次控制台提示并可在原持有者退出后接管。同库的独立 `run_bot` 与本地启动器应选一种入口。机器人启停配置提交后，Django 以 INFO 输出 `bot.enabled_saved`，包含本地机器人编号和启停状态。首次轮询成功后在同一控制台以 INFO 打印机器人公开身份和「已进入轮询」。实际消息处理及轮询停止也以 INFO 输出。

### Telegram 更新中间件

`botcore/bot/polling.py` 的 `BotPolling` 在构造时接入 `botcore/middleware/update.py` 中的中间件链，单次和常驻轮询共用该链，末端继续运行 `handle_update`。首个中间件复用现有控制台事件 `bot.message_processed`，保留 INFO 级别、命令白名单、脱敏规则和耗时字段。处理结果与异常原样传递。常驻轮询遇到处理失败时沿用退避且该条更新的 offset 不推进，单次轮询报告失败。此改动无需迁移。

### 回复规划中间件

`botcore/middleware/` 中的回复规划链先分派命令，再生成欢迎文案和按钮。收据、计数与待回复仍在同一事务写入，发送失败后从数据库恢复尚未确认的回复。新增命令通过 `command_registry` 注册。

## v0.7.0 - 2026-12-10

### 列表搜索栏

用户列表、群组列表和按钮设置的搜索框、搜索、重置及刷新操作排在同一行。窄屏将重置和刷新收进更多操作，按钮设置的新增操作显示为同一行的加号。Chromium 在 320 px 至桌面的 14 种宽度验证了布局，并检查键盘搜索、重置、刷新和新增按钮弹窗。

### 控制台白色主题

顶栏、侧栏和卡片采用白色，浅灰用于页面背景和分隔，蓝色用于主要操作和导航选中态。新浏览器默认浅色。已有浏览器首次使用新版时会把上一版默认配色及其深色模式迁到白色，之后手动选择的深色可以保存。

通过前端类型检查、生产构建和 16 项定向测试。Chromium 使用模拟 API 验证了桌面、390 px 窄屏、旧配色缓存迁移和重新选择深色后的刷新保留。

### Vben 管理后台重新设计

`/admin/overview` 成为默认首页，从现有仪表盘接口读取 Telegram 采集、TRON 地址统计和运行配置。运行配置只反映已保存的开关。刷新失败时保留上次成功的快照，首次读取失败时可以重试。

侧栏按 Telegram 管理、用户与群组、TRON 地址监控和运行设置组织。原有管理页地址和按钮、成员筛选参数继续有效。TRON 地址和变动提醒拆成两个标签，`?tab=alerts` 可直接打开提醒。界面更新无需数据库迁移，回退前端提交即可恢复原来的入口和布局。

本地通过 Vben 类型检查、生产构建和 16 项前端定向测试。Chromium 使用模拟 API 验证深浅主题、桌面与 390 px 布局、导航和深链接、统计失败与重试、账号登录步骤、机器人编辑、按钮保存目标和 TRON 提醒查询。

### Telegram、TRON 与 Vben 重构

轮询新增迁移 `0014_telegram_update_receipt`，按本地机器人、Telegram 公开机器人 ID 与更新 ID 保存收据。用户、群组和成员写入与待回复同事务提交。成功和明确拒绝的回复会移出待发列表，结果未知时允许重试并可能重复发送。收据保存 48 小时。旧业务数据无需回填。[重构计划](refactor-plan.md#2026-12-06--实施记录)记录回退方法。

TRON 手动与定时检查共用快照写入。迟到请求保留更新的快照，权限以确认区块扫描结果为准。扫块先获取和解析数据，再校验游标并原子提交。手动检查期间地址被修改或删除时返回 `409`。启动器及 Telegram、TRON 命令的项目日志统一输出带时区的时间、级别、事件和脱敏字段。

Vben 拆分 Telegram Bot、账号、目录、TRON 和运行设置的 API 模块。精确 URL 筛选、分页搜索、写入对象和列表请求版本均有回归覆盖。按 Apple HIG 的布局、色彩、无障碍和反馈原则，管理页使用同一响应式容器，支持系统深浅配色、键盘焦点和表单内状态提示。

本地验证通过 156 项 Django 测试、系统检查、迁移漂移检查、16 项前端定向测试、Vben 类型检查和生产构建。Playwright Chromium 在模拟 API 下验证 14 项场景，包含菜单和刷新、深链接、请求竞态、窄屏深色、桌面亮色、键盘焦点、放大字号、设置失败与重试。真实 Telegram、TRONGrid 和生产环境未进行验收。

### Telegram 账号会话和登录流程

会话检查按 `logged_in` 状态和可用会话校验，其他账号返回 `400` 并保留当前状态。过期会话仍返回 `200`，响应状态为 `session_expired`。请求校验交给序列化器，账号应用服务处理登录步骤、并发尝试比对和写回，ViewSet 保留原有响应结构与 `409` 映射。改动无需数据迁移。假 Telethon 的 66 项离线测试通过，覆盖临时状态续登、授权和失效刷新、并发回包及敏感字段省略。

### 开发规范、重构计划与 Redis

以 `901fb7f` 为审查基线，新增 [开发规范](development-standards.md) 和 [重构计划](refactor-plan.md)。规范覆盖扩展入口、运行日志、Redis、并发和失败语义、API 兼容与 PR 验收。Redis 第一阶段已接入仪表盘，统计缓存 10 秒，机器人数量、启停及监控开关仍实时读取数据库。缓存关闭或不可用时直接查库。隔离 Redis 验证覆盖缓存命中、10 秒过期重算和断开后的数据库回退。

### Telegram 机器人启动身份

常驻轮询通过 `getMe` 获取机器人公开身份，并在首次 `getUpdates` 成功返回后输出启动成功日志，空批次也计入。普通 Run 控制台每次启动轮询时打印一次机器人数据库 ID、Telegram 显示名称、用户名和机器人 ID。身份只用于日志，日志省略令牌。身份查询和轮询失败时按原有间隔重试，`--once` 仍直接请求一批更新。

### Telegram 机器人运行日志

`python3 run.py --with-bot` 在普通终端或 PyCharm Run 控制台默认输出消息处理时间、机器人数据库 ID、识别的命令和成功发送的回复数。空轮询、请求开始和批次耗时通过 `--debug` 查看。真实 Telegram Bot API 仍需显式启用。以假 Telegram 传输验证单次和常驻轮询的日志输出，覆盖命令、无回复消息、空批次和敏感字段省略。

### 一键启动与轮询调试日志

一键启动以中文记录数据库迁移、服务监听地址、进程 PID 和退出状态。`python3 run.py --with-bot --debug` 在同一终端启动并显示 Django、Vite 和 Telegram 轮询输出，同时记录端口选择和轮询批次诊断。`--with-bot` 显式启用 Telegram Bot API，默认启动只运行 Web 服务。

### Telegram 轮询日志

`run_bot` 使用中文输出轮询状态和错误提示。常驻模式进入空闲时打印等待日志，按机器人数据库 ID 记录轮询启动、停止请求、令牌变更触发重启及线程退出。日志省略令牌和消息内容。

### 开发端口自动切换

一键启动默认使用 Vben `2000` 和 Django `2001`。首选端口被占用时，在 `2000–2020` 内选出两个不同的空闲端口并将 Vite 的 `/api` 代理指向本次启动的 Django 地址。

### 机器人独立启停

机器人管理页新增「启动」和「停止」按钮，通过原有 API 保存启用状态。服务端显式启用并运行常驻 `run_bot` 后，进程约每 2 秒检查配置，按机器人应用启停及令牌变更，无可运行的机器人时继续等待。停止或更换令牌时，已开始的请求或更新处理可能先完成。

Django 离线测试、系统检查和迁移检查通过。Vben 类型检查及生产构建通过。通过模拟接口验证前端只提交启用字段，覆盖启动、停止和令牌不可用时的交互。

### Telegram 账号列表工具栏

修复 Telegram 账号列表工具栏裁切。使用浏览器在 390、640、960 和 1340 像素视口验证控件完整显示、登录弹窗可打开，并验证搜索和刷新请求成功。Vben 类型检查和生产构建通过。

## v0.6.0 - 2026-12-04

机器人管理页支持录入、替换和清除独立令牌。数据库以 Fernet 保存密文，机器人 API 仅接收写入值并返回配置状态和来源。旧环境变量在无数据库令牌时继续生效。无法解密已保存的令牌时跳过该机器人。克隆结果默认停用，需单独配置令牌。

轮询在进程启动时读取凭据。替换或清除已运行机器人的令牌后，需要重启其轮询进程。真实网络仍需要显式启用。

## 未发布 — Python 开发启动入口

在仓库根目录运行 `python3 run.py` 可调用现有开发脚本，执行数据库迁移并启动 Django（`127.0.0.1:8010`）和 Vben（`127.0.0.1:5173`）。入口仅启动 Web 服务。

本地验证通过 Django 109 项测试、系统检查、迁移漂移检查、旧数据库迁移、Vben 类型检查和生产构建。使用假令牌在浏览器完成新增、留空保留、替换和清除，并清理了测试记录。

## 2026-09-30 — 项目台账收尾与未完成任务审计

完成恢复准备台账的证据校准。当前本地分支为 `main`，`HEAD` 与本地远端引用 `origin/main` 均为 `4ffa3a00baebc9177db8e84bb3676df7d204ccda`；恢复指南已经提交推送，已有 GitHub Actions run `36528546898` 的成功记录，本次验收已通过 GitHub API 实时复核该 run 与提交的完整 SHA 关联及成功结论。2026-09-30 的远端刷新因当时环境无法连接 GitHub 而未完成；该历史情况不作为本次远端验收结论。

离线门禁重新执行并通过：Django 104 项测试、系统检查、迁移漂移检查、Vben typecheck 与 production build 均为退出码 0；三个真实网络开关保持为 `0`。构建仍有既有 `%VITE_APP_TITLE%` 未定义提示，不影响退出码。

备份审计未发现台账记录的 `bot-pre-reinstall-20260929.bundle`、SHA-256 或 manifest；`/Volumes/` 另有一个与项目无关的只读安装盘挂载，但没有独立备份目标，Time Machine 也没有配置目的地，因此本轮没有在同一台电脑上新建 bundle 冒充异机备份。独立介质复制、目标端散列复核和 bundle 恢复演练保持 `blocked`。旧 BotFather Token 是否已撤销或轮换同样等待用户在外部系统确认，本项目没有读取或操作真实 Token。

生产认证审计确认后端仍全局使用 DRF `AllowAny`，Vben 路由守卫仍注入 `local-starter` 身份。推荐的最小兼容方向是复用 Django 内置 User，以短期 JWT access token 配合 Secure、HttpOnly、SameSite refresh cookie，并同步补齐登录、刷新、退出、用户信息、权限码、后端权限、前端守卫、契约和测试。角色矩阵、是否强制 TOTP、管理员初始化方式及会话策略尚未确定，因此认证实施保持 `planned`，本轮不改变 API 行为。

真实 Telegram Bot API、Telethon、TRONGrid、浏览器生产流程、真实数据库恢复和生产部署均未运行，继续标记为 `not-run`。

## 2026-09-29 — 重装系统恢复准备

新增 `docs/reinstall-recovery.md` 并在 README 提供入口。恢复步骤区分公开 Git 代码、被忽略的本地配置与数据库、机密/加密密钥及整机其他资料；重装前必须将备份移出待抹盘电脑，在目标介质核对 SHA-256。本项只是恢复文档与备份准备，不包含整机备份、真实业务数据迁移或生产验收。

## 未发布 — TRON 资源、授权与权限变动提醒

TRON 地址轮询新增账户资源快照：首次检查只建立 Energy/Bandwidth 基线，后续差异写入 `resource_changed` 提醒。确认区块扫描只接受明确全部 `SUCCESS` 的交易，并解析标准 TRC20 `approve(address,uint256)` 为 `authorization_changed`、解析 `AccountPermissionUpdateContract` 为 `permission_changed`；授权 `uint256` 以十进制字符串保存避免前端精度丢失，权限类型保留 Owner/Witness/Active 语义，链上提醒按地址、类型、交易 ID 和合约索引幂等。

扫块器以区块为单位将事件、提醒、权限快照和游标推进放入同一事务。SQLite 使用按数据库区分的 Unix 文件锁串行化扫描进程，支持行锁的数据库使用 `select_for_update`，避免并发扫描回退游标或覆盖较新的权限快照。

新增只读 `GET /api/tron/alerts/`，TRON 地址管理页同步提供类型筛选、搜索、分页和前后 JSON 快照。当前提醒是数据库与管理页记录，不向 Telegram 聊天外发；项目仍不包含私钥、签名、转账、链上授权或支付执行。

新增 `.github/workflows/self-hosted-acceptance.yml`：只允许仓库 `main` 手动触发，使用带 `repo-bot-acceptance` 标签的一次性 macOS ARM64 自托管 Runner，在单个作业中执行全部后端与前端离线检查。普通 CI 与公开 Pull Request 继续使用 GitHub 托管 `ubuntu-latest`。

本地验证：Django 104 项测试、系统检查、迁移漂移检查、从 `0011` 到 `0012` 的隔离升级、Vben typecheck 与 production build 均通过；真实 TRONGrid、Telegram 与生产环境未调用。

GitHub 托管 CI run `36468831581` 在提交 `ccc8f57` 上通过。一次性 macOS ARM64 自托管验收 run `36468991874` 同样在 `ccc8f57` 上通过，后端测试、系统检查、迁移漂移、冻结前端依赖安装、typecheck、production build 和所有 post-step 均成功，耗时 2 分 54 秒；作业后 Runner 自动删除凭据并注销，仓库 Runner 数量回到 0。

此前 run `36467966131` 的全部业务检查已成功，但 `setup-uv` 缓存上传 post-step 长时间不退出，因此主动取消。提交 `ccc8f57` 将 ephemeral 工作流的 uv 缓存关闭后重跑成功；该取消记录不作为验收通过证据。

## 2026-09-29 — README 技术栈说明

README 新增“技术栈”章节，依据 `pyproject.toml`、前端 `package.json`、`.node-version` 和现有 CI 工作流，说明后端、Telegram、TRON、前端、工程化与质量保障组件。

## 2026-09-29 — 公开发布

仓库已切换为公开可见，默认分支设为 `main`，仓库描述和根目录 MIT License 已补齐。公开仓库的 GitHub Actions 使用 `ubuntu-latest`，并移除原先登记的长期自托管 Runner，避免外部 Pull Request 执行在受信任主机上。

公开前使用 `git-filter-repo` 从 `main`、`master`、`anniu` 可达历史移除 `bot_manager.log` 和 `django_server.log`；全历史 Telegram Bot Token、常见私钥/平台密钥模式扫描为 0 命中，`git fsck --full --no-reflogs --unreachable` 无不可达对象。清理前 bundle 备份保存在本机 `/Users/a399/Desktop/data/bot-pre-public-20260929.bundle`，不属于仓库内容。

GitHub Actions run `36450888753`（commit `5fc2b0b`）已在 GitHub 托管 `ubuntu-latest` 上通过：Django 97 tests、system check、迁移漂移检查，以及 Vben 依赖安装、typecheck 和生产构建全部成功。构建仅保留既有插件耗时和 `%VITE_APP_TITLE%` 环境变量提示，不影响退出码。

## 未发布 — 离线 CI

新增 `.github/workflows/ci.yml`，将现有 Django `botcore.tests`、系统检查、迁移漂移检查与 Vben 类型检查、构建分为两个独立的 GitHub Actions 任务，并使用 GitHub 托管的 `ubuntu-latest` Runner。Python、Node 和 pnpm 版本明确指定，依赖按锁文件安装；工作流权限只读，Telegram/TRON 业务网络开关显式关闭，不要求密钥，也不部署服务。

前端任务先安装 Node，再安装 pnpm，并在冻结依赖安装时显式把 `PNPM_HOME` 注入 PATH，兼容 workspace 递归 postinstall 脚本。本地对工作流运行 actionlint 静态校验，执行 97 项 Django 测试、系统检查、迁移漂移检查、Vben 类型检查与生产构建。构建保留既有 `%VITE_APP_TITLE%` 未定义警告；公开仓库改用 GitHub 托管 Runner，避免不受信任 PR 接触长期自托管主机。

## v0.5.1 - 2026-09-13

新增 `scripts/start-dev.sh` 一键开发启动入口。脚本自动执行 Django 数据库迁移，同时启动后端和 Vben 前端；默认地址为 `127.0.0.1:8010` 与 `127.0.0.1:5173`。启动前检查端口占用，避免终止已有服务；支持 `BACKEND_HOST`、`BACKEND_PORT`、`FRONTEND_HOST`、`FRONTEND_PORT` 覆盖。Ctrl-C 仅停止本次脚本启动的进程。

验证：完成 `bash -n scripts/start-dev.sh` 静态语法检查，并使用临时端口执行启动冒烟测试。

## v0.5.0 - 2026-09-13

新增独立 TRON 扫块器。扫块器使用 TRONGrid `getnowblock`/`getblockbynum` 读取确认区块，维护数据库游标，解析 TRX `TransferContract` 与 USDT `transfer` 调用，并按交易 ID与合约索引幂等保存命中启用监控地址的事件。支持 `--once`、`--confirmations`、`--batch-size`，网络开关关闭时 fail-closed；未执行真实链上请求。

## v0.4.1 - 2026-08-30

迁入 Shop 地址监控的账户快照逻辑：TRONGrid 账户查询同时解析 TRX 与 USDT（最小单位），保留 API Key 轮换和逐地址错误隔离。新增 `POST /api/tron/addresses/{id}/check/` 单地址只读检查，仍要求 `ENABLE_TRON_NETWORK=1` 与有效凭据；未执行真实链上请求。

## v0.4.0 - 2026-08-24

完成 Telegram 客户端账号管理。新增 `TelegramLoginAccount`、加密会话与验证码哈希、手机号唯一迁移清理，以及真实 Telethon 三步登录接口。账号资料接口为只读集合，通用 POST/PATCH 返回 405；账号搜索覆盖手机号、Telegram ID、用户名、姓名和备注。

运行设置新增 `telegram_api_id`、`telegram_api_hash`、`telegram_api_hash_configured` 和 `telegram_api_hash_preview`。API Hash、验证码哈希和 Telethon session 使用 Fernet 加密，原值不会通过响应返回。`ENABLE_TELEGRAM_ACCOUNT_NETWORK=1` 是真实个人账号网络调用的独立开关，测试全部使用假 Telethon 客户端；本轮未发送真实验证码。

验证：Django 后端测试、迁移测试、系统检查和迁移漂移检查通过；Vben typecheck、oxlint 和生产构建通过。构建仍有既有 `%VITE_APP_TITLE%` 环境变量警告。

## v0.3.4 - 2026-08-23

新增机器人级 `clone_enabled` 权限与 `POST /api/bots/{id}/clone/`。仅允许克隆已开放权限的机器人；克隆只复制欢迎消息配置和按钮，不复制 Telegram ID、用户名、启用状态或令牌信息，并自动生成唯一令牌环境变量名。接口接受可选 `billing_plan`，返回预留的 `billing` 状态，但当前模板不接入收费、支付或订单执行。

## v0.3.3 - 2026-08-18

修复全页面截图检查发现的前端问题。运行设置页改用单一 API Key 双向绑定，消除 Ant Design Vue 的监听器类型警告，并将提示文字更新为当前明文存储、脱敏回显和环境变量兜底规则。顶部标签默认最多保留 5 个；用户、群组、成员、机器人、按钮和 TRON 地址表格固定首列并启用粘性横向滚动条，提升窄窗口下的浏览效率。

## v0.3.2 - 2026-08-17

按用户要求取消 TRON API Key 加密。`BotSettings.tron_api_key` 以明文保存，PATCH 可写入，GET/响应只返回 `tron_api_key_preview` 脱敏值；未填写数据库 Key 时才读取 `tron_api_key_env_var` 指定的环境变量。支持多 Key 分隔配置和 HTTP 401 轮换，仍保持默认关闭与只读监控。数据库及备份必须按生产密钥处理。

## v0.3.1 - 2026-08-17

补全 TRON 运行设置。管理员现在可以配置 TRON API 地址和 API Key 环境变量名，并查看服务端环境变量是否已配置；API Key 本身不会通过页面提交、数据库保存或 API 返回。监控命令按设置读取 API 地址和环境变量，仍保持只读与默认关闭。

验证范围包括 Django 离线 API 测试、系统检查、迁移漂移检查和 Vben 类型检查；未执行真实 TRONGrid 请求。

## v0.3.0 - 2026-08-15

打通多机器人与按钮设置。后端新增机器人、机器人用户关系和 URL 按钮模型；每个机器人独立配置启用状态、欢迎文案、令牌环境变量名和按钮布局，令牌值始终只从运行环境读取。`run_bot` 默认并发运行全部符合条件的机器人，也支持重复使用 `--bot-id` 精确选择。

Telegram 首次私聊欢迎改为按机器人判断，群组发言成员也带机器人来源，同一用户可被不同机器人分别记录；群组汇总仍按不同用户去重。旧全局机器人设置和已有成员、用户数据通过迁移归入默认机器人。Vben 新增机器人管理、按钮设置页面，并在群组成员页加入机器人筛选；原设置页仅保留 TRON 只读监控配置。

验证范围包括 20 个 Django 离线测试、系统检查、迁移升级与漂移检查，以及 Vben 类型检查、lint 和生产构建。真实 Telegram 与 TRON 网络保持关闭，未执行外部发送或链上请求。

## v0.2.0 - 2026-08-15

新增群组发言成员采集。后端增加群组成员模型、迁移和只读查询接口，并在群组列表返回已发言成员数。成员仅在群组或超级群组发送普通内容消息时创建或更新；入群、私聊、频道、纯服务事件和匿名管理员消息不会入表。用户名与姓名快照会在成员下一次群组发言时刷新，同时累计发言次数。

前端增加“群组成员”页面，支持按群组筛选、关键词搜索、分页、刷新，以及从群组列表直接查看成员。验证范围包括 Django 离线测试、系统检查、迁移漂移检查、Vben 类型检查与生产构建；真实 Telegram 网络仍保持关闭且未执行。

## v0.1.0 - 2026-08-15

首个可运行半成品版本。后端提供 Telegram 用户、群组、设置与 TRON 地址 REST API；机器人运行时支持欢迎消息及 ID 查询；TRON 运行时提供只读余额和最近交易轮询。前端基于 Shop 使用的 Vben 5.7.0 基线完成四个管理页面。

验证范围：Django 离线单元测试、系统检查、迁移漂移检查、Vben 类型检查和生产构建。未执行真实 Telegram 长轮询或 TRONGrid 请求；为方便模板直接运行，当前采用本地开放身份和 `AllowAny`，生产认证尚未接入。
