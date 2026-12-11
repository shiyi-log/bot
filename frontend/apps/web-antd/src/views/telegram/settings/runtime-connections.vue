<script setup lang="ts">
import type { PrivateSupportSession } from '#/api/private-support';
import type {
  RuntimeConnectionField,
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
  Space,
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
    fallback: '使用默认 SQLite 数据库',
    field: 'database_url',
    key: 'database',
    label: 'MySQL 连接地址',
    placeholder: 'mysql://用户:密码@主机:3306/数据库',
  },
  {
    fallback: '未配置 TRON Redis',
    field: 'tron_redis_url',
    key: 'redis',
    label: 'TRON Redis 连接地址',
    placeholder: 'redis://主机:6379/库号',
  },
] as const;

type Operation = 'load' | 'login' | 'save';

const controller = new AbortController();
const fieldId = useId();
const connections = shallowRef<RuntimeConnections>();
const loginSession = shallowRef<PrivateSupportSession>();
const operation = shallowRef<Operation>();
const unavailable = shallowRef(false);
const failure = shallowRef('');
const saved = shallowRef(false);
const invalidFields = shallowRef<RuntimeConnectionField[]>([]);

const drafts = reactive({ database_url: '', tron_redis_url: '' });
const clears = reactive({ database_url: false, tron_redis_url: false });
const loginForm = reactive({ password: '', username: '' });

const busy = computed(() => operation.value !== undefined);
const payload = computed<RuntimeConnectionsUpdate>(() => {
  const updates: RuntimeConnectionsUpdate = {};
  for (const { field, key } of fields) {
    if (!connections.value?.[key].editable) continue;
    const value = drafts[field].trim();
    if (clears[field] || value) updates[field] = clears[field] ? '' : value;
  }
  return updates;
});
const hasChanges = computed(() => Object.keys(payload.value).length > 0);

function statusText(key: 'database' | 'redis', fallback: string) {
  const status = connections.value?.[key];
  if (status?.source === 'environment') return '由运行环境配置';
  return status?.configured ? '连接地址已保存' : fallback;
}

function resetDrafts() {
  for (const { field } of fields) {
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
  saved.value = false;
  try {
    await work();
  } catch (error) {
    if (controller.signal.aborted) return;
    if (error instanceof RuntimeConnectionsApiError) {
      invalidFields.value = error.invalidFields;
      if (error.status === 400) {
        failure.value = '连接地址格式有误，请检查后保存。';
        return;
      }
      if (
        error.status === 409 ||
        ([401, 403].includes(error.status) && next === 'save')
      ) {
        failure.value = '连接设置或会话状态已变化。请重新加载后保存。';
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
  connections.value = current;
  loginSession.value = undefined;
  for (const { field, key } of fields) {
    if (!current[key].editable || !current[key].configured)
      clears[field] = false;
    if (!current[key].editable) drafts[field] = '';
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
    '无法加载连接设置，请重新加载。',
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
          failure.value = '已登录。无法加载连接设置，请重新加载。';
        }
      }
    },
    '登录失败，请检查 Django 管理员账号和密码。',
  );
}

function save() {
  const current = connections.value;
  if (!current || !hasChanges.value) return;
  return run(
    'save',
    async () => {
      const updated = await saveRuntimeConnections(
        payload.value,
        current.csrf_token,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      connections.value = updated;
      resetDrafts();
      saved.value = true;
    },
    '保存连接设置失败，请重试。',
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
      v-if="unavailable"
      message="当前部署通过服务端配置数据库和 Redis 连接。"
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
      <div class="connection-fields">
        <FormItem
          v-for="entry in fields"
          :key="entry.field"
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
          <template #extra>
            <div>{{ statusText(entry.key, entry.fallback) }}</div>
            <div v-if="clears[entry.field]">
              <template v-if="entry.key === 'redis'">
                清除后，如已配置 <code>REDIS_URL</code>，TRON 将使用该备用连接。
              </template>
              <template v-else>清除后使用默认 SQLite 数据库。</template>
            </div>
            <div
              v-else-if="
                entry.key === 'database' &&
                connections.database.editable &&
                !connections.database.configured
              "
            >
              首次使用前运行
              <code>uv sync --locked --extra mysql</code> 安装驱动。
            </div>
          </template>
          <Input.Password
            :id="`${fieldId}-${entry.field}`"
            v-model:value="drafts[entry.field]"
            :aria-label="entry.label"
            :disabled="!connections[entry.key].editable || clears[entry.field]"
            :placeholder="
              connections[entry.key].editable
                ? entry.placeholder
                : '由运行环境配置'
            "
            :visibility-toggle="false"
            autocomplete="new-password"
            spellcheck="false"
          />
          <Checkbox
            v-if="
              connections[entry.key].configured &&
              connections[entry.key].editable
            "
            v-model:checked="clears[entry.field]"
            class="connection-clear"
          >
            清除{{ entry.label }}
          </Checkbox>
        </FormItem>
      </div>
      <Alert
        v-if="connections.restart_required"
        class="mb-3"
        message="连接设置已保存，重启服务后生效。"
        show-icon
        type="info"
      />
      <div class="connection-actions">
        <p
          v-if="saved && !connections.restart_required && !hasChanges"
          role="status"
        >
          连接设置已保存
        </p>
        <p v-else-if="!connections.restart_required" class="connection-note">
          保存后需重启服务应用连接设置。
        </p>
        <Space wrap>
          <Button :disabled="busy" @click="load">重新加载连接</Button>
          <Button
            :disabled="busy || !hasChanges"
            :loading="operation === 'save'"
            html-type="submit"
            type="primary"
          >
            保存连接设置
          </Button>
        </Space>
      </div>
    </Form>

    <Form
      v-else-if="loginSession"
      :disabled="busy"
      :model="loginForm"
      layout="vertical"
      @finish="login"
    >
      <p class="connection-note">
        使用 Django 超级管理员账号登录后可修改连接设置。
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
      重新加载连接
    </Button>
  </Card>
</template>

<style scoped>
.connection-settings {
  margin-block-start: 1.25rem;
}

.connection-fields {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  column-gap: 1rem;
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
