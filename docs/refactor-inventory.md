# Bot 重构 P0 静态清单与验收契约

## 证据范围

目标是让二次开发项目可以只运行所需业务。**先验收机器人编辑、启动和停止**，再验收用户、群组、公开资料更新和按钮设置，最后才轮到可选业务。登录、权限、模块管理、运行设置、日志管理和版本管理始终可由具备相应权限的操作者进入。停止轮询不改变单机启停意图，关闭业务不删除其重开入口。

本清单对应《Bot 项目重构计划》565–600、858–866、1084–1105 行。除标注工作树和外部计划的条目外，源码行号一律指 **main 的 `8295ed8540171be759937a63b6fd7bfabad7b901`**，以 `git show 8295ed8:相对路径` 复核。写有“目标”“要求”“应”“验收”的条目是本轮判据。其余源码事实仅为静态观察，不能证明该版本运行、迁移、资源释放或上线。未加载实际配置、数据库、Redis，也未调用 Telegram、云服务或部署接口。后续测试证据仅记录脱敏观测值。

- 本轮开始时已有 12 个跟踪文件变化。根目录有 `AGENTS.md`、`CHANGELOG.md`、`README.md`，后端有 `botcore/api/runtime_connections.py`、`botcore/tests/test_runtime_connection_storage.py`、`botcore/tests/test_runtime_connections_api.py`、`config/runtime_connections.py`，文档有 `docs/backend-api.md`、`docs/version-record.md`，前端有 `api/runtime-connections.ts`、`views/telegram/settings/runtime-connections.vue` 和同目录的 `runtime-connections.test.ts`。下文简写的后端源码路径相对 `botcore/`，前端路径相对 `frontend/apps/web-antd/src/`。
- 同时存在 3 个未跟踪文件 `botcore/services/runtime_connections.py`、`botcore/tests/test_runtime_connection_edits.py`、`config/connection_options.py`。此列表来自初次工作树盘点，后续并行增量另记。不得用检出、重置或删除覆盖上述成果。并行线程报告、当前隔离复测、真实服务验收分别记录。
- 可复核的计数来自注册点。下文列出 28 个模块键、20 处路由标记（19 个不同值）、15 个注册资源及其 23 个自定义动作、31 条具名路径、3 条另挂载的托管路径、14 个命令和 14 个常驻心跳名。共 58 个直接继承 `models.Model` 的业务模型声明，含历史归档。没有据此推断实际表数量、记录数或现存键。

## 一、入口、业务边界和逐键兼容

**读表方式**　键来自 `botcore/modules.py:22–57`。菜单列是 `/admin/` 下的路径，括号为 `router/routes/modules/admin.ts` 行号。无单独页面的键仍由模块管理提供开关。数据列引用下文 SQL 或 Redis 归属。关闭任一可选业务后，要求隐藏业务入口，拦截该业务的直接读写、新任务及旧回调，保留模块管理、已存配置、子开关意图、幂等记录和历史。保留既有权限、已有效的用户撤销与既定过期清理。重开按最新依赖、单机授权、网络、凭证和任务重新判断，不自动补发结果未知的任务。下表注明个别差异。

