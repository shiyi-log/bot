# Bot 全量测试计划

## 基线与门槛

首轮基线为 `main@c5183dc`（v0.9.9 加上并发扫块、限流换 Key 和重定向凭据保护）。v1.0.0 候选还纳入主线 `3e4aae7` 的常驻逐块扫描和启动积压规则。每轮以实际候选 SHA 为证据索引。适用范围包括 Django API、Vben、Telegram Bot 与个人账号、客服、TRON 订阅和通知、商城、SQLite、MySQL、Redis、Fuwu 制品及 Docker 托管部署。 [后端 API 契约](backend-api.md) · [版本记录](version-record.md)

| 门槛 | 通过条件 |
| --- | --- |
| 全量离线回归 | SQLite、MySQL 8.4、Vben、发行工具和托管测试通过。隔离 Redis、浏览器主流程、迁移和恢复用例有执行证据。测试套件声明的数据库专属跳过须记录原因。 |
| 对外发布 | 同一候选 SHA 的离线回归、制品核对、托管部署冒烟和真实 Telegram Bot、Telethon、TRONGrid 联调通过。权限、凭据、账本、游标、数据完整性和回退缺陷阻塞发布。 |
| 公开部署 | 正式认证和授权生效，匿名与越权访问按 [后台权限矩阵](access-control-matrix.md) 拒绝。逐角色验收通用 API、版本管理、客服、运行连接和商城审核，并在正式 HTTPS 入口确认登录、Cookie 和 CSRF。 |

## 环境与执行入口

- 使用干净的独立检出、临时 SQLite、独立 MySQL schema、专用 Redis 7.4 和独立 Compose 项目。使用合成凭据和独立 Redis 前缀。离线环境关闭 Telegram Bot、个人账号和 TRON 三个网络开关，需要故障和重放时使用假 Telegram、假 Telethon 和假节点。
- 数据包括空库、旧版数据库副本和当前合成数据。准备两个机器人和用户、第 101 个机器人和群组、负群组 ID、中文及 emoji、货币最小单位、`uint256` 授权值、两个商城币种、最后一件库存、已有账本和待审充值。故障场景使用可控回包顺序、断线和进程退出。
- 浏览器离线验收分别启动 Django 和 Vite，优先使用 `2001` 和 `2000`，占用时使用 `2000–2020` 内不同的空闲端口，并用 `BOT_DEV_BACKEND_URL` 指向实际后端。双回环一键启动会主动打开 Bot 子进程网络，启动器专项使用假传输。连接设置的实际落盘测试在无真实 `.env` 的隔离检出运行，`PYTHON_DOTENV_DISABLED` 留空以启用连接设置文件。

在仓库根目录准备 SQLite 运行环境。所有测试命令须共享本轮生成的签名和加密密钥。

```bash
uv sync --locked --python 3.12
export DEBUG=0 PYTHON_DOTENV_DISABLED=1
export ENABLE_TELEGRAM_NETWORK=0 ENABLE_TELEGRAM_ACCOUNT_NETWORK=0 ENABLE_TRON_NETWORK=0
export DATABASE_URL= REDIS_URL= TRON_REDIS_URL=
export SECRET_KEY="$(uv run --no-sync python -c 'import secrets; print(secrets.token_hex(32))')"
export CONFIG_ENCRYPTION_KEY="$(uv run --no-sync python -c 'import secrets; print(secrets.token_hex(32))')"
bot_test_dir=$(mktemp -d)
export SQLITE_NAME="$bot_test_dir/bot.sqlite3"

uv run --no-sync python manage.py test botcore.tests
uv run --no-sync python manage.py check
uv run --no-sync python manage.py makemigrations --check --dry-run
uv run --no-sync python -m unittest discover -s scripts -p 'test_*fuwu_release.py'
PYTHONPATH=deployment uv run --no-sync python manage.py test deployment.tests
bash -n scripts/start-dev.sh
```

