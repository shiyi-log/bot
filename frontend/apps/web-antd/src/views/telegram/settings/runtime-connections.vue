<script setup lang="ts">
import type { PrivateSupportSession } from '#/api/private-support';
import type {
  RuntimeConnectionField,
  RuntimeConnectionHealth,
  RuntimeConnections,
  RuntimeConnectionsUpdate,
} from '#/api/runtime-connections';

import {
  computed,
  onBeforeUnmount,
  onMounted,
  reactive,
  shallowRef,
  useId,
} from 'vue';

import {
  Alert,
  Button,
  Card,
  Checkbox,
  Form,
  FormItem,
  Input,
  Tag,
} from 'ant-design-vue';

import {
  getPrivateSupportSession,
  loginPrivateSupport,
} from '#/api/private-support';
import {
  getRuntimeConnections,
  RuntimeConnectionsApiError,
  saveRuntimeConnections,
} from '#/api/runtime-connections';

const fields = [
  {
    title: '数据库',
    name: 'MySQL',
    fallback: '使用默认 SQLite 数据库',
    field: 'database_url',
    key: 'database',
    label: 'MySQL 连接地址',
    placeholder: 'mysql://用户:密码@主机:3306/数据库',
  },
  {
    title: 'TRON Redis',
    name: 'TRON Redis',
    fallback: '未配置 TRON Redis',
    field: 'tron_redis_url',
    key: 'redis',
    label: 'TRON Redis 连接地址',
    placeholder: 'redis://主机:6379/库号',
  },
] as const;

type Operation = 'load' | 'login' | 'save';
type ConnectionKey = (typeof fields)[number]['key'];

const controller = new AbortController();
const fieldId = useId();
const commonInputs = [
  { key: 'host', label: '主机' },
  { key: 'port', label: '端口' },
  { key: 'username', label: '用户名' },
  { key: 'password', label: '密码' },
] as const;
const inputs = {
  database: [...commonInputs, { key: 'name', label: '数据库名' }],
  redis: [...commonInputs, { key: 'db', label: '库号' }],
} as const;
const connections = shallowRef<RuntimeConnections>();
const loginSession = shallowRef<PrivateSupportSession>();
const operation = shallowRef<Operation>();
const unavailable = shallowRef(false);
const failure = shallowRef('');
const checkFailed = shallowRef(false);
const receipt = shallowRef('');
const restore = shallowRef<ConnectionKey>();
const invalidFields = shallowRef<RuntimeConnectionField[]>([]);

function emptyDraft() {
  return {
    host: '',
    port: '',
    username: '',
    password: '',
    name: '',
    db: '',
    tls: undefined as boolean | undefined,
  };
}

const drafts = reactive({
  database: emptyDraft(),
  redis: emptyDraft(),
  database_url: '',
  tron_redis_url: '',
});
const clears = reactive({ database_url: false, tron_redis_url: false });
const loginForm = reactive({ password: '', username: '' });

const busy = computed(() => operation.value !== undefined);
const locked = computed(() => busy.value || checkFailed.value);
const pending = computed(() => {
  const updates: RuntimeConnectionsUpdate = {};
  const current = connections.value;
  let error = '';
  if (!current || current.managed) return { updates, error };
  for (const { field, key, name } of fields) {
    const { editable, options, configured } = current[key];
    if (!editable) continue;
    if (clears[field]) {
      updates[field] = '';
      continue;
    }
    // 旧后端和含特殊参数的 URI 继续沿用只写地址，不能和分项更新混用。
    if (!options) {
      const uri = drafts[field].trim();
      if (uri) updates[field] = uri;
      continue;
    }
    const draft = drafts[key];
    const changes = {
      ...(draft.host.trim() && { host: draft.host.trim() }),
      ...(draft.username.trim() && { username: draft.username }),
      ...(draft.password.trim() && { password: draft.password }),
    };
    const port = draft.port.trim();
    if (port) {
      if (!/^\d{1,5}$/u.test(port) || Number(port) < 1 || Number(port) > 65_535)
        error = name + ' 端口须为 1 至 65535 的整数。';
      else if (Number(port) !== options.port)
        Object.assign(changes, { port: Number(port) });
    }
    if (key === 'database') {
      if (draft.name.trim())
        Object.assign(changes, { name: draft.name.trim() });
    } else {
      const db = draft.db.trim();
      if (db) {
        if (!/^\d{1,10}$/u.test(db) || Number(db) > 2_147_483_647)
          error = 'Redis 库号须为 0 至 2147483647 的整数。';
        else if (Number(db) !== options.db)
          Object.assign(changes, { db: Number(db) });
      }
      if (draft.tls !== undefined && draft.tls !== options.tls)
        Object.assign(changes, { tls: draft.tls });
    }
    if (Object.keys(changes).length === 0) continue;
    if (!configured && !draft.host.trim())
      error ||= name + ' 首次配置需填写主机。';
    if (
      !configured &&
      key === 'database' &&
      (!draft.username.trim() || !draft.name.trim())
    )
      error ||= '首次配置 MySQL 需填写用户名和数据库名。';
    updates[key] = changes;
  }
  return { updates, error };
});
const hasChanges = computed(
  () => !!pending.value.error || Object.keys(pending.value.updates).length > 0,
);