| 键 | 基线入口与直接依赖 | 数据、执行边界与目标 |
| --- | --- | --- |
| `telegram` | `telegram-bots` (44–50)，基线把管理、轮询和投递合在一起 | SQL 机器人和更新收据。拆出常驻编辑、启停。旧关值只保留为可见的 Bot API 运行阻断，不能自动开网。网络许可与各机器人启停分别核对。 |
| `directory` | `telegram-directory` (114–153)，另有 `commerce/users` (247–255) | SQL 用户、群组、成员。常驻列表和公开资料更新，商业页关闭不影响独立目录。只有实际收到普通群消息才产生发言成员。 |
| `buttons` | `telegram-buttons` (66–73)，基线依赖 telegram | SQL 按钮和预设。常驻编辑、排版、键盘可见性。依赖的业务关闭后保留布局、过滤入口并拒绝旧动作。 |
| `settings` | `settings` (196–204) | SQL 运行配置、许可、心跳和启动连接配置。常驻，写入按字段和身份授权。 |
| `logs` | `logs` (209–216) | SQL 日志和记录偏好。管理常驻，操作日志及扫块进度各按自己的开关，不得把普通日志开关当作安全审计权限。 |
| `releases` | `releases`（另见 `releases.ts:8–15`） | 常驻管理入口，托管会话与任务由部署端管理。不可用时说明环境和权限。已提交的托管任务独立核查，不重复提交。 |
| `accounts` | `telegram-accounts` (55–61) | SQL 个人账号与会话。停手动登录、监听和账号采集，保留会话，恢复先校验状态与本人授权。 |
| `telegram_account_network` | 账号页、模块管理、运行设置，依赖 accounts | 同一行 ModuleSwitch 和同一版本。仅手动登录与会话检查，关掉仍可看列表和删除本地记录，不改变后台许可。 |
| `welcome` | 机器人表单、首次私聊、入群、`/start`，依赖 telegram | SQL 单机欢迎设置和更新收据。首个可选试点。停欢迎文案，保留基础导航、入群公开资料更新及其余可用菜单，不追发旧欢迎。 |
| `clone` | 机器人克隆动作及对应按钮，依赖 telegram | SQL 机器人及克隆关系。禁止新克隆，保留已有机器人的基础管理，不自动启用克隆。 |
| `id_query` | ID 按钮、`/id`、`/chatid`，依赖 telegram | 跟随更新收据，无专属常驻连接。禁查询不影响目录更新。 |
| `broadcasts` | `broadcasts` (78–85)，依赖 telegram | SQL 批次和投递。暂停投递，保留取消与进度语义。重开前核对积压和发送中记录，旧预览需复验。单发另见下文。 |
| `support` | 机器人客服设置、回复与转发，依赖 telegram | SQL 客服设置、任务、草稿和回复关联。仅停止客服工作，共用会话独立可用。恢复时检查到期和原授权。 |
| `profile` | 个人中心、余额入口 | 用户及商城账户。余额与流水还需 commerce。停页面不改余额、订单和已购权益。 |
| `private_notices` | `private-notices` (90–96)，`/notify` | SQL 业务连接、通知渠道和投递。接收新消息需轮询，第三方投递另需网络与本人授权，停用仍须处理撤销与过期正文。 |
| `notifications` | 机器人内 `/notifications` | SQL 通知偏好。关闭偏好编辑入口，现有偏好仍生效。区分后台管理和机器人本人操作。 |
| `bark` | `bark` (101–107)，`/bark`、用户设备和监听 | SQL 设备与个人通知，链上通知在持久 Redis。区分设备、个人账号监听、个人投递、链上投递。恢复复核绑定与授权。 |
| `tron` | `tron-addresses` (160–168)，`/monitor`、冻结来源 | SQL 地址、订阅及配置，Redis 游标、事件、提醒、任务。停扫块、核验、采样、链上查询及相关提醒，暂停区间人工核对，不推定补齐。只读链上监控。 |
| `price_888` | `/888`、行情直达按钮及到价提醒 | SQL 监控条件，按需报价与共享私聊任务。停报价和该类提醒，重开复查行情新鲜度与限流。 |
| `usdt_price` | `/uprice`、实时价格按钮 | 按需行情与更新收据。停新请求，旧请求不能刷新新许可的观测。独立于 TRON 扫块。 |
| `commerce` | `commerce` (221–227)，商城菜单、兑换、余额调整 | SQL 商城账务。停交易和商城入口，不停普通地址监控。重开复查账本及核验积压，子键保持原值。 |
| `products` | `commerce/products` (260–266)，依赖 commerce | SQL 商品、商品码及报价。停商品维护和购买，保留已成交订单。 |
| `subscriptions` | `commerce/subscriptions` (271–277)，依赖 commerce | SQL 订阅。停订购和查询，已购期限按原时间继续计算。 |
| `orders` | `commerce/orders` (282–288)，依赖 commerce | SQL 订单，停止查询及处理，保留交付和处理结果，恢复核验重复动作。 |
| `recharge` | `commerce/recharges` (293–300)，依赖 commerce | SQL 充值码、地址、充值单及流水。站内码独立于 TRON。链上订单额外要求扫块、核验和持久 Redis 就绪。恢复先对账。 |
| `order_center` | `commerce/center` (232–242)，依赖 commerce | 聚合 SQL 订单和充值，只暴露有权且开启的来源，至少一项可读。无独立连接。 |
| `lightsail` | `lightsail` (173–180)，默认关 | SQL 云账号与操作记录。停本地控制和新请求，不能据此推定远端停机或停止计费。结果未知时先查记录。 |
| `dashboard` | `overview` (25–33) | SQL 统计与可重建缓存。停统计并回到首个有权入口，其他常驻入口应可直接访问。 |

**旧值预览规则**　仅按代码推演，不探查实际数据库。对每键测试缺行、显式关、显式开和大于零的版本。读取及预览不得建行或递增版本。并发修改以最新版本为准，重复预览无副作用。

1. 旧 `telegram=false` 加网络许可开仍需零新外发。管理照常，前端列出恢复入口与待发影响。旧开或缺行仍需网络许可、机器人启用和身份校验。不可把旧关值简单改成常开，也不能把机器人管理列成可关闭的业务。
2. `directory`、`buttons`、`settings`、`logs`、`releases` 的旧开关不再阻断常驻管理，旧行、版本和原值应可追溯，禁止业务 PATCH 关闭。旧目录关值升级后会恢复公开资料更新，应在预览中说明。旧日志关值还影响两类例行记录，分别核对旧值与现有 `OperationLogSettings` 的组合，明确展示恢复影响。检查 `botcore/services/operation_logs.py:11–58`，避免仅移除路由限制。
3. 可选键保留原意图。缺行沿用注册表，除 lightsail 和手动账号许可外默认为开。后者缺行继承旧账号网络环境。保留未知历史键并报告，不创建对应执行入口。原先明确关闭的网络不能靠缺省值、启动参数或配置读取失败重新启用。
4. 对照 `botcore/modules.py:60–97`、`botcore/network.py:12–77`、`botcore/network_control.py:54–84`。模块与网络同名不表示同一行。旧 settings 还会阻挡网络写入。任何可阻断操作的值要有前端的来源、状态和路径。

## 二、API、页面和事件覆盖矩阵

`config/urls.py:5–6` 与 `botcore/api/urls.py:47–101` 定义下表的入口。路径相对 `/api/`，各行涵盖该资源已注册的集合、详情、格式后缀及自定义动作。行号均指 `botcore/api/` 下的文件。验收要分别走有权限和无权限身份、模块开和关、依赖失效、从旧页面提交和刷新后的请求。只读资源不得因常驻而增加写权限。

