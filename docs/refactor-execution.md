# Bot 开发底座重构执行记录

2026-12-23，基线为 main 的 8295ed8540171be759937a63b6fd7bfabad7b901 加本地未提交修改。初始 12 个跟踪文件和 3 个未跟踪文件见[工作树清单](refactor-inventory.md)。已在此基础上衔接数据库和 Redis 连接设置。以下是[阶段准入条件](refactor-plan.md)对应的本地证据。下游独立试验不代表上游已完成验收。本轮未提交、推送、部署或访问生产。

本记录于 13:24 之后补入最终前端回归和浏览器复验结果。工作树仍是共享未提交状态，不能视为提交、发布、部署或业务上线验收。

## 验收目标与实测范围

二次开发项目可以关闭不用的业务。关停后，具有权限的操作者仍能管理机器人、用户群组、公开资料、按钮和运行配置，从模块管理重新开启业务。实际收发仍需对应许可、身份和任务。界面应明确显示哪一步未完成，后台在接单、领取和外发前各自复核。关闭期间保留历史、撤销、审计与幂等进度。

| 阶段及依赖 | 实施与复核方法 | 实际结果与未决门槛 |
| --- | --- | --- |
| P0 盘点 | 对照[基线清单](refactor-inventory.md)与[模块注册](../botcore/modules.py)，逐项核对旧键、缺行、关闭和重开。 | 原 28 键加单人私聊发送，共 29 键，5 个常驻、24 个可切换。机器人管理独立常驻。手动账号许可在三个入口共用一条记录。目标环境是否共用一套全局开关仍需部署方核对。 |
| P1 依赖 P0 | 先验[机器人编辑、停止、启动](../botcore/tests/test_core_module_contract.py)，再验用户、群组、资料和按钮。用[单机时序](../botcore/tests/test_bot_polling_status.py)模拟首次拉取、快速停启、跨机器人和过期结果。 | 配置启动可被明确阻断。仅当前机器人身份核验和首次拉取成功才显示轮询中。新建、换令牌或清除后保持停止。旧请求不再处理下一条更新。真实身份、首轮、回调和资料变化待[本人联网实测](test-bot-acceptance.md)。 |
| P2 依赖 P1 | 复核[当前与下次启动配置](backend-api.md#runtime-connections)，用合成配置保存两个目标、模拟过期页面、逐项撤销和[损坏后恢复](../botcore/tests/test_runtime_connection_lifecycle.py)。 | 浏览器观察到过期写入返回 409，待重启数从 2 到 1 再到 0。同一目标可保留密码，敏感目标变化需重新输入。检查仅面向当前 Web 连接。启动环境接管时显示来源。旧客户端省略版本仍有覆盖风险。尚未验证真实新目标及全部工作进程切换。 |
| P3 依赖 P2 | [监督器测试](../botcore/tests/test_network_supervisor.py)启动本地子进程，切换独占与共享任务。[投递边界](../botcore/tests/test_delivery_module_boundary.py)覆盖在途停用、线程退出、重新领取和迟到心跳。 | 关闭最后一条私聊队列可保留轮询。群发退出不覆盖客服进度，客服心跳不能放行群发。连接关闭调用有替身断言。真实连接池借还、资源回收时限和每条外发的未知结果处置仍缺逐项证据。 |
| P4 依赖 P1 至 P3 | [路由回归](../frontend/apps/web-antd/src/router/guard.test.ts)与[服务端拦截](../botcore/api/module_middleware.py)配合浏览器核查直达、跨标签、权限收回和响应乱序。 | 关闭可选项后抽查 9 个基础和常驻入口保留、9 个可选入口隐藏。慢请求时阻止旧窗口继续写入。非托管实例可打开版本管理，部署接口返回 404。托管版本操作未测。 |
| P5 依赖 P4 | [欢迎及导航](../botcore/middleware/welcome.py)在模拟更新下核对全局与单机开关、旧回调、无按钮和群组成员计数。 | 欢迎关闭后仍能更新公开资料和使用可用菜单。重开不追发关闭期间的新欢迎。已持久化的回复按原进度处理，外部成功但回执丢失时仍有重复风险。 |
| P6 依赖 P5 | 管理页逐一切换并恢复 24 个可选模块与 9 个网络许可，核查[运行依赖](../botcore/network_health.py)、[私聊队列](../botcore/bot/private_lanes.py)与[单发提交](../botcore/bot/broadcasts.py)。 | 浏览器记录 66 次成功 PATCH，含共用许可。核对 13 项后台任务的条件和处理入口。开关往返不能证明每项业务均已独立验证在途、资源释放及实际送达。涉及账号、云和外部通知的真实副作用未执行。 |
| P7 依赖 P6 | 在隔离 MySQL 演练 0061 到 0062、重复升级、回退和再升级。在 SQLite 与内存 Redis 替身中演练[配对恢复](../botcore/tests/test_refactor_recovery.py)。 | 迁移往返通过。配对错位、索引损坏、游标丢失、SQL 入账后 Redis 确认前崩溃与重放已有回归。持久 Redis 重启、真实双存储恢复、冻结期间新增撤销和审计的合并仍未验收。 |

## 回归与失败处置

- 隔离 MySQL 首轮发现测试遗漏 Redis 替身，网络审计阻断了对虚构地址的解析。已在[只读链上网络测试](../botcore/tests/test_tron_live_network.py)注入内存仓库，未放宽网络限制。
- 修复模块关闭后旧心跳误报、冻结采集来源判断不一致和群发退出覆盖客服心跳。[两项时序回归](../botcore/tests/test_network_control.py)先复现失败，再在两个数据库上通过。浏览器合成心跳复查中，关闭群发后客服仍就绪，重开群发须等新版本进度。
- 修复生成收件人期间关停重开仍能入队的问题。旧的未提交预览需重新生成，已提交批次按原确认核对。权限复查期间再次收到模块变化时，等待旧请求结束后重新读取会话。

## 最后一轮本地证据

各项单列，不累加复跑、子集或不同数据库上的相同测试。日志名供本机短期查证，临时目录可能被系统回收。复跑范围见[开发规范](development-standards.md)和[工作流](../.github/workflows/ci.yml)。仅用独立测试库、合成配置及模拟对外传输。

| 检查 | 结果 | 证据文件 |
| --- | --- | --- |
| Django botcore.tests，SQLite | 1947 项，1940 通过，7 跳过，退出 0，销毁测试库 | /tmp/bot-pipeline.j51LRM0f/all8.log |
| Django botcore.tests，独立 MySQL，关闭 TCP | 1947 项，1937 通过，10 跳过，退出 0，销毁测试库并停止专属实例 | /tmp/botmys-r8.WJ4jyT6L/suite.log 与 suite-tests.log |
| Django 系统检查与迁移漂移 | 无问题，无模型迁移差异 | 同 SQLite 目录 check8.log、drift8.log |
| 前端完整 Vitest | 86 文件、925 项通过，退出 0 | /tmp/bot-pipeline.j51LRM0f/vitest9.log |
| Vue 类型检查、生产构建和最近四个前端文件静态检查 | 类型检查、生产构建、ESLint、Oxlint、格式检查通过。构建仍有组件同时静态和动态导入的分包警告 | /tmp/bot-pipeline.j51LRM0f/types9.log、build9.log、eslint9.log、oxlint9.log、fmt9.log |
| 部署与脚本测试 | 137 项和 45 项通过，脚本含 10 项身份核验模拟用例 | /tmp/bot-extra-ci.p8OAXwFT/deployment-final.log 与 scripts-final.log |
| Chrome、隔离 SQLite、模拟 Telegram 与合成心跳 | 开关往返、窄屏、启停、连接撤销、权限与共享心跳场景通过 | /tmp/bot-e2e.Oj1pPAb9/ 下 toggles.perms.log、responsiveDirectory.tasks.log、runtime.tasks.log、conn.perms.log、accountPerm.perms.log、race.perms.log、sharedPulse.shared.log |
| Chrome 配置读取和启停复验 | 修复前 `_app.config.js` 404 会在页面发请求前解构失败。使用最新 `dist-api9` 的隔离构建后，8 组配置场景均能启动页面，16 次启停请求均返回 200，页面显示网络关闭并最终回读停止。禁用 Cookie Store 后默认同源路径和显式网关路径仍通过。开发代理场景也通过，刷新后仍显示配置停止 | /tmp/bot-e2e.Oj1pPAb9/apiMissing.restore.log、apiShared8.shared.log、apiCookie.isolated.log、apiDev.proxy.log；构建目录 /tmp/bot-pipeline.j51LRM0f/ui/apps/web-antd/dist-api9 |

按跳过测试名核对，两侧 17 个跳过项均在另一侧通过。SQLite 缺少相应多连接行锁与排序规则。MySQL 跳过部分索引、SQLite 内存镜像及写锁测试。本机 MySQL 报告版本 26.10.0，CI 指定 8.4，不能据本次本机结果认定对应 CI 通过。

## 最新浏览器修复证据

- 配置脚本缺失的失败已在隔离浏览器中复现，证据为 `apiMissing.restore.log`。修复后的共享配置读取会把缺失或空配置当作空对象，业务请求客户端在没有有效运行配置时使用同源 `/api`，后台会话请求不会误走机器人业务路径。
- `apiShared8.shared.log` 覆盖空文件、空对象、数字、普通对象、未定义、空字符串、空白字符串和显式网关八组场景。其余七组和显式网关均没有页面错误或外部请求，启停回读结果为停止。
- `apiCookie.isolated.log` 在浏览器没有 Cookie Store 时复核同源和显式网关路径，CSRF 请求仍由回退读取机制提供。
- `apiDev.proxy.log` 在无 `.env` 的 Vite 副本通过本机代理访问隔离 Django，机器人启动和停止均返回 200，刷新后保持配置停止。两个临时服务已关闭，端口 2013 和 2014 已释放。
- 以上均使用合成账号、隔离 SQLite 和模拟传输，禁止据此声称真实网关、真实 Telegram、真实 SQL/Redis 或生产已经验收。

## 放行前的剩余条件

1. 由本人按[专用 Bot 手册](test-bot-acceptance.md)核对身份、首次轮询、私聊和按钮、资料、停止重启、阻断恢复及收尾。当前各项均待实测。无凭证 HTTPS 可达仅说明入口可达。
2. 在独立持久 Redis 和目标 SQL 版本上按[配对契约](refactor-inventory.md)复核同一停写点、前缀、游标、索引、租约、账本及恢复期间的管理变更。任何一侧漂移或存在不明外发，继续停用受影响通道并逐笔核对，不自动补发。
3. 按通道记录关闭前、关闭提交时、超时点和重启后四次采样。核对新领取和未发请求增量为零、独占进程与连接归零、共享借用归还、其他通道持续工作。停止超时或结果不明不得放量。监督器的等待时间不能替代实际连接释放测量。
4. 回退先冻结写入、排空旧线程并核对确认状态。按[迁移说明](managed-deployment.md#单机轮询升级与回退)恢复兼容应用、启动来源及同一检查点。逆迁移删除停机版本，再升级初值为空。旧版本无法表达单发暂停时保持群发关闭。差异未清前不得开放外发。