function statusText(key: ConnectionKey, fallback: string) {
  const status = connections.value?.[key];
  if (checkFailed.value) return '请先刷新核对配置';
  if (status?.lifecycle?.fallback_used) {
    return status.lifecycle.fallback_source === 'environment'
      ? '将使用运行环境的 REDIS_URL 备用连接'
      : '将使用启动设置的 REDIS_URL 备用连接';
  }
  if (status?.source === 'environment')
    return '运行环境优先，此项只读。请联系部署者调整启动环境。';
  if (!status?.configured) return fallback;
  return status.lifecycle?.saved_version === null
    ? '沿用启动设置'
    : '已配置连接';
}

const checkActions = {
  database_check_failed:
    '管理员会话、机器人设置和业务读写可能受影响。请暂停新任务，核对在途结果、数据库服务、驱动及访问权限。无法启动时由部署者恢复已验证备份。',
  redis_check_failed:
    'TRON 扫块、链上充值核验和提醒投递可能受影响。请暂停相关新任务，核对在途结果、Redis 服务、权限与 TLS 设置，再刷新检查。',
  redis_not_configured:
    'TRON 扫块、链上充值核验和提醒投递需要持久 Redis。请配置并重启，再核对命名空间和后台任务。',
};

function placeholder(
  key: 'database' | 'redis',
  input: keyof ReturnType<typeof emptyDraft>,
) {
  const connection = connections.value?.[key];
  const options = connection?.options;
  if (!options) return '';
  if (input === 'port' || input === 'db') return String(options[input]);
  if (input === 'username' && !options.username_configured)
    return key === 'redis' ? '可选' : '首次设置必填';
  if (input === 'password' && !options.password_configured) return '可选';
  return connection.configured ? '已设置，留空保留' : '首次设置必填';
}

const healthLabels: Record<
  RuntimeConnectionHealth,
  { color: string; text: string }
> = {
  connected: { color: 'success', text: '已连接' },
  disconnected: { color: 'error', text: '连接失败' },
  not_configured: { color: 'default', text: '未配置' },
  unknown: { color: 'default', text: '未检测' },
};

const checks = computed(() => {
  const current = connections.value;
  if (!current) return [];
  return fields.map(({ key, title }) => {
    const { checked_at, status, lifecycle } = current[key];
    const checking = busy.value;
    const reason =
      checkFailed.value || checking ? null : lifecycle?.check_reason;
    const date = checked_at ? new Date(checked_at) : null;
    const engine = key === 'database' ? current.database.engine : undefined;
    let connectionTitle: string = title;
    if (engine === 'sqlite') connectionTitle = 'SQLite 数据库';
    else if (engine === 'mysql') connectionTitle = 'MySQL 数据库';
    return {
      title: connectionTitle,
      ...(checking
        ? { color: 'processing', text: '检查中' }
        : healthLabels[checkFailed.value ? 'unknown' : status]),
      reason,
      action: reason ? checkActions[reason] : '',
      lifecycle: checkFailed.value ? undefined : lifecycle,
      effectiveTime: lifecycle
        ? new Date(lifecycle.effective_at).toLocaleString('zh-CN')
        : '',
      time:
        !checking &&
        !checkFailed.value &&
        date &&
        Number.isFinite(date.getTime())
          ? date.toLocaleString('zh-CN')
          : '',
    };
  });
});

