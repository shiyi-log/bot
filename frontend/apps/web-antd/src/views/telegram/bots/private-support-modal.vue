<script setup lang="ts">
import type {
  PrivateSupportSession,
  PrivateSupportSettings,
} from '#/api/private-support';
import type { TelegramBot } from '#/api/telegram-bots';

import { computed, onBeforeUnmount, reactive, shallowRef, useId } from 'vue';

import {
  Alert,
  Button,
  Form,
  FormItem,
  Input,
  message,
  Modal,
  Space,
  Spin,
} from 'ant-design-vue';

import {
  getPrivateSupportSession,
  getPrivateSupportSettings,
  loginPrivateSupport,
  logoutPrivateSupport,
  parseSupportAdminChatIds,
  PrivateSupportApiError,
  savePrivateSupportSettings,
} from '#/api/private-support';

type SelectedBot = Pick<TelegramBot, 'id' | 'name'>;
type Operation = 'load' | 'login' | 'logout' | 'save';

const target = shallowRef<SelectedBot>();
const session = shallowRef<PrivateSupportSession>();
const operation = shallowRef<Operation>();
const failure = shallowRef('');
const telegramBotId = shallowRef<null | string>();
const loginForm = reactive({ password: '', username: '' });
const settingsForm = reactive({ adminChatIds: '' });
const fieldId = useId();
let dialogController: AbortController | undefined;

const busy = computed(() => operation.value !== undefined);
const canAccessSettings = computed(() =>
  Boolean(session.value?.authenticated || session.value?.local_access),
);
const settingsLoaded = computed(() => telegramBotId.value !== undefined);
const writing = computed(() => busy.value && operation.value !== 'load');

async function run(
  next: Operation,
  action: (bot: SelectedBot, signal: AbortSignal) => Promise<void>,
  fallback: string,
) {
  const bot = target.value;
  const signal = dialogController?.signal;
  if (!bot || !signal || busy.value) return;

  operation.value = next;
  failure.value = '';
  try {
    await action(bot, signal);
  } catch (error) {
    if (!signal.aborted) {
      failure.value =
        error instanceof PrivateSupportApiError && error.message
          ? error.message
          : fallback;
    }
  } finally {
    if (!signal.aborted) operation.value = undefined;
  }
}

async function loadSettings(bot: SelectedBot, signal: AbortSignal) {
  const settings = await getPrivateSupportSettings(bot.id, signal);
  if (signal.aborted) return;
  applySettings(settings);
}

function applySettings(settings: PrivateSupportSettings) {
  settingsForm.adminChatIds = settings.admin_chat_ids.join('\n');
  telegramBotId.value = settings.telegram_bot_id;
}

function clearSettings() {
  settingsForm.adminChatIds = '';
  telegramBotId.value = undefined;
}

function load() {
  return run(
    'load',
    async (bot, signal) => {
      const current = await getPrivateSupportSession(signal);
      if (signal.aborted) return;
      session.value = current;
      if (canAccessSettings.value) await loadSettings(bot, signal);
    },
    '加载客服设置失败，请重试。',
  );
}

function clearDialog() {
  dialogController?.abort();
  dialogController = undefined;
  target.value = undefined;
  session.value = undefined;
  operation.value = undefined;
  failure.value = '';
  clearSettings();
  loginForm.username = '';
  loginForm.password = '';
}

function open(bot: SelectedBot) {
  if (writing.value) return;
  clearDialog();
  target.value = bot;
  dialogController = new AbortController();
  void load();
}

function close() {
  if (!writing.value) clearDialog();
}

function login() {
  const csrfToken = session.value?.csrf_token;
  const user = loginForm.username.trim();
  if (
    canAccessSettings.value ||
    !csrfToken ||
    !user ||
    !loginForm.password ||
    busy.value
  ) {
    return;
  }
  const credentials = { username: user, password: loginForm.password };
  loginForm.password = '';

  return run(
    'login',
    async (bot, signal) => {
      const current = await loginPrivateSupport(credentials, csrfToken, signal);
      if (signal.aborted) return;
      session.value = current;
      loginForm.username = '';
      if (canAccessSettings.value) await loadSettings(bot, signal);
    },
    '登录或加载客服设置失败，请重试。',
  );
}

function logout() {
  const csrfToken = session.value?.csrf_token;
  if (!csrfToken || session.value?.local_access) return;

  return run(
    'logout',
    async (_, signal) => {
      const current = await logoutPrivateSupport(csrfToken, signal);
      if (signal.aborted) return;
      session.value = current;
      clearSettings();
    },
    '退出失败，请重新打开客服设置重试。',
  );
}

