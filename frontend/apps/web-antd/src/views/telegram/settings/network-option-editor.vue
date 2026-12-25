<script setup lang="ts">
import type {
  NetworkOption,
  NetworkOptionChanges,
  PendingOption,
  SmtpOption,
} from '#/api/network-options';

import { onBeforeUnmount, reactive, shallowRef } from 'vue';

import { Alert, Button, Checkbox, Input, Modal } from 'ant-design-vue';

import { BotApiError } from '#/api/bot-api-error';
import { updateNetworkOptionApi } from '#/api/network-options';

const props = defineProps<{ option: NetworkOption; title: string }>();
const emit = defineEmits<{
  close: [];
  reload: [];
  saved: [updated: NetworkOption];
}>();

const original = props.option;
const pending = reactive({
  url: '',
  hosts: original.key === 'pending' ? original.allowed_hosts : '',
  apiKey: '',
  clearKey: false,
});
const smtp = reactive({
  host: original.key === 'smtp' ? original.host : '',
  port: String(original.key === 'smtp' ? original.port : 465),
  user: '',
  password: '',
  sender: '',
});
const smtpFields = [
  { field: 'user', label: 'SMTP 用户名', configured: 'user_configured' },
  { field: 'password', label: 'SMTP 密码', configured: 'password_configured' },
  { field: 'sender', label: '发件邮箱', configured: 'sender_configured' },
] as const;

let rowId = 0;
function blankTarget() {
  return { id: ++rowId, code: '', destination: '' };
}
const rows = reactive([blankTarget()]);
const replacing = shallowRef(false);
const clearing = shallowRef(false);
const saving = shallowRef(false);
const stale = shallowRef(false);
const error = shallowRef('');
let active = true;

function forgetSecrets() {
  pending.url = '';
  pending.apiKey = '';
  pending.clearKey = false;
  smtp.password = '';
  smtp.sender = '';
  smtp.user = '';
  rows.splice(0, rows.length, blankTarget());
  replacing.value = false;
}

onBeforeUnmount(() => {
  active = false;
  forgetSecrets();
});

function localIPv4(first: number, second: number) {
  return (
    first === 10 ||
    first === 127 ||
    (first === 169 && second === 254) ||
    (first === 172 && second >= 16 && second <= 31) ||
    (first === 192 && second === 168)
  );
}