function resetDrafts() {
  for (const { field, key } of fields) {
    drafts[key] = emptyDraft();
    drafts[field] = '';
    clears[field] = false;
  }
}

async function run(
  next: Operation,
  work: () => Promise<void>,
  fallback: string,
) {
  if (busy.value || controller.signal.aborted) return;
  operation.value = next;
  failure.value = '';
  invalidFields.value = [];
  receipt.value = '';
  restore.value = undefined;
  try {
    await work();
  } catch (error) {
    if (controller.signal.aborted) return;
    if (
      next === 'load' ||
      (next === 'save' &&
        !(error instanceof RuntimeConnectionsApiError && error.status === 400))
    ) {
      checkFailed.value = true;
    }
    if (error instanceof RuntimeConnectionsApiError) {
      if ([401, 403].includes(error.status)) {
        connections.value = undefined;
        resetDrafts();
      }
      invalidFields.value = error.invalidFields;
      if (error.status === 400) {
        failure.value = '请检查连接配置并重新填写敏感项。';
        return;
      }
      if (error.code === 'runtime_connections_conflict') {
        failure.value =
          '连接设置版本冲突（runtime_connections_conflict），本次未写入。请刷新连接状态核对后重新填写。';
        return;
      }
      if (error.code === 'runtime_connections_storage_failed') {
        failure.value =
          (next === 'save' ? '无法确认保存结果，禁止重复提交。' : '') +
          '本机连接设置暂不可用（runtime_connections_storage_failed）。请由部署者核对文件格式和权限后刷新，保留原配置。';
        return;
      }
      if (error.code === 'runtime_connections_read_only') {
        failure.value =
          '运行环境优先，本次未写入（runtime_connections_read_only）。请刷新后联系部署者核对启动配置。';
        return;
      }
      if (
        error.status === 409 ||
        ([401, 403].includes(error.status) && next === 'save')
      ) {
        failure.value = '连接设置或会话状态已变化。请刷新页面后核对。';
        return;
      }
    }
    failure.value = fallback;
  } finally {
    if (!controller.signal.aborted) operation.value = undefined;
  }
}

async function readConnections() {
  const current = await getRuntimeConnections(controller.signal).catch(
    (error) => {
      if (
        !controller.signal.aborted &&
        error instanceof RuntimeConnectionsApiError &&
        error.code === 'runtime_connections_unavailable'
      ) {
        connections.value = undefined;
        loginSession.value = undefined;
        unavailable.value = true;
        resetDrafts();
        return;
      }
      throw error;
    },
  );
  if (!current || controller.signal.aborted) return;
  const previous = connections.value;
  if (previous?.revision && !current.revision)
    throw new Error('连接设置版本暂不可核对。');
  if (previous && previous.revision !== current.revision) {
    if (hasChanges.value)
      failure.value = '连接设置版本已变化，已清空过期草稿，请核对后重新输入。';
    resetDrafts();
  }
  connections.value = current;
  checkFailed.value = false;
  loginSession.value = undefined;
  for (const { field, key } of fields) {
    if (!current[key].configured) clears[field] = false;
    if (
      current.managed ||
      !current[key].editable ||
      Boolean(previous?.[key].options) !== Boolean(current[key].options)
    ) {
      drafts[key] = emptyDraft();
      drafts[field] = '';
      clears[field] = false;
    }
  }
}

function load() {
  return run(
    'load',
    async () => {
      unavailable.value = false;
      try {
        await readConnections();
      } catch (error) {
        if (
          controller.signal.aborted ||
          !(error instanceof RuntimeConnectionsApiError)
        )
          throw error;
        if (error.code === 'runtime_connections_forbidden') {
          connections.value = undefined;
          resetDrafts();
          const session = await getPrivateSupportSession(controller.signal);
          if (controller.signal.aborted) return;
          if (!session.authenticated) {
            loginSession.value = session;
            return;
          }
        }
        throw error;
      }
    },
    '无法加载连接设置，请重试。',
  );
}