function save() {
  const csrfToken = session.value?.csrf_token;
  const expectedBotId = telegramBotId.value;
  if (
    !canAccessSettings.value ||
    !csrfToken ||
    expectedBotId === undefined ||
    busy.value
  ) {
    return;
  }
  let ids: string[];
  try {
    ids = parseSupportAdminChatIds(settingsForm.adminChatIds);
  } catch (error) {
    failure.value =
      error instanceof Error
        ? error.message
        : '请输入有效的 Telegram 用户 ID。';
    return;
  }

  return run(
    'save',
    async (bot, signal) => {
      try {
        const settings = await savePrivateSupportSettings(
          bot.id,
          { admin_chat_ids: ids, telegram_bot_id: expectedBotId },
          csrfToken,
          signal,
        );
        if (signal.aborted) return;
        applySettings(settings);
        message.success('客服设置已保存');
      } catch (error) {
        if (signal.aborted) return;
        if (!(error instanceof PrivateSupportApiError)) throw error;
        if (error.status === 409) {
          clearSettings();
          failure.value =
            '机器人 Telegram 身份已变更，已清除原输入。请确认当前名单后重新保存。';
          try {
            await loadSettings(bot, signal);
          } catch {
            if (!signal.aborted) {
              failure.value =
                '机器人 Telegram 身份已变更，已清除原输入。请重新加载当前名单。';
            }
          }
          return;
        }
        if ([401, 403].includes(error.status)) {
          const current = await getPrivateSupportSession(signal);
          if (signal.aborted) return;
          session.value = current;
          if (!canAccessSettings.value) {
            clearSettings();
            throw new PrivateSupportApiError(
              401,
              '客服设置会话已结束，请重新登录。',
            );
          }
        }
        throw error;
      }
    },
    '保存客服设置失败，请重试。',
  );
}

onBeforeUnmount(clearDialog);
defineExpose({ open });
</script>

<template>
  <Modal
    :open="Boolean(target)"
    :closable="!writing"
    :footer="null"
    :keyboard="!writing"
    :mask-closable="!writing"
    :title="`客服设置 · ${target?.name ?? ''}`"
    @cancel="close"
  >
    <Alert
      v-if="failure"
      :message="failure"
      class="mb-4"
      show-icon
      type="error"
    />
    <div
      v-if="operation === 'load'"
      aria-live="polite"
      class="my-6 flex items-center gap-2"
      role="status"
    >
      <Spin size="small" />
      正在加载客服设置…
    </div>
    <Button v-else-if="!session" @click="load">重新加载</Button>
    <Form
      v-else-if="!canAccessSettings"
      :disabled="busy"
      :model="loginForm"
      layout="vertical"
      @finish="login"
    >
      <p class="mb-4">请使用 Django 超级管理员账号登录。</p>
      <FormItem
        :html-for="`${fieldId}-username`"
        label="用户名"
        name="username"
      >
        <Input
          :id="`${fieldId}-username`"
          v-model:value="loginForm.username"
          autocomplete="username"
        />
      </FormItem>
      <FormItem :html-for="`${fieldId}-password`" label="密码" name="password">
        <Input.Password
          :id="`${fieldId}-password`"
          v-model:value="loginForm.password"
          autocomplete="current-password"
        />
      </FormItem>
      <Button
        :disabled="!loginForm.username.trim() || !loginForm.password"
        :loading="operation === 'login'"
        html-type="submit"
        type="primary"
      >
        登录
      </Button>
    </Form>
    <Form
      v-else
      :disabled="busy"
      :model="settingsForm"
      layout="vertical"
      @finish="save"
    >
      <p v-if="telegramBotId" class="mb-3 text-sm text-muted-foreground">
        当前机器人 Telegram ID <code>{{ telegramBotId }}</code>
      </p>
      <FormItem
        v-if="settingsLoaded"
        :html-for="`${fieldId}-admins`"
        label="客服管理员 Telegram 用户 ID"
        name="adminChatIds"
      >
        <Input.TextArea
          :id="`${fieldId}-admins`"
          v-model:value="settingsForm.adminChatIds"
          :aria-describedby="`${fieldId}-admins-help`"
          :auto-size="{ minRows: 4, maxRows: 8 }"
          spellcheck="false"
        />
        <p
          :id="`${fieldId}-admins-help`"
          class="mt-2 text-sm text-muted-foreground"
        >
          管理员可在该机器人私聊发送 <code>/id</code> 查看用户
          ID。每行一个，留空保存会清空名单。
        </p>
      </FormItem>
      <Space>
        <Button
          v-if="settingsLoaded"
          :loading="operation === 'save'"
          html-type="submit"
          type="primary"
        >
          保存客服设置
        </Button>
        <Button v-else type="primary" @click="load">重新加载</Button>
        <Button
          v-if="!session.local_access"
          :loading="operation === 'logout'"
          @click="logout"
        >
          退出登录
        </Button>
      </Space>
    </Form>
  </Modal>
</template>
