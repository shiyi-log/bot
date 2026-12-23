# 现有代码重构计划

## 2026-12-23 · 开发底座与按需启停

本轮以 `main` 的 `8295ed8` 和[初始工作树清单](refactor-inventory.md)为基线。各阶段本地结果与未完成的验收见[执行记录](refactor-execution.md)。以下为实施顺序和验收条件。文末 2026-12-06 的 P1、P2 表示当时的优先级，历史测试记录不能替代本轮验收。

| 顺序与依赖 | 当前实现依据 | 仍需满足的验收条件 |
| --- | --- | --- |
| P0 盘点 → P1 基础能力 | [开关与历史选择](../botcore/modules.py)、[单机状态](../botcore/bot/polling_status.py)、[基础回归](../botcore/tests/test_core_module_contract.py) | 先核对旧关值与权限。先验机器人编辑、启动、停止，再验用户群组、公开资料更新和按钮。全关可选业务后应能管理历史资料和启停选择。断网零新外发，快速停启后旧请求不能继续处理下一条更新。 |
| P1 → P2 管理入口 → P3 任务生命周期 | [连接契约](backend-api.md#runtime-connections)、[调度规则](../botcore/management/commands/supervise_network_workers.py)、[投递边界](../botcore/tests/test_delivery_module_boundary.py) | 逐项核对前端保存、冲突、权限、阻断和恢复。区分配置版本、当前 Web 检查和后台实况。按任务记录关停前后进程、请求、租约、连接关闭、超时和迟到心跳。未确定观察窗口和阈值时不判定资源释放达标。 |
| P1 至 P3 → P4 入口与执行边界 → P5 欢迎试点 | [页面复查](../frontend/apps/web-antd/src/router/guard.test.ts)、[后端边界](../botcore/api/module_middleware.py)、[欢迎处理](../botcore/middleware/welcome.py) | 在隔离浏览器和假传输中比对菜单、直达、共享入口、旧标签页、旧回调和服务端拒绝。关闭欢迎后保留基础导航和公开资料更新。重开后不补发关闭期间的新欢迎。 |
| P5 → P6 各可选业务 → P7 配对恢复 | [任务与数据归属](refactor-inventory.md)、[恢复演练](../botcore/tests/test_refactor_recovery.py)、[0062 回退边界](managed-deployment.md#单机轮询升级与回退) | 每项业务先单独验证关停、恢复、在途结果和历史策略。随后在隔离 SQL 和持久 Redis 上核对同一备份点的开关版本、游标、租约、事件、订单、通知和去重索引。演练回滚并核对停写后的管理操作增量。内存替身无法证明实际持久恢复。 |

任一阶段缺少准入或运行证据时，记录缺口和受影响的下游，不以源码、测试用例或计划本身认定通过。先保留故障数据与回执，按[版本记录](version-record.md)处理兼容和回退。真实 Telegram 测试须由操作人使用专用测试机器人在隔离环境执行，凭证不得出现在验收记录中。

## 历史审查基线

审查基线为 2026-12-05（Asia/Shanghai）本地 `main` 的 `901fb7f`。范围包含 Django API、Telegram 两类运行路径、TRON 读操作和 Vben 管理页。审查时 117 项 Django 离线测试、系统检查和迁移漂移检查通过。2026-12-06 从 `9edba27` 实施本轮重构，起始工作树的 121 项 Django 离线测试通过。各项原始证据和验收要求保留在下方，完成记录见本页末尾。

保留现有 Django 单应用、Vben、API 路由和数据约束。应继续使用假传输测试、独立网络开关、Telegram 登录尝试比对、TRON 每块原子写入，以及机器人列表现有的请求版本保护。优先级依据实际影响。P1 会影响状态、数据或操作对象，P2 降低下一次功能变更的复杂度。

## P1 · 先修复行为

| 项目 | 当前证据 | 改造与验收 |
| --- | --- | --- |
| Telegram 账号会话检查 | [账号 ViewSet 的 `check`](https://github.com/shiyi-log/bot/blob/901fb7f/botcore/views.py#L342) 只检查是否有会话字符串。使用内存 SQLite 和假 Telethon 复现 `code_sent` 和 `password_required` 被调用检查并转为 `session_expired`。契约只允许检查 `logged_in`。 | 入口按状态拒绝，保留现有已登录状态的刷新语义。验收覆盖所有账号状态，临时状态返回 400、假客户端未调用且可以续登，已登录的授权与失效路径均可验证。 |
| Telegram 消息重试与去重 | [`handle_update`](https://github.com/shiyi-log/bot/blob/901fb7f/botcore/services/telegram.py#L189) 先写用户、群组及成员，再发送回复。[轮询循环](../botcore/management/commands/run_bot.py#L153) 在处理返回后推进 offset。假传输复现一次 `/start` 回复超时后重放，用户计数变成 2。 | 先固定按机器人与 `update_id` 的写入幂等方案，再定义发送失败和结果未知时的重试行为。验收覆盖同条更新重放、跨机器人相同 ID、多人欢迎部分发送失败，以及重启或重试后的用户、群组、成员计数。外部发送存在结果未知窗口，验收以已记录的重试语义为准。 |
| TRON 手动与定时快照并发 | [`apply_snapshot`](https://github.com/shiyi-log/bot/blob/901fb7f/botcore/services/tron.py#L463) 用调用方携带的旧实例比较资源、写回快照。内存 SQLite 用两份旧实例复现同一资源提醒重复创建，以及扫描器更新后的权限被旧快照覆盖。 | 手动和定时入口共用快照持久化服务。写入时重读状态，明确资源和权限字段各自的更新条件，沿用数据库现有约束。验收覆盖重复快照只创建一条有效提醒、静默基线、扫描权限不被旧值覆盖、写入失败回滚。 |
| Vben 选项与并发响应 | [按钮页](../frontend/apps/web-antd/src/views/telegram/buttons/index.vue#L83) 只加载首 100 个机器人，路由指定的机器人缺失时回退到第一项，[新增按钮](../frontend/apps/web-antd/src/views/telegram/buttons/index.vue#L128) 会沿用该选择。[成员筛选](../frontend/apps/web-antd/src/views/telegram/group-members/index.vue#L83) 也仅读首批选项。多处列表直接应用异步回包，可从代码看出旧请求覆盖新状态的路径。 | 按精确 ID 恢复路由选择并支持分页搜索，明确无效 ID 的反馈，写请求绑定已验证目标。复用 [机器人页请求版本判断](../frontend/apps/web-antd/src/views/telegram/bots/index.vue#L110)。验收包含第 101 条记录、无效 ID、逆序回包和保存目标一致性，覆盖 rows、total 与 loading。 |

## P2 · 拆分反复变化的职责

| 项目 | 改造范围与验收 |
| --- | --- |
| Telegram 账号应用服务 | 会话检查契约修复后，从 [账号 ViewSet](https://github.com/shiyi-log/bot/blob/901fb7f/botcore/views.py#L99) 分批提取请求校验、登录状态步骤和事务边界。View 保留 HTTP 错误映射，Telethon 适配层保留连接与外部错误处理。验收冻结成功响应、409 旧尝试冲突、验证码/二级密码续登、失效回写和敏感字段省略。 |
| Telegram 消息与轮询职责 | 去重与回复重试语义落地后，按需把更新识别、数据库变更和回复生成拆成可单独测试的阶段。`run_bot` 保留启动、身份检查、循环、退出与控制台日志。验收保留 `/start`、`/id`、`/chatid`、欢迎按钮、成员采集边界和令牌切换时仅一份有效轮询。 |
| TRON 配置与事务 | 手动检查、[监控命令](../botcore/management/commands/monitor_tron.py#L16) 和[扫块命令](../botcore/management/commands/scan_tron_blocks.py#L18) 重复解析开关、凭据和 provider 配置。先在 TRON 域内合并这一段，保留入口各自的启用条件。随后评估把[扫块的网络读取](https://github.com/shiyi-log/bot/blob/901fb7f/botcore/services/tron.py#L398) 移出写事务，提交前复核游标。验收覆盖凭据优先级、密钥轮换、重跑不重复、每块回滚、游标不倒退和 256 位精度。 |
| Vben 页面状态与类型 | [账号页](../frontend/apps/web-antd/src/views/telegram/accounts/index.vue#L160) 同时处理列表、三步登录与续登，[机器人页](../frontend/apps/web-antd/src/views/telegram/bots/index.vue#L183) 同时处理列表、令牌三态和启停。先提取各自的流程，保留单独错误反馈。将类型和请求按 Telegram Bot、账号、TRON 的实际改动渐进拆分，原入口可在迁移期间转发。验收续登、409、保存失败、令牌省略/替换/清除以及启停只更新 `enabled`。 |

## 扩展入口与运行日志落地

| 项目 | 改造范围与验收 |
| --- | --- |
| 管理功能按域接入 | 保留后端 [`/api/`](../config/urls.py) 和现有 [DRF 注册](../botcore/api/urls.py)。独立的版本管理菜单通过 [`routes/index.ts`](../frontend/apps/web-antd/src/router/routes/index.ts) 显式注册 `releases.ts`，Vben 模块内的操作调用 [Docker 托管部署 API](backend-api.md#managed-docker-deployment)。新增独立域时同样验证现有菜单、直接访问、刷新、授权和原 API 路由名。 |
| Telegram 命令和后台任务 | P1 处理重放语义后，用下一个真实命令验证 `handle_update` 的解析与分派边界。随新任务增加独立入口，原有 Telegram 和 TRON 启动参数、网络闸门与退出行为保留。验收新功能接线局限在所属域和现有注册点。 |
| 统一运行日志 | 逐步迁移 `run_bot`、TRON 命令和启动器自有输出到 [运行日志规范](development-standards.md#运行日志) 的级别、稳定事件名和单行格式。Django 的 `botcore` logger 配置已用于新仪表盘缓存日志。验收 PyCharm 普通 Run 可见启停、真实处理和启动成功后的公开身份，空轮询仅在调试级，失败可定位且脱敏，既有 CLI 参数和子进程退出语义保持兼容。 |

## Redis 接入阶段

1. 已在仪表盘接入可选缓存，保存可重算统计 10 秒。开关与机器人总数仍实时查询。默认直接查库，启用后 Redis 不可用时回退数据库。详情见 [本地配置](../README.md#redis-存储与缓存) 和 [接口契约](backend-api.md#dashboard)。
2. [TRON Redis 持久存储](backend-api.md#tron-redis-storage) 接管扫块游标、转账、提醒与待发队列。地址和订阅仍由数据库保存。旧版记录通过迁移命令一次复制，Redis 事务统一处理去重、进度和通知租约。

## 执行顺序

1. 先提交可稳定复现缺陷的离线测试，再提交行为修复。优先修会话状态与按钮操作目标。消息去重和 TRON 快照需要先确认并发与失败语义，各自独立 PR。
2. 完成对应 P1 后，再拆其业务流程与事务边界。新功能沿已明确的入口扩展，并用真实功能验证路由或分派拆分。日志统一可单独提交，避免与业务语义修复混在一起。
3. 每个 PR 写明来源证据、当前行为、修改范围和验收结果。兼容性改动按 [开发规范](development-standards.md) 约定迁移及回退。完成后在本页或 [项目台账](project-ledger.md) 添加 PR 和验证证据。

历史审查时的 `AllowAny` 和 `local-starter` 仅用于开发。当前后台按[会话与权限契约](backend-api.md#backoffice-session-and-permissions)核对角色，公开部署前仍须独立验证匿名拒绝、CSRF、权限撤销和版本回退后的访问边界。

机器人克隆的 `billing.status` 和 `billing.provider` 目前提供预留响应。引入真实计费时，由计费服务返回计划和状态，并为重复请求、扣费与失败恢复建立独立契约。

## 2026-12-06 · 实施记录

| 范围 | 完成情况 |
| --- | --- |
| Telegram 账号 P1、P2 | 非 `logged_in` 或缺少可用会话返回 `400`。请求校验、登录流程和写回事务已移出 ViewSet。假 Telethon 覆盖全部状态、两步续登、过期回写、并发 `409` 与敏感字段省略。 |
| Telegram 轮询 P1、P2 | 数据库按机器人、Telegram 公开机器人身份及更新 ID 唯一记录。收到更新后在事务中保存计数和待回复，每条回复独立确认。验证多人欢迎部分失败、重放、并发和重启。回复结果未知时可能重复这一条。 |
| TRON P1、P2 | 手动和定时入口共用快照写入，隔离旧结果、保留静默基线和扫块权限。配置统一解析。扫块在写事务外取块，提交前复核游标。已验证回滚、幂等、SQLite 并发和 `uint256` 精确输出。 |
| Vben P1、P2 | 精确详情、分页搜索、当前目标绑定和列表请求版本判断已落实。账号、机器人及请求类型按流程拆分，原 API 入口转发。管理页按 Apple HIG 的布局、色彩和无障碍原则改造，继续复用 Vben 路由及 Ant Design Vue 控件。 |
| 运行日志 | 启动器、Telegram 与 TRON 管理命令使用统一事件格式。假子进程验证原生输出、端口回退、代理、退出码和清理。 |

新增数据库迁移 `0014_telegram_update_receipt`，已有业务数据无需回填。回退前先停止机器人轮询。回退代码时可暂留新表以保留收据。执行 `python manage.py migrate botcore 0013` 会删除收据和待回复，回退期间重放可能重复计数或发送。隔离测试覆盖旧库升级与回退后保留既有计数。

新增独立管理路由和新命令的接线验证随第一个真实需求触发。Redis 继续使用已接入的仪表盘缓存，下一阶段依赖实际使用环境的观测数据。相关验证与边界见[版本记录](version-record.md)。

本地提交为 `bab950a`（账号）、`c64e805`（TRON）、`be0e403`（消息重放）、`ca6ed52`（运行日志）和 `113f480`（Vben）。