| 注册行与资源 | 23 个动作及定义 | 目标检查 |
| --- | --- | --- |
| 47 `broadcasts` | `bot/broadcasts.py:136,144,177,186,190,196` 的 preview、private-recipients、private-history、private-preview、private-send、cancel | 群发受 broadcasts 控制。单发另外核对本人关系和 private_notices，恢复后重新预览。 |
| 48 `bots` | `bot/views.py:148` 的 clone | 基础管理常驻。clone 独立受控。禁止借编辑接口更新已关闭业务字段。 |
| 49 `bot-buttons`、50 `button-presets` | `bot/views.py:196` 的 submenu-presets 属前者 | 两者常驻。保存及渲染区分排版和业务动作。 |
| 51 `users`、52 `groups`、53 `members` | `bot/views.py:292,339` 的 bark-device、notification-settings 属 users | 基础目录常驻，附加动作按授权和子字段判定。 |
| 54 `telegram-accounts` | `accounts/views.py:36,46,51,61,71` 的 login/start、runtime-status、login/code、login/password、check | accounts 管理。只有实际登录与会话检查另需手动网络，检查状态不能隐式联网。 |
| 55 `commerce/recharges` | `recharges.py:144` 的 handling | recharge，区分站内码和链上核验。 |
| 56 `commerce/cdks` | `cdks.py:195,199,222` 的 generate-product、generate-recharge、revoke | commerce，生成分别还需 products、recharge。按来源复核展示与撤销。 |
| 57 `commerce/orders` | `commerce.py:130,134` 的 handling、deliver | orders，处理与交付分权，重放不产生二次交付。 |
| 58 `commerce/products` | `products.py:144` 的 next-slot | products，直接访问辅助动作也受控。 |
| 59 `tron/addresses`、60 `tron/events`、61 `tron/alerts` | `tron/views.py:47` 的 check 属地址 | tron，地址检查还需只读网络，事件与提醒的事实来源为持久 Redis。 |

| 具名路径所在行 | 入口和作用域 |
| --- | --- |
| 64–65 | `modules` 列表与详情常驻，保留所有可选开关和恢复入口。 |
| 66–70 | `lightsail/accounts` 列表、单项、instances、catalog、actions 受 lightsail 控制。外部调用还需授权与对应网络。 |
| 71–76 | `tron/freeze-settings` 配置、broadcasts 列表与单项受 tron 控制，采集、群投递分别检查运行条件。 |
| 77–86 | `commerce` 内 order-center 按可用来源汇总，balance-adjustments 属 commerce，cdk-bots 设置属 recharge，subscriptions 属 subscriptions，充值 review 和收款 address 属 recharge。recharge-bots 简表属 commerce，同时服务于商品、订阅和订单筛选，关闭 recharge 不应切断这些筛选。 |
| 87–89 | `backoffice/session` 常驻，`private-notices/overview` 属 private_notices，`dashboard/summary` 属 dashboard。 |
| 90–98 | `settings`、`network-controls` 列表与详情、`network-options` 列表与详情、`runtime-connections`、`logs` 及 logs/settings 常驻。`bark/runtime-status` 属 bark。 |
| 99–100 | `private-support/session` 被连接设置共用，目标为查询、登录、退出常驻。`private-support/bots` 的单机设置受 support 控制。 |
| 另挂载 | `deployment/bot_deploy/operator.py:185–187` 的 `deployment/`、`deployment/session/`、`deployment/jobs/` 归常驻版本管理。核对托管和非托管环境，禁止测试提交真实部署任务。 |

**共享入口验收**