function localHttpHost(host: string) {
  if (host === 'localhost' || host === '[::1]') return true;
  // URL.hostname 已校验并规范化地址，映射的 IPv4 会显示为两个十六进制段。
  const mapped = /^\[::ffff:([\da-f]{1,4}):[\da-f]{1,4}\]$/u.exec(host);
  if (mapped) {
    const high = Number.parseInt(mapped[1]!, 16);
    return localIPv4(high >> 8, high & 255);
  }
  if (host.startsWith('[')) {
    return /^\[(?:f[cd][\da-f]{2}|fe[89ab][\da-f]):/u.test(host);
  }
  if (!/^\d+\.\d+\.\d+\.\d+$/u.test(host)) return false;
  const [first, second] = host.split('.');
  return localIPv4(Number(first), Number(second));
}

function pendingUpdate(current: PendingOption) {
  const url = pending.url.trim();
  const hosts = pending.hosts.trim();
  const data: { allowed_hosts?: string; api_key?: string; url?: string } = {};
  // 不能让输入框截短粘贴的地址、凭据或绑定码后再保存。
  if (url.length > 2048 || hosts.length > 2048) {
    return '节点地址和主机名单分别最多 2048 个字符。';
  }
  if (
    pending.apiKey &&
    (!pending.apiKey.trim() || pending.apiKey.length > 1024)
  ) {
    return '专用密钥不能只包含空白字符，最多 1024 个字符。';
  }
  if (url) {
    let endpoint: URL;
    try {
      endpoint = new URL(url);
    } catch {
      return '请填写完整的节点地址。';
    }
    if (
      !/^https?:\/\//iu.test(url) ||
      /[?#\s]/u.test(url) ||
      endpoint.username ||
      endpoint.password
    ) {
      return '节点地址不能包含账号、密码、查询参数或片段。';
    }
    if (endpoint.protocol === 'http:' && !localHttpHost(endpoint.hostname)) {
      return 'HTTP 节点仅允许 localhost 或私有 IP。公网节点请使用 HTTPS。';
    }
    if (
      endpoint.protocol === 'https:' &&
      !hosts
        .split(',')
        .some(
          (host) =>
            host.trim().toLowerCase() ===
            endpoint.hostname.replace(/^\[|\]$/gu, ''),
        )
    ) {
      return '请在 HTTPS 允许名单中加入当前节点的主机名。';
    }
    if (current.api_key_configured && !pending.clearKey && !pending.apiKey) {
      return '更换节点时请重新填写专用密钥，或明确选择清除密钥。';
    }
    data.url = url;
  } else if (!current.url_configured) {
    return '请填写交易池节点地址。';
  }
  if (current.invalid || hosts !== current.allowed_hosts)
    data.allowed_hosts = hosts;
  if (pending.apiKey || pending.clearKey || url) {
    data.api_key = pending.clearKey ? '' : pending.apiKey;
  }
  return data;
}

function smtpUpdate(current: SmtpOption) {
  const host = smtp.host.trim();
  const port = Number(smtp.port);
  if (
    !host ||
    host.length > 253 ||
    !/^\d{1,5}$/u.test(smtp.port) ||
    port < 1 ||
    port > 65_535
  ) {
    return '请填写邮件服务器主机和 1 至 65535 的端口。';
  }
  const changed = current.host !== host || current.port !== port;
  if (changed && (!smtp.user || !smtp.password || !smtp.sender)) {
    return '新增或更换邮件服务器时，请填写用户名、密码和发件邮箱。';
  }
  if (smtp.user && !smtp.password) return '更换用户名时请同时填写密码。';
  if (
    smtp.user.length > 320 ||
    smtp.sender.length > 320 ||
    smtp.password.length > 1024
  ) {
    return '用户名和发件邮箱各最多 320 个字符，密码最多 1024 个字符。';
  }
  return {
    ...(changed ? { host, port } : {}),
    ...(smtp.user ? { user: smtp.user } : {}),
    ...(smtp.password ? { password: smtp.password } : {}),
    ...(smtp.sender ? { sender: smtp.sender } : {}),
  };
}

function targetsUpdate() {
  const targets: Record<string, string> = {};
  for (const [index, row] of rows.entries()) {
    const code = row.code.trim();
    const to = row.destination.trim();
    const prefix = `第 ${index + 1} 行`;
    if (!/^[\w-]{16,64}$/u.test(code)) return `${prefix}的绑定码格式有误。`;
    if (Object.hasOwn(targets, code)) return `${prefix}的绑定码重复。`;
    if (
      original.key === 'email'
        ? to.length > 320 || !/^[^@\s]+@[^@\s]+$/u.test(to)
        : to.length > 2048 || !/^https:\/\/[^\s#]+$/iu.test(to)
    ) {
      return `${prefix}的接收地址格式有误。`;
    }
    targets[code] = to;
  }
  if (original.configured && !replacing.value)
    return '请确认替换现有的全部接收目标。';
  return { targets };
}

function changes(): NetworkOptionChanges | string {
  if (clearing.value) return { clear: true };
  if (original.key === 'pending') return pendingUpdate(original);
  if (original.key === 'smtp') return smtpUpdate(original);
  return targetsUpdate();
}

async function save() {
  if (!active || saving.value || stale.value) return;
  const update = changes();
  if (typeof update === 'string') {
    error.value = update;
    return;
  }
  if (Object.keys(update).length === 0) {
    error.value = '请先填写要更新的参数。';
    return;
  }
  error.value = '';
  saving.value = true;
  try {
    const next = await updateNetworkOptionApi(original, update);
    if (active) emit('saved', next);
  } catch (cause) {
    if (!active) return;
    const status = cause instanceof BotApiError ? cause.status : undefined;
    if (status === 400) {
      error.value = '参数校验未通过，请检查格式并重新填写敏感项。';
      return;
    }
    // 超时和版本冲突都不能凭旧版本继续修改，须先读取最新状态。
    stale.value = true;
    if (status === 409) {
      error.value = '参数已被其他管理员修改，请刷新核对。';
    } else if (status === 401 || status === 403) {
      error.value = '登录状态或权限已变化，请刷新核对。';
    } else {
      error.value = '无法确认保存结果，请先刷新核对，避免重复提交。';
    }
  } finally {
    forgetSecrets();
    saving.value = false;
  }
}

function cancel() {
  if (saving.value) return;
  if (stale.value) emit('reload');
  else if (clearing.value) {
    clearing.value = false;
    error.value = '';
  } else emit('close');
}
</script>

<template>
  <Modal
    open
    :title="title"
    :width="620"
    :closable="!saving"
    :keyboard="!saving"
    :mask-closable="false"
    @cancel="cancel"
  >
    <div class="grid gap-4 py-3">
      <Alert v-if="error" type="error" show-icon :message="error" />
      <template v-if="!stale">
        <Alert
          v-if="clearing"
          type="warning"
          show-icon
          :message="`确认清除“${title}”的全部配置？`"
          description="清除后不会恢复原部署的参数。依赖这组配置的后续请求将暂停，直到重新配置。"
        />
        <template v-else-if="original.key === 'pending'">
          <label class="grid gap-1">
            交易池节点地址
            <Input
              v-model:value="pending.url"
              type="password"
              autocomplete="new-password"
              aria-label="交易池节点地址"
              :disabled="saving"
              :placeholder="
                original.url_configured
                  ? '留空保留原地址'
                  : '请填写可信 TRON 主网 FullNode 地址'
              "
            />
          </label>
          <label class="grid gap-1">
            HTTPS 允许名单
            <Input
              v-model:value="pending.hosts"
              aria-label="HTTPS 允许名单"
              :disabled="saving"
              autocomplete="off"
              placeholder="node.example.org"
            />
          </label>
          <p class="hint">
            多个主机名用英文逗号分隔，不含协议和端口。只有 localhost 或私有 IP
            可使用 HTTP。
          </p>
          <label class="grid gap-1">
            交易池专用密钥
            <Input
              v-model:value="pending.apiKey"
              type="password"
              autocomplete="new-password"
              aria-label="交易池专用密钥"
              :disabled="saving || pending.clearKey"
              :placeholder="
                original.api_key_configured
                  ? '节点不变时留空保留原密钥'
                  : '可选，不会使用普通扫块密钥'
              "
            />
          </label>
          <Checkbox
            v-if="original.api_key_configured"
            v-model:checked="pending.clearKey"
            :disabled="saving"
            @change="pending.apiKey = ''"
            >清除原节点密钥</Checkbox
          >
        </template>
        <template v-else-if="original.key === 'smtp'">
          <div class="grid grid-cols-[minmax(0,1fr)_7rem] gap-3">
            <label class="grid gap-1"
              >SMTP 主机
              <Input
                v-model:value="smtp.host"
                :disabled="saving"
                aria-label="SMTP 主机"
                autocomplete="off"
                placeholder="smtp.example.org"
              />
            </label>
            <label class="grid gap-1"
              >TLS 端口
              <Input
                v-model:value="smtp.port"
                :disabled="saving"
                aria-label="TLS 端口"
                autocomplete="off"
                inputmode="numeric"
              />
            </label>
          </div>
          <label
            v-for="item in smtpFields"
            :key="item.field"
            class="grid gap-1"
          >
            {{ item.label }}
            <Input
              v-model:value="smtp[item.field]"
              type="password"
              autocomplete="new-password"
              :disabled="saving"
              :aria-label="item.label"
              :placeholder="
                original[item.configured]
                  ? '留空保留原值'
                  : '请填写' + item.label
              "
            />
          </label>
          <p class="hint">
            更换主机或端口时须重填全部登录信息和发件邮箱。只更换用户名时也须重填密码。
          </p>
        </template>
        <template v-else>
          <p class="hint">
            请填写全部接收目标。绑定码需使用 16 至 64
            位随机英文字母、数字、下划线或短横线，并单独交给接收人。更改接收地址后，用户需重新绑定并授权。
          </p>
          <div v-for="(row, i) in rows" :key="row.id" class="target-row">
            <label class="grid gap-1"
              >绑定码 {{ i + 1 }}
              <Input
                v-model:value="row.code"
                :disabled="saving"
                :aria-label="`绑定码 ${i + 1}`"
                type="password"
                autocomplete="new-password"
              />
            </label>
            <label class="grid gap-1"
              >{{ original.key === 'email' ? '接收邮箱' : 'HTTPS 地址' }}
              {{ i + 1 }}
              <Input
                v-model:value="row.destination"
                type="password"
                autocomplete="new-password"
                :disabled="saving"
                :aria-label="`接收目标 ${i + 1}`"
              />
            </label>
            <Button
              danger
              :disabled="saving || rows.length === 1"
              :aria-label="`移除目标 ${i + 1}`"
              @click="rows.splice(i, 1)"
              >移除</Button
            >
          </div>
          <Button
            :disabled="saving || rows.length >= 500"
            @click="rows.push(blankTarget())"
            >添加接收目标</Button
          >
          <Checkbox
            v-if="original.configured"
            v-model:checked="replacing"
            :disabled="saving"
          >
            确认替换现有 {{ original.count }} 个接收目标，未列出的绑定将失效
          </Checkbox>
        </template>
      </template>
    </div>
    <template #footer>
      <div class="flex flex-wrap items-center justify-end gap-2">
        <Button
          v-if="
            !stale && !clearing && (original.configured || original.invalid)
          "
          type="text"
          danger
          class="mr-auto"
          :disabled="saving"
          @click="
            clearing = true;
            error = '';
            forgetSecrets();
          "
          >清除本组</Button
        >
        <Button v-if="!stale" :disabled="saving" @click="cancel">{{
          clearing ? '返回' : '取消'
        }}</Button>
        <Button v-if="stale" type="primary" @click="emit('reload')"
          >刷新核对</Button
        >
        <Button
          v-else
          type="primary"
          :danger="clearing"
          :loading="saving"
          @click="save"
        >
          {{ clearing ? '确认清除' : '保存参数' }}
        </Button>
      </div>
    </template>
  </Modal>
</template>

<style scoped>
.hint {
  color: var(--bot-muted, var(--management-secondary));
  line-height: 1.65;
  margin: 0;
}

.target-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto;
  gap: 0.6rem;
  align-items: end;
}

@media (max-width: 520px) {
  .target-row {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