MySQL 在隔离的 8.4 服务中设置 `DATABASE_URL`，为测试账号授予隔离业务库和临时 Django 测试库的权限。执行 `uv sync --locked --extra mysql`，再用 `uv run --no-sync python manage.py` 依次运行 `migrate --noinput`、`check --database default` 和 `test botcore.tests --noinput`。CI 使用 Python 3.12。 [CI 工作流](../.github/workflows/ci.yml) · [SQLite 到 MySQL 迁移](../README.md#将已有-sqlite-实例迁到-mysql)

前端使用 Node `22.22.0`、pnpm `10.33.0`，在 `frontend/` 运行以下命令。

```bash
pnpm install --frozen-lockfile
pnpm --filter @vben/web-antd typecheck
pnpm exec vitest run apps/web-antd/src/views/telegram \
  apps/web-antd/src/api/bot-api-error.test.ts \
  apps/web-antd/src/api/private-support.test.ts \
  apps/web-antd/src/api/request-csrf.test.ts \
  packages/@core/ui-kit/form-ui/__tests__
pnpm --filter @vben/web-antd build
```

## 全量回归矩阵

| 编号 | 测试范围 | 预期结果 |
| --- | --- | --- |
| API-01 | 总览、设置、机器人、按钮、账号、用户、群组、成员、TRON 地址、事件、提醒、日志 | 按钮编辑、移交、删除分别验证原归属和微秒版本，检查旧端省略条件与错误条件的 `400/404/409`。按契约校验响应与写入，覆盖筛选、排序、空页、默认 20 条及上限 100 条、无效输入、缺失资源和只读端点的 `405`。比较 64 位 Telegram ID 在数据库、原始 JSON 和页面上的值，包含 `9007199254740993` 和负群组 ID。货币最小单位及 `uint256` 按字段契约验收。 |
| BOT-01 | 多机器人、独立启停、资料同步、增改删和克隆 | 验证令牌省略、替换、清除、环境回退及错误密钥的拒绝路径。首次取得身份和成功轮询才记录启动。替换等待旧轮询退出，旧请求不能覆盖新资料。克隆默认停用并使用独立凭据，带受保护商城记录的机器人删除返回 `409`。 |
| BOT-02 | 命令、欢迎、成员采集、按钮和更新重放 | 覆盖 `/start` 参数、命令目标、`/id`、`/chatid`、先群后私、并发私聊、本人入群和普通发言。非法模板及 128 字克隆不得卡住下一条更新。核对 URL 与模块、消息与键盘、可见性、旧回调和群聊限制。中间件按顺序执行并保留失败 offset，48 小时内同身份重放只计一次，多个回复失败后只续未确认部分，发送结果未知允许重发当条。 |
| ACC-01 | 个人账号及会话 | 覆盖国际手机号、发码、重发、验证码、二级密码、关闭后续登、检查、过期和本地删除。只有可用 `logged_in` 会话可检查，迟到操作不得覆盖新状态。核对 `400/409/429/502/503` 和凭据脱敏。 |
| SUP-01 | 私聊客服和实时查询 | 分别验证回环调试、代理、超级管理员会话和 CSRF。换身份后的旧名单写入返回 `409`。验证命令、引用或草稿、订阅输入、键盘、地址查询和普通消息的分流。覆盖媒体、多目标部分失败、撤权、草稿与引用过期。实时查询与 `/monitor` 快照保持各自语义。 |
| SUB-01 | 个人中心、地址订阅、通知 | 按机器人身份及用户隔离，验证每人每机器人 10 地址、私有备注、仅入账与双向、阈值等号、暂停、恢复、删除及 `gram`/`888` 提示。重复事件只入队一次，并发身份限流按两种返回顺序合并到最晚截止时间且保留预算。验证 90 秒租约、身份与订阅复查、失败恢复、`400/403`、`401`、`429` 和有限重试。 |
| TRON-01 | 地址、快照、资源提醒与密钥 | 核对 Base58Check、TRX/USDT、资源、交易和单地址错误。分别模拟账户、交易和资源错误，恢复到同值无新提醒。检查配置热更新、Redis 未就绪时零节点请求、后台改名保留快照、恢复后旧提醒取消。首个基线静默，慢响应保留较新快照，相同采样幂等。验证 Key 顺序、追加去重、替换或清除、环境兜底和并发。重定向请求省略 Key。 |
| TRON-02 | 链头、并发扫块和 API 限流 | 断开 MySQL 空闲连接后从原游标重试。用大小写不同的同一交易重放，验证原文、不同合约下标及提醒去重。同一批区块串行与四路并发结果一致。覆盖确认深度、`--once` 固定目标、常驻每轮刷新链头并提交至多一块、乱序、错块、缺块和停止。常规追赶、`--once` 和同一托管监督进程自动重启时从持久游标逐块续扫。首次常驻启动验证 50 和 51 块积压边界。跳过时将最新可扫块的事件与游标原子提交，跳过区块不回补提醒和商城凭证。已确认失败保留原游标，未知提交从持久游标恢复且本进程不再次尝试启动跳过。验证跳过日志独立于进度日志开关，并核对链头和最近已提交高度。验证并发共享 `401` 换 Key 和 `429`、带有效 `Retry-After` 的 `403`、JSON 限流冷却。以 40 块、每请求 50 ms 记录串并行耗时和请求数。 |
| SHOP-01 | 自动充值与旧申请兼容 | 私聊选币种、输入金额、分配唯一尾数、查看独立订单号。覆盖交易所普通提现、错额、自转、换址、固化回执、USDT 日志、延迟确认、区块重组、停机积压和过期。验证同笔并发与 Redis 确认丢失只产生一条流水，通知写入失败整体回滚，投递超时、限流和换 Bot 后安全重试。后台按机器人查单、配置地址，旧人工单仍可核验，新单不可人工改账。 |
| SHOP-02 | 储值、下单和交付 | 覆盖两个币种、十分钟报价、过期、改价、余额不足、末件库存并发及重复确认。订单、扣款和扣库存一次提交，失败整体回滚。核对订单价格快照、本人记录和交付权限。 |
| DATA-01 | SQLite/MySQL、连接设置 | 空库及 `0025` 旧版副本迁移到 `0026`，复跑迁移。检查旧关联标记为已私聊且计数不变，新关系默认未私聊，反向迁移保留原计数。按 README 流程将副本迁到 MySQL，核对主键、关系、余额、库存、订阅、JSON、旧加密凭据和已有 Redis 前缀。连接设置验证文件 `0600`、环境覆盖、保存原子性、重启生效、托管拒绝和配置恢复。 |
| DATA-02 | Redis 持久化、缓存和恢复 | 验证 `repair_tron_indexes` 预览无写入、只补缺失项、跨页冲突、异常列表、中断续跑、重复执行及无自动记账或投递。空库和旧 SQL 执行 `import_tron_redis`，复跑保留游标、索引与租约。用真实 Redis 验证事务冲突、未知提交、断线、AOF 重启和同批 SQL/Redis 备份恢复。持久数据无 TTL，故障时游标不推进，事件和提醒 API 返回 `503`。验证 10 秒总览及 60 秒地址缓存和故障回退。`prune_tron_notifications --days 30` 只清理符合条件的终态，保留待发、去重索引和链上证据。 |
| UI-01 | Vben 11 个入口 | 双页交叉保存时检查同归属冲突、已移交按钮、只传变化字段，筛选后末页失效回到第一页，切换机器人后旧响应丢弃。Chromium 核对总览、机器人、账号、按钮、用户、群组、成员、TRON、设置、日志、版本管理。真实本地 API 验证业务写入，使用假响应覆盖失败恢复、乱序、防重复提交及表单目标绑定。覆盖机器人活跃页刷新、客服会话、连接重启提示、第 101 项深链接、`?tab=alerts`、桌面和 390px 窄屏、键盘、深浅主题和打印，并用静态构建验证 hash 路由、同源 API 和 Django 后台分流。 |
| OPS-01 | 启动器、日志和生产配置 | 验证端口回退与耗尽、IPv4 与 IPv6 回环代理、迁移失败、同库锁与接管、信号退出清理、日志热开关及最近 1,000 条保留。写日志失败保留原响应。生产拒绝 DEBUG、缺失签名密钥或加密密钥，日志和错误响应省略合成凭据及消息正文。 |
| AUTH-01 | 正式后台会话与角色 | 按权限矩阵验证匿名、停用、撤组、只读、运营、商城审核及超管的合法与越权请求。验证登录和注销的 CSRF、受限页面直达、运营混合字段拒绝、审核员越权改账拒绝、旧 Django 模型权限无法扩大正式后台授权。 |
| AUTH-02 | 正式后台密码登录限流 | 验证四个登录入口共用账号、直接来源及实例额度，客户端转发头无法绕过额度。覆盖多进程计数、过期、`429` 和 `Retry-After`、计数文件不可用的 `503`，以及正常会话、CSRF 和注销。演练旧版本会话在升级和回退后继续使用。 |
| REL-01 | Fuwu 打包和安装 | 校验同一候选 SHA 的 manifest、摘要、版本、归档、锁文件和静态站点。用本地制品验证 Django 超管可打开商城充值审核模板并处理隔离申请，核对重复发布、损坏制品拒绝和失败重跑。 |
| REL-02 | Docker 升级、回退和恢复 | 从 `1.3.0` 升至 `1.4.0`，核对旧申请订单号与审核入账，再用合成固化凭证重复核对自动订单。用合成的 `1.4.1` 升级和回退，验证同迁移图保留实时 U 价按钮、回调文案、二级菜单、键盘摘要、目录、新旧私聊标记、两笔独立入账和待发通知。验证拒绝回退至 `1.3.0`、`1.2.0`、`1.1.0`、`1.0.2`、`1.0.0`、`0.8.1`，覆盖损坏制品、迁移与健康失败以及切换中重启。验证 SQLite 健康检查、浏览器重连、会话和后台进程恢复。切回旧 SQL 版前停扫块与投递，保全已提交的 Redis 与账本。 |

## 对外发布实测

1. 在隔离 SQLite 卷执行 Docker 浏览器冒烟，使用实际候选归档验证最新发布到候选的升级。记录冒烟脚本输出的候选提交和归档 SHA256，与独立发行打包的结果核对。独立 MySQL 部署按数据库备份和迁移流程演练。保留健康检查和恢复证据。 [Docker 托管部署](managed-deployment.md)
2. 用专用测试 Bot、私聊和测试群验证轮询、欢迎、按钮、客服媒体与回复及通知。用测试账号验证验证码、二级密码和会话检查。用 TRONGrid 读取测试地址、资源和已有区块，与独立只读来源核对高度、交易和金额。商城审批使用合成资金样本，真实链上验收限于读取。
3. 以上发布门槛通过后，按 Fuwu 发行流程操作。正式发布后以只读方式复核版本化 manifest 和 `stable` 指针，确认指向审核过的制品。 [Fuwu 发行流程](fuwu-release.md)

## 证据与关闭标准

每个用例记录 `编号 / SHA / 环境与数据版本 / 预期与实际 / 退出码或证据 / 结论 / 缺陷链接`，结论使用**通过、失败、阻塞、未执行**。保留脱敏的 CI 日志、浏览器截图、制品摘要，以及迁移前后的行数、余额、库存、游标和通知计数。修复后复跑失败用例、受影响的并发或恢复用例及对应门槛。已有版本历史可用于对照，验收以候选 SHA 的运行结果为准。