- `module_middleware.py:12–66,90–115` 以已注册资源和具名动作匹配，基线模块禁用返回 403，读取异常返回 503，旧客服及托管会话仅对 DELETE 特判。连接页 `views/telegram/settings/runtime-connections.vue:29–36,163–205` 复用登录。关闭客服、旧 settings 和旧 telegram 组合下验证连接登录和基础管理权限，覆盖 `botcore/admin.py:27–41` 的独立管理入口。匿名请求不能借错误响应获得受保护详情。
- `operator_access.py:12–43,52–72` 与 `backoffice_permissions.py:12–49` 决定角色、直接回环、会话、CSRF 和字段权限。`bot/views.py:59–118` 的运营身份只能局部编辑名称、启用意图、欢迎和键盘字段，凭证仍需管理权。`?directory=1` 要同时具有 bots.read 和 directory.read，只返回 id、name、telegram_name、username、telegram_id 这五个业务字段。`bot/views.py:292–359` 的 Bark 设备另需 bark、设置权限，写入需登录的员工超级管理员。偏好字段 bark_content 还依赖 accounts。
- `botcore/bot/broadcasts.py:24–60` 在提交时检查 Telegram 网络锁、服务就绪、启用和机器人身份，受众要求同一身份下的有效私聊记录。单发另查 broadcasts、private_notices 和 directory。验收目录常驻后，只关闭单发依赖不得阻断目录查看。
- **工作树增量**　基线 28 键之外新增 `private_messages`。模块管理中的「单人私聊发送」控制「私聊通知」页的单发入口，依赖 broadcasts 和 private_notices，经 broadcasts 依赖 telegram。未保存时继承旧 directory 意图，旧关闭显示 `legacy_directory_disabled`，显式保存后按自己的版本生效。旧目录行保留。验收覆盖只读预览无写入、历史关值不投递、已提交请求幂等、未提交旧预览失效、身份复核或领取后关停以及普通群发继续。先关闭 Bot API 再重开模块可离线核对和取消旧任务。回退前停写、停领、核对在途，旧版本无法识别单发暂停时必须保持群发关闭。对照[单发接口与回退约束](backend-api.md#sending-a-private-message)及 `botcore/tests/test_private_broadcasts.py`。
- 前端 `router/access.ts:8–38` 管菜单和订单来源，`router/guard.ts:36–88` 管直达、父路由与内嵌托管分支。对第一节全部路径，含目录下 `telegram-users`、`telegram-groups`、`telegram-group-members` 和常驻 `modules`，覆盖刷新、返回、收藏链接、旧标签页、共享筛选和按钮弹窗。关闭后已载入的数据和写操作都要失效。依赖不可读时保留控制面和原因提示，不以空列表表示成功。

**更新与回调验收**

- `botcore/bot/updates.py:216–256,299–339,396–478` 涵盖私聊、群组、入群、命令、按钮、客服和通知回调。单机欢迎开关在基线同时包住部分入群资料更新。目标为单机及全局欢迎各自开关的四组组合都更新公开资料，服务事件不计普通发言，重复 update 不重复计数或写业务。首私聊、入群、`/start` 分别核对实际文案和按钮。禁止用菜单仍在推断欢迎已发送。
- `botcore/middleware/commands.py:65–187`、`botcore/bot/button_presets.py:45–65`、`README.md:374`。目标为 `/start` 基础导航常驻，`/id`、`/chatid` 对应 id_query，`/monitor` 对应 tron，`/notify` 对应 private_notices，`/notifications` 对应 notifications，`/bark` 对应 bark，`/888` 与 `/uprice` 分别对应两个行情源，`/shop_recharge`、`/cdk` 按商城及业务类型检查，`/cancel` 按草稿归属清理。余额入口检查 profile 和 commerce。测试同一业务的文本、键盘、旧回调、回执重放及禁用后重新开启。对于未接收的更新，离线编辑不能被当作已同步远端资料。

## 三、网络、命令和任务生命周期

**依赖方向**　以下箭头表示下一步执行前必须满足的条件。保存意图、读取配置、运行观测与单次业务结果分开建模。

- 会话与权限 → 机器人编辑及启停意图。单机启用 + 正确身份和凭证 + 轮询与投递开关 + Telegram 网络 → 单机轮询。需要发信的业务再校验其模块、当前机器人和对应投递通道。无站外网络时基础信息维护、停用和配置修复仍可做。
- accounts + 手动许可 + API 配置 → 登录或会话检查。accounts + 后台许可 + 已授权会话 + 具体业务 → 个人账号监听。开通其中一条路径不能开启另一条。
- commerce → products、subscriptions、orders、recharge、order_center 各自受控。commerce + recharge + tron + TRON 网络 + 凭证 + 持久存储 + 扫块和到账核验就绪 → 链上开单。普通商品、站内码及普通地址监控分别独立验证。

**网络开关的来源和写入边界**　`botcore/network.py:12–77`、`network_control.py:21–37,54–84,128–212`、`api/network_controls.py:16–57` 和 `README.md:352–365`。运行设置的网络许可列出八个 NetworkSwitch 键。`telegram` 对 Bot API，`telegram_account` 对个人后台，`tron` 对只读链网，`bark` 对 Bark，`private_notice` 对第三方通知，`aws_lightsail` 对云操作，`usdt_price` 和 `price_888` 分属两个行情源。另有手动登录 `telegram_account_network`，其多个前端入口必须使用同一 ModuleSwitch 记录和版本。

基线读法为网络行版本大于零时以数据库为准，缺失或版本为零时兼容 `ENABLE_<KEY>_NETWORK`，两行情源缺省可继承旧 Telegram 初始值。手动许可缺行继承 `ENABLE_TELEGRAM_ACCOUNT_NETWORK`。数据库错误禁止回退放行。`supervise_network_workers.py:47–74` 还存在旧启动器参数分支，必须标明兼容来源并验证首次保存后不再成为额外门槛。变更网络需具名员工超级管理员。开启 Telegram 需核对待发数量，关闭 TRON 需核对待到账数量。数量、版本或权限变化时拒绝旧确认，刷新后重新展示影响。

### 命令、心跳与资源归属

命令在 `botcore/management/commands/`，行号对应同名 Python 文件。下表九个命令对应 `botcore/network_health.py:16–61,155–214` 的 14 个心跳。基线心跳有效期 60 秒，写入限频间隔 5 秒。代际包含关联的开关、选项或设置版本。扫块、核验、采样共享部分版本输入，不能据此要求商城开启才能扫块。群发就绪检查也不证明某台机器人在线。

| 命令与证据 | 心跳、资源及停用核对 |
| --- | --- |
| `supervise_network_workers` 25–74、108–119 | supervisor。按网络许可调度进程组。检查周期 1 秒、重试 5 秒、停进程预算 8 秒、清理周期 60 秒。只报告启动和退出，子任务运行由自身证实。 |
| `run_bot`，`botcore/bot/polling.py:25–30,55–66,229–327` | run_bot。单机轮询线程和 Bot API 请求，约 2 秒刷新、进度超时 65 秒。停一台要核对该机退出和相邻机器人继续运行，不以全局心跳代替。 |
| `process_private_messages` 37–42、197–223 | 同名心跳主要验证群发。共享 Telegram 进程有 relay、lookup、recharge、price_888、broadcast 五路，分别依赖 support、tron、recharge 加 tron、price_888、broadcasts。单路停用后其余仍可工作，过期客服映射继续清理。 |
| `deliver_tron_notifications` 26–29 | 同名心跳。Telegram 网络、telegram 与 tron 业务，持久 Redis 领取与 Bot API 投递。关闭任一必要条件后核对领取和外发。 |
| `scan_tron_blocks` 168–205 | 同名心跳与 recharge。链上 provider 和 Redis 仓库共享，充值核验有子线程。关闭核验不得停普通扫块，关闭扫描后检查线程退出和未完成区块，不绕过未解决的持久错误。 |
| `monitor_tron` 29–37 | 同名心跳。资源采样还需 tron_monitor_enabled，模块复查间隔 3 秒。验证停止采样和可见的关闭原因。 |
| `monitor_freeze_sources` 72–133、174–237 | 同名汇总及 freeze_pending、freeze_sentinel。freeze_pending 需 TRON 网络和节点，freeze_sentinel 需后台账号网络及授权会话。分别停止和断开，再测最后一条停止。 |
| `deliver_bark_notifications` 95–118 | 同名个人投递、bark_monitor 链上提醒、bark_listener 个人账号监听。验证设备绑定、Bark 许可及各通道依赖。只关个人监听不得误关链上投递。 |
| `deliver_private_notices` 61–85 | 同名心跳。第三方 SMTP 或 webhook 的发送与连接随许可停止，过期正文按规则清理。 |

另有五个非心跳命令。`import_tron_redis` 迁移历史归档，`repair_tron_indexes` 修复索引，`prune_tron_notifications` 清理通知，`warm_tron_address_cache` 重建地址缓存。迁移、修复和清理先在隔离数据上演练。涉及业务前置条件时须在前端说明并提供处理路径。`request_testnet_tokens` 显式发送会向群内发消息，后台联网许可不授权该动作。本清单没有执行这些命令。

### 逐任务关闭与恢复的验收判据

`可领取 → 租约持有 → 请求发出 → 已确认／结果未知 → 完成／待核对`。关闭时走 `停止接收 → 停止领取 → 在途收尾 → 释放独占资源 → 已停或停止异常`。重新打开走 `重新读取当前版本与依赖 → 恢复检查 → 新代际就绪或明确阻断`。

1. 在隔离库、可控时钟、可暂停传输下，依次停在接单前、已领取未发、发出未回、已回未落盘、回执已落盘五处。关闭提交作为分界点。之后新增业务受理、领取和未发外部请求增量均为 0。控制面写入、在途落账、撤销和合规清理另计。并发开启和关闭只能有一个同版本写入胜出，记录返回版本和两侧实际计数。
2. 每种任务用两个消费者竞争同一记录，租约内仅一方执行。旧租约、旧代际迟到时不得覆盖新状态。已确认的外部动作保留回执，落库失败先按任务标识核对。结果未知且无可靠去重能力时隔离待核对，不盲重发。`botcore/bot/updates.py:47,396–478` 的基线回复租约为 2 分钟，逐项推进。推送已到达而回执丢失仍有重复风险，必须单列证据。
3. 逐路采集开始前、关闭时、预算到期时和重启后四组数据，记录活跃进程与线程、未完成请求、持有租约、独占连接创建和关闭次数、共享池借出数、迟到心跳数、停止耗时。要求独占实例归零且创建和关闭数量匹配，归还所有借用，其他启用通道继续正常。`botcore/tron/redis_store.py:307–324` 使用有界缓存，清局部引用不足以证明池已关闭。8 秒、60 秒、65 秒分别服务进程回收、心跳、轮询进度，均不能替代实测连接回收上限。
4. 强制模拟断线、超时、同版本冲突、存储不可用、进程崩溃及重启。出现迟到结果、泄漏、重复领取或无法证明是否发送时，保留失败和核查入口，停止放量。重启先验证意图、来源和版本，不因旧心跳或覆盖失败恢复外发。实际关闭预算、共享池空闲回收方式和观测窗口按资源分别记录，未实测前保持待核实。

## 四、持久化归属和配对回滚

### SQL 模型目录

表名以目标迁移和实际数据库元数据核对。下列是模型声明，不读取实例。Django 的用户、组、权限、会话、管理审计和迁移版本也要随控制面一起保护。

| 定义文件与行号 | SQL 负责的数据及关联模型 |
| --- | --- |
| `botcore/models.py:23–88` | 机器人与去重回执。TelegramBot、TelegramUpdateReceipt。 |
| 89–173 | 客服配置、任务、回复关联和草稿。BotSupportSettings、PrivateSupportTask、SupportReplyLink、SupportReplyDraft。 |
| 174–329 | TelegramUser、TelegramBotUser、TelegramBroadcast、BroadcastDelivery、TelegramGroup、TelegramBotGroup、TelegramGroupMember。用户、群组、私聊关系和投递分别按机器人及其身份核对。 |
| 330–443 | TelegramLoginAccount、BarkBinding、BarkSetupDraft、BarkPersonalNotice。会话、设备及个人投递，链上 Bark 任务另存 Redis。 |
| 444–525 | BotSettings、OperationLogSettings、OperationLog。运行配置、例行日志偏好和已有记录。 |
| 526–742 | TelegramBotButtonPreset、TelegramBotButton、TelegramModuleClone。按钮、预设及克隆关系。 |
| 743–896 | TronAddress、TronFreezeSettings、TronFreezeBroadcast、TronSubscription、Price888Watch、TronSubscriptionDraft。地址配置、快照、预警绑定、订阅与价格条件。 |
| 897–997 | TronNotification、TronBlockCursor、TronTransferEvent、TronAlert。保留作旧归档，不能作为切换后的实时事实来源。 |
| 998 起 | ModuleSwitch、NetworkSwitch、NetworkOption、NetworkHeartbeat、LightsailAccount、LightsailOperation。开关、版本、设置、运行观测和云操作记录。 |
| `botcore/commerce/models.py:30–365` | ShopRechargeDraft、ShopAccount、ShopProduct、ShopOrder、ShopSubscription、ShopLedgerEntry、ShopBalanceAdjustment、ShopCdkSettings、ShopCdkBatch、ShopCdkCode、ShopCdkRedemption。账务、订单、商品、订阅和码核销。 |
| `botcore/commerce/recharges.py:92,152`、`quotes.py:10`、`recharge_notifications.py:12` | ShopReceivingAddress、ShopRechargeRequest、ShopQuote、ShopRechargeNotification。收款配置、充值单、报价与到账通知。 |
| `botcore/private_notices/models.py:9,31,57,89` | PrivateConnection、NoticeChannel、PrivateDelivery、NoticePreference。连接授权、渠道、待发与个人偏好。 |

### Redis 键目录

见 `docs/backend-api.md:751–824`、`botcore/tron/redis_store.py:22–23,72–198,230–275,307–324`、`botcore/tron/redis_import.py:16–21`、`botcore/commerce/chain_receipts.py:21–34`。持久命名空间为 `<TRON_REDIS_PREFIX>:tron:v1`，以下键不使用 TTL。业务保留期和到期清理另按记录执行。

- `revision`、`sequences`、`records:meta` 分别核对提交版本、序列与初始化标志。以下各集合均加 `records:` 前缀。
- 扫块及查询有 `cursor`、`events`、`event_index`、`events_by_tx`、`alerts`、`alert_index`、`permissions`、`resource_baselines`、`transfer_daily`。核事件指针、区块高水位、权限和采样基线，回放同一块不重复累加。
- 投递有 `notification_index`、`notification_bot_retry`、`notifications`、`bark_notifications`。核源去重、各通道独立租约、绑定版本、已确认状态和退避期。
- 冻结监控有 `freeze_signal_index`、`freeze_activity`、`freeze_source_cursor`、`freeze_proposals`、`freeze_checks`、`freeze_check_index`、`freeze_group_notices`、`freeze_group_index`。核候选、源游标、群绑定和索引。
- 充值有 `recharge_by_transfer`、`recharge_checks`、`recharge_check_errors`、`recharge_check_meta`、`recharge_sweep_failures`。核交易索引、回执重试、扫描异常、SQL 对应订单及账本。存在未解决错误时禁止恢复开单。
- `notifications`、`bark_notifications`、`freeze_checks`、`freeze_group_notices`、`recharge_checks` 各有独立的 `<集合>:due` 有序集合，无 `records:` 前缀。核成员、租约与下次尝试时间较晚者对应的分值及完成后移除。不能只比较总数。
- 可重建缓存另有 `dashboard:summary` 10 秒、`tron:monitored-addresses` 60 秒，见 `config/settings.py:120–147`、`botcore/services/dashboard.py:13`、`botcore/tron/address_cache.py:14–40`。缓存失效可回源或重建，持久 Redis 故障要暂停相应工作，不得降级写入缓存或历史归档。

### 迁移与回滚演练契约

1. 用独立数据集覆盖旧关值、缺行、重复升级、并发冲突、租约未到期、结果未知、索引不一致和中途崩溃。先只读预览差异，冻结业务入口、写入、任务领取和外部动作，收尾在途任务。保留受控的设置、审计和恢复记录，单独记录冻结期间控制面变更。
2. 为同一静止业务点分配配对标识。记录应用回滚版本、SQL 迁移版本和业务摘要、Redis 前缀标识、初始化与 revision、上述游标、序列、租约、索引和错误摘要。冻结前后复读两侧，发现漂移则废弃该配对。SQL 与 Redis 各自事务不保证跨库原子性。
3. 在隔离副本升级并重复执行，核对旧键和版本、配置来源、数据库身份和 Redis 前缀。默认前缀随数据库身份派生，变更数据库前必须验证仍指向同一业务命名空间。缺前缀、未初始化、索引孤儿、金额或状态不符时保持停用，不自动导入旧归档补救。
4. 回滚时先冻结，再还原兼容应用和启动连接来源，按同一检查点配对恢复并复读两侧。逐笔比对订单、余额、流水、交易去重及未知发送结果。保留冻结后发生的撤销和安全审计，不能恢复过期授权。严禁清库、只恢复一侧或把已发消息当作可撤回。差异未解释时保留停用与恢复入口。核对无差异后按通道分批恢复，验证旧代际被拒绝且重启不重复执行。

## 五、设置、开关和可见的阻断条件

### 操作流程与字段安全

**目标流程**　选择对象 → 查看来源、权限、已配置标记、现行与待应用版本 → 仅输入变更字段 → 本地格式校验 → 后端按身份与最新版本复核 → 展示影响并保存 → 回读目标、版本和依赖 → 启用或停用 → 观察对应任务及实际结果。撤销和轮换先停用受影响外发，恢复有效来源或重新录入，按适用范围重建客户端、等候任务重新载入或重启，重新核对身份与授权。保存失败应保留可操作的修复路径，不能从服务器取回明文填表。

下表的入口和验收为目标。凭证、登录数据、私有地址、完整连接串、消息正文、可访问链接及预览片段都不得写入证据、日志或错误详情。测试只使用合成占位数据和隔离传输。真实的第三方撤销结果只能以该服务的独立证据确认。

| 前端与后端归属 | 字段、敏感性与基线 | 应用、失败与恢复验收 |
| --- | --- | --- |
| 机器人编辑 → `bots` | `botcore/models.py:23–64`、`api/bot/serializers.py:30–117`。token 只写，SQL 密文优先，token_env_var 属兼容回退。enabled、welcome_enabled、clone_enabled、reply_keyboard_visible、inline_buttons_visible 各管不同意图。 | 不修改凭证时不提交。仅管理身份替换或明确清除，清除前显示是否会恢复环境来源。轮换触发旧身份停用与新身份验证。仅改名称不能触发外发。启停需单机状态证据。 |
| 运行设置 → `settings`，个人账号 → `telegram-accounts` | `models.py:330–380,444–467`、`api/system/serializers.py:28–120`。telegram_api_id 为标识，telegram_api_hash 是只写密文，可继承旧环境。验证码、二次密码和会话分别处理，不进入常规配置。 | 变更后复查登录阶段与已有授权，登录失败不能启动监听。撤销手动许可、后台许可和撤销个人会话分别演练。 |
| 运行设置 → `settings` 的 TRON 参数 | `models.py:448–454`、`docs/backend-api.md:75–96`。tron_api_url 是目标，tron_api_key 基线在 SQL 明文保存，API 只写且有遮罩预览。tron_api_key_append 与替换互斥，tron_api_key_env_var 为兼容来源。 | 验证保留、替换、追加、清除和环境回退。切换服务目标前复核凭证去向。按新版本重建只读 provider，核对采样开关、轮询间隔和阈值。是否改变既有明文存储及如何迁移需单列决策。 |
| 运行设置 → `network-options` | `botcore/network_options.py:20–25,122–157,179–253`、`botcore/api/network_options.py:48–77`。pending 包括 url、allowed_hosts、api_key。smtp 包括 host、port、user、password、sender。webhook 和 email 使用 targets。各组 SQL 密文存储、独立版本、具名员工超管管理。 | 仅缺行时继承。显式清空或解密失败不恢复旧值。换节点须重填或明确清空密钥，换 SMTP 服务器须重填身份、密码和发件人。验证受限目标、回读计数、旧代际失效、停用后无新请求。 |
| 光帆账号与用户设备 | `models.py:381–425,1036–1046`、`api/bot/views.py:292–338`。云端访问密钥对、设备密钥和设备链接为敏感字段。关联具体授权身份和版本。 | 云凭据成对替换，设备绑定需复核机器人和私聊关系。禁用后旧授权不可继续发送，重新绑定不补投旧收件人的消息。 |
| 运行设置 → `runtime-connections` | MySQL 与持久 Redis 的 host、port、username、password，MySQL 的 name，Redis 的 db、tls。连接串及账户信息限后端合并。启动配置为受限本地文件，不能据权限位推断加密。 | 仅检查当前进程。分别标识下次启动、待重启和已生效，按下一节核验。 |

**业务子开关和权限**　以下各项须在对应操作者的前端具备读取、变更、恢复和状态复核入口。只读审查不能证明入口已齐全。不得把身份、业务事件或投递结果伪装成管理员可改开关。

| 目标入口 | 核对项及边界 |
| --- | --- |
| 模块管理、运行设置、机器人管理 | 第一节每个可选键及第三节九项网络许可，模块与网络区分来源。单机启停、欢迎、克隆和两种键盘显示独立。`botcore/api/modules.py:13–39` 要求 modules.manage，常驻能力不得开放关闭操作。 |
| 日志设置、按钮设置 | `models.py:478–482,613` 的 operation_log_enabled、tron_scan_log_enabled、按钮 enabled。分别核对已存值、实际写入或渲染，保留异常报告和审计。 |
| TRON 地址、冻结来源、运行设置 | `models.py:448,751–752,773–810` 的采样开关、地址启用、pending_enabled、指定账号与群绑定。`tron/providers.py:163–179`、`management/commands/monitor_tron.py:114–115` 的采样开关单独核验。`tron/freeze_sources.py:86–105` 区分两个来源的网络。管理来源和用户订阅不能互相覆盖。 |
| 商品、收款、云账号 | `commerce/models.py:92–93,305`、`commerce/recharges.py:96`、`models.py:1039` 的商品启用、商品码、充值码、收款地址和云账号启用。子开关重开须核对父模块和权限。 |
| 本人操作界面与获授权的管理界面 | `models.py:389,817–819,848–852`、`private_notices/models.py:15,47,89–99` 的设备、转入过滤、转账和资源订阅、行情监控条件、通知渠道和分类偏好。本人授权与 Business 连接状态不能由管理员强制伪造。待逐项核实哪些仅在机器人交互中提供，哪些已有后台管理入口。 |

### 数据库与 Redis 并行工作衔接

基线 `config/runtime_connections.py:47–51,136–149,175–218`、`botcore/api/runtime_connections.py:48–76`。进程环境优先，其次为已保存覆盖、旧 dotenv 输入、共享 Redis 回退或默认值。显式保存空值时按字段规则回退。启动环境接管、托管部署、缺文件锁能力或禁用配置加载可能限制页面写入。保留 CSRF 与受限开发直连或超级管理员权限，明确展示只读原因、负责方和恢复路径。

以下行号为本次检查时的**工作树候选**，区别于上述基线。日后文件变动请按函数名复核。仅说明本地实现意图，其他线程的隔离测试报告、独立复测及真实服务结果应各自标明环境、版本与时间。

1. `botcore/services/runtime_connections.py:12–46` 中 `check_runtime_connections` 使用当前 SQL 连接执行常量查询，单独创建 Redis 探测客户端进行 PING。检查时间与成功、断开、未配置状态分项返回。探测失败不得覆盖保存结果，保存后不能用仍在线的旧连接证明新地址可用。PING 也不能替代前缀、初始化、权限或持久化检查。
2. `config/connection_options.py:7–40,55–84,104–128` 中 `edit_connection` 处理兼容连接串及分字段编辑。遗漏或空白密码仅在同一主机、端口、账号、协议下保留原密码。有原密码时，变更任一项要求重填。明确清除整项和保留空白密码分别测试，旧格式无法无损解析时禁止静默改写。
3. `config/runtime_connections.py:207–299,321–322`、`botcore/api/runtime_connections.py:32–86`。核对 saved_version、effective_version、next_start_version、pending_restart、fallback_used、来源、检查时间和 revision。新页面带 expected_revision。兼容旧客户端省略版本时仅能按锁内最新值合并，不能据此保证识别旧页面覆盖。模拟旧版本冲突、重复字段、非法端口、保存被中断及响应丢失。写入结果不确定时先刷新比较版本，不自动再写。
4. 重启前依当前版本单独提交 restore_startup，恢复原覆盖是否存在的语义，核对待重启提示消失。重启后如需回滚，使用第四节预先保留的配对检查点和旧配置，重新提交受控配置、重启隔离进程并核对双方来源、版本、真实驱动连接与业务命名空间。同一启动服务的网页进程和工作进程都需验证。任一进程仍用旧目标时不宣称切换完成。
5. 首次数据库引导、加密根密钥托管、控制面不可达时的恢复及托管部署的启动接管可能需要初始化渠道。原因分别是尚无可用控制面、不能依赖自身解密、失去在线写入路径和部署方持有配置。它们不能承载日常业务开关。必须列出适用环境、救援责任、覆盖优先级与恢复后验证方式。可安全在线配置的日常参数一律从前端发起。

### 保存与运行状态验收

每项展示对象、配置意图、有效状态、版本、依赖、运行观测时间、原因及处理入口。下表是语义契约，具体 HTTP 响应和字段名以对应接口契约为准。

| 可观测情况 | 显示与操作者下一步 | 反向验收 |
| --- | --- | --- |
| 常驻或主动关闭 | 常驻标识或明确显示已关，可选项保留重开入口 | 不得关闭基础功能，停用不删除历史或改变子意图。 |
| 保存为开但依赖关闭 | 列出全部阻断项，跳到模块、单机、网络、账号、配置或存储对应位置 | 切换一项只消除这一项阻断，不连带开启其他许可。 |
| 缺权限、身份无效、凭证缺失 | 展示可安全披露的原因、所需角色、登录或更新凭证入口 | 绕过页面直提也拒绝，不回显敏感字段，不丢原授权记录。 |
| 校验失败、版本冲突、响应丢失 | 分别显示输入错误、需刷新、保存结果待核对 | 回读目标键、完整版本和意图，拒绝错对象、旧回包和假成功。 |
| 已保存待重启或重载 | 并列当前与目标版本、影响范围、重启或撤销路径 | 原连接仍可用不能消除待重启提示。 |
| 启动中、就绪、按需调用 | 区分进程存在、特定通道就绪与最近一次调用结果 | 无独立常驻任务的模块不得伪造运行心跳。 |
| 存储不可读、心跳过期、请求超时、迟到结果 | 显示未知、失联或失败和最后有效时间，允许安全重查 | 拒绝旧代际，不能用普通轮询证明群发或用共享心跳证明单机在线。 |
| 排空中、已停、停止超时 | 展示在途量、未释放资源和人工核查路径 | 无释放证据不得报已停，未核查的外部结果不自动重试。 |

## 六、决策和阶段交接

- **P0 采用的实现边界**　D-02、03、04、11、16、18 按首节及第五节执行。优先完成基础管理，P2 固定设置与状态契约，P3 核实运行生命周期，P4 验证真实前端的菜单、直达和共享入口。P5 只做 welcome 试点，P6 按依赖逐模块验证，P7 进行配对演练。P5 前需先有机器人管理验收证据。
- **需按实现核实**　D-05、06、07、10、12、13、19 分别核对客户端兼容、各任务未知结果处置、实际停止上限、并行变更衔接、资源观测窗口、旧 logs 对两类日志的影响以及热加载和重启边界。所有旧关值、同名配置和原先未覆盖的共享入口均须有逐项测试记录。
- **需业务或部署方确认**　D-01 暂沿用全局作用域，多项目共享时如何隔离另定。D-08、09 保留人工核对和历史，不擅自补单或清理。D-14、15 需落实目标环境的冻结与配对备份机制，D-17 核准实际初始化例外。涉及新增授权、变更历史保留规则、不可逆操作和真实外部结果时只记录待确认事项。
- **证据门槛**　每阶段记录对应基线、工作树增量、测试环境、步骤、实际结果、脱敏计数、未验证项和失败处置。未独立复核的并行报告单独列出。此清单仅提供静态盘点及验收条件，不能替代实际测试记录、P0 未决事项审结、后续阶段准入或上线验收。