function login() {
  const session = loginSession.value;
  const username = loginForm.username.trim();
  if (!session || !username || !loginForm.password) return;
  return run(
    'login',
    async () => {
      const credentials = { password: loginForm.password, username };
      loginForm.password = '';
      await loginPrivateSupport(
        credentials,
        session.csrf_token,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      loginSession.value = undefined;
      loginForm.username = '';
      try {
        await readConnections();
      } catch {
        if (!controller.signal.aborted) {
          failure.value = '已登录。无法加载连接设置，请重试。';
        }
      }
    },
    '登录失败，请检查 Django 管理员账号和密码。',
  );
}

function save() {
  if (!hasChanges.value || restore.value) return;
  const { updates, error } = pending.value;
  if (error) {
    failure.value = error;
    return;
  }
  return submit(updates);
}

function undo(key: ConnectionKey) {
  if (
    locked.value ||
    hasChanges.value ||
    !connections.value?.[key].lifecycle?.pending_restart
  )
    return;
  if (restore.value !== key) {
    restore.value = key;
    return;
  }
  return submit({ restore_startup: [key] });
}

function submit(updates: Parameters<typeof saveRuntimeConnections>[0]) {
  const current = connections.value;
  if (!current || locked.value || current.managed) return;
  return run(
    'save',
    async () => {
      resetDrafts();
      const updated = await saveRuntimeConnections(
        updates,
        current,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      connections.value = updated;
      checkFailed.value = false;
      if ('restore_startup' in updates) {
        receipt.value = '已撤销所选连接的待应用更改。';
      } else if (updated.save_result) {
        receipt.value =
          updated.save_result.state === 'unchanged'
            ? '连接配置未变化。'
            : '连接设置已保存并回读核对。';
      } else {
        receipt.value = '旧版服务已返回配置，未提供版本核对。';
      }
    },
    '无法确认保存结果，请刷新连接状态核对，确认前不要重复提交。',
  );
}

onMounted(load);
onBeforeUnmount(() => {
  controller.abort();
  resetDrafts();
  loginForm.password = '';
});
</script>

<template>
  <Card
    :loading="operation === 'load' && !connections && !loginSession"
    class="connection-settings"
    title="数据库与 Redis 连接"
  >
    <Alert
      v-if="unavailable || connections?.managed"
      class="mb-3"
      message="当前部署通过服务端配置数据库和 Redis 连接。"
      description="当前部署不允许本机写入。请联系部署者在托管配置中调整，并统一重启后核对状态。"
      show-icon
      type="info"
    />
    <Alert
      v-if="failure"
      :message="failure"
      class="mb-3"
      show-icon
      type="error"
    />

    <Form
      v-if="connections"
      :disabled="busy"
      :model="drafts"
      layout="vertical"
      @finish="save"
    >
      <div class="connection-summary">
        <strong>当前连接</strong>
        <Button
          :disabled="busy"
          :loading="operation === 'load'"
          html-type="button"
          size="small"
          @click="load"
        >
          刷新连接状态
        </Button>
      </div>
      <div class="connection-fields" aria-live="polite">
        <div
          v-for="check in checks"
          :key="check.title"
          class="connection-health"
        >
          <span>{{ check.title }}</span>
          <Tag :color="check.color">{{ check.text }}</Tag>
          <span v-if="check.time" class="connection-note">
            最近检查 {{ check.time }}
          </span>
          <div v-if="check.reason" class="connection-action">
            {{ check.action }}（{{ check.reason }}）
          </div>
          <div v-if="check.lifecycle" class="connection-versions">
            <span>当前版本 {{ check.lifecycle.effective_version }}</span>
            <span>本进程载入时间 {{ check.effectiveTime }}</span>
            <span>
              保存版本 {{ check.lifecycle.saved_version ?? '无本机覆盖' }}
            </span>
            <span>下次启动 {{ check.lifecycle.next_start_version }}</span>
            <strong v-if="check.lifecycle.pending_restart">
              待重启（pending_restart）
            </strong>
          </div>
        </div>
      </div>
      <p class="connection-note">
        仅检查当前 Web 进程的数据库与 Redis。新地址、数据迁移、TRON
        命名空间及后台任务需单独验证。
      </p>
      <p v-if="!connections.revision" class="connection-note">
        旧版服务未提供版本，不能检测并发更改。请避免同时编辑。
      </p>
      <template v-if="!connections.managed">
        <strong class="connection-heading">下次启动配置</strong>
        <p
          v-if="connections.database.options || connections.redis.options"
          class="connection-note"
        >
          只填写要修改的项目。密码留空保留原值。已有密码时，更换主机、端口、用户名或
          TLS 设置需重新输入密码。
        </p>
        <div class="connection-fields">
          <section v-for="entry in fields" :key="entry.field">
            <div class="connection-health">
              <strong>{{ entry.name }}</strong>
              <span class="connection-note">{{
                statusText(entry.key, entry.fallback)
              }}</span>
            </div>
            <div
              v-if="connections[entry.key].options"
              class="connection-inputs"
            >
              <span class="connection-credentials connection-note">
                用户名{{
                  connections[entry.key].options?.username_configured
                    ? '已设置'
                    : '未设置'
                }}，密码{{
                  connections[entry.key].options?.password_configured
                    ? '已设置'
                    : '未设置'
                }}
              </span>
              <FormItem
                v-for="item in inputs[entry.key]"
                :key="item.key"
                :label="item.label"
                :html-for="[fieldId, entry.key, item.key].join('-')"
              >
                <Input
                  :id="[fieldId, entry.key, item.key].join('-')"
                  v-model:value="drafts[entry.key][item.key]"
                  :aria-label="[entry.name, item.label].join(' ')"
                  :disabled="locked || clears[entry.field]"
                  :type="item.key === 'password' ? 'password' : 'text'"
                  :inputmode="
                    item.key === 'port' || item.key === 'db'
                      ? 'numeric'
                      : 'text'
                  "
                  :autocomplete="
                    item.key === 'password' ? 'new-password' : 'off'
                  "
                  :placeholder="placeholder(entry.key, item.key)"
                  spellcheck="false"
                />
              </FormItem>
              <Checkbox
                v-if="entry.key === 'redis'"
                :checked="drafts.redis.tls ?? connections.redis.options?.tls"
                :disabled="locked || clears[entry.field]"
                aria-label="TRON Redis TLS"
                @update:checked="drafts.redis.tls = $event"
              >
                使用 TLS
              </Checkbox>
            </div>
            <FormItem
              v-else
              :help="
                invalidFields.includes(entry.field)
                  ? `请输入有效的${entry.label}。`
                  : undefined
              "
              :html-for="`${fieldId}-${entry.field}`"
              :label="entry.label"
              :validate-status="
                invalidFields.includes(entry.field) ? 'error' : undefined
              "
            >
              <Input.Password
                :id="`${fieldId}-${entry.field}`"
                v-model:value="drafts[entry.field]"
                :aria-label="entry.label"
                :disabled="
                  locked ||
                  !connections[entry.key].editable ||
                  clears[entry.field]
                "
                :placeholder="
                  connections[entry.key].editable
                    ? entry.placeholder
                    : '由运行环境配置'
                "
                :visibility-toggle="false"
                autocomplete="new-password"
                spellcheck="false"
              />
            </FormItem>
            <div
              v-if="invalidFields.includes(entry.key)"
              role="alert"
              class="text-destructive"
            >
              请检查{{ entry.name }}配置，更换连接目标时需重新填写已有密码。
            </div>
            <div
              v-if="
                !checkFailed &&
                connections[entry.key].editable &&
                connections[entry.key].lifecycle?.pending_restart
              "
              class="connection-undo"
            >
              <template v-if="restore === entry.key">
                <p>
                  恢复本进程启动时的{{
                    entry.name
                  }}配置，保留另一项更改。请确认当前连接仍适用。
                </p>
                <Button
                  html-type="button"
                  :disabled="locked || hasChanges"
                  @click="undo(entry.key)"
                >
                  确认撤销{{ entry.name }}
                </Button>
                <Button html-type="button" @click="restore = undefined">
                  取消
                </Button>
              </template>
              <Button
                v-else
                html-type="button"
                :disabled="locked || hasChanges"
                @click="undo(entry.key)"
              >
                撤销{{ entry.name }}待重启更改
              </Button>
            </div>
            <div class="connection-note" v-if="clears[entry.field]">
              <template v-if="entry.key === 'redis'">
                清除后，如已配置 <code>REDIS_URL</code>，TRON 将使用该备用连接。
              </template>
              <template v-else>清除后使用默认 SQLite 数据库。</template>
            </div>
            <div
              class="connection-note"
              v-else-if="
                entry.key === 'database' &&
                connections.database.editable &&
                !connections.database.configured
              "
            >
              首次切换前请由部署者确认 MySQL
              驱动已安装，数据迁移及恢复备份已核对。
            </div>
            <Checkbox
              v-if="
                connections[entry.key].configured &&
                connections[entry.key].editable
              "
              v-model:checked="clears[entry.field]"
              :disabled="locked"
              class="connection-clear"
            >
              清除{{ entry.label }}
            </Checkbox>
          </section>
        </div>
        <Alert
          v-if="!checkFailed && connections.restart_required"
          class="mb-3"
          message="连接设置将在重启服务后生效。系统不会自动重启。"
          show-icon
          type="info"
        >
          <template #description>
            <span v-if="connections.revision">
              重启前可按项撤销至当前进程载入的版本。
            </span>
            待启地址尚未验证。请暂停新任务、核对在途结果，保留已验证的备份并核对迁移和
            TRON Redis 前缀。统一重启 Web
            与后台，再刷新核对版本和状态。重启后无法在此撤销，启动失败时请停服并由部署者恢复已验证备份。
          </template>
        </Alert>
        <div
          v-if="connections.database.editable || connections.redis.editable"
          class="connection-actions"
        >
          <p v-if="receipt && !hasChanges" role="status">{{ receipt }}</p>
          <p
            v-else-if="!checkFailed && !connections.restart_required"
            class="connection-note"
          >
            保存后需重启服务应用连接设置。
          </p>
          <Button
            class="ms-auto"
            :disabled="locked || !hasChanges || !!restore"
            :loading="operation === 'save'"
            html-type="submit"
            type="primary"
          >
            保存连接设置
          </Button>
        </div>
      </template>
    </Form>

    <Form
      v-else-if="loginSession"
      :disabled="busy"
      :model="loginForm"
      layout="vertical"
      @finish="login"
    >
      <p class="connection-note">
        使用 Django 超级管理员账号登录后可查看连接状态和可用配置。
      </p>
      <div class="connection-fields">
        <FormItem label="管理员账号">
          <Input
            v-model:value="loginForm.username"
            aria-label="管理员账号"
            autocomplete="username"
          />
        </FormItem>
        <FormItem label="管理员密码">
          <Input.Password
            v-model:value="loginForm.password"
            aria-label="管理员密码"
            autocomplete="current-password"
          />
        </FormItem>
      </div>
      <Button
        :disabled="busy || !loginForm.username.trim() || !loginForm.password"
        :loading="operation === 'login'"
        html-type="submit"
        type="primary"
      >
        管理员登录
      </Button>
    </Form>

    <Button v-else-if="failure && !unavailable" :disabled="busy" @click="load">
      重试
    </Button>
  </Card>
</template>

<style scoped>
.connection-settings {
  margin-block-start: 1.25rem;
}

.connection-fields,
.connection-inputs {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  column-gap: 1rem;
}

.connection-inputs {
  align-items: center;
}

.connection-credentials {
  grid-column: 1 / -1;
}

.connection-inputs :deep(.ant-form-item) {
  margin-block-end: 0.75rem;
}

.connection-fields section {
  padding-block-end: 1rem;
}

.connection-summary,
.connection-health {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
}

.connection-summary {
  justify-content: space-between;
  margin-block-end: 1rem;
}

.connection-action,
.connection-versions {
  flex-basis: 100%;
  overflow-wrap: anywhere;
}

.connection-versions {
  display: grid;
  gap: 0.25rem;
  font-size: 0.85rem;
}

.connection-undo {
  margin-block: 0.75rem;
}

.connection-heading {
  display: block;
  margin-block: 1rem 0.75rem;
}

.connection-health {
  margin-block: 0.375rem;
}

.connection-clear {
  margin-block-start: 0.5rem;
}

.connection-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: center;
  justify-content: space-between;
}

.connection-actions p {
  margin: 0;
}

.connection-note {
  color: var(--bot-muted, var(--management-secondary));
}

@container (max-width: 38rem) {
  .connection-fields {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
