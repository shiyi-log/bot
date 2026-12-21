<script lang="ts" setup>
import type { BarkDevice } from '#/api/bark-device';
import type { TelegramUser } from '#/api/telegram-directory';

import { computed, onBeforeUnmount, onMounted, shallowRef } from 'vue';

import { Alert, Button, Input, message, Spin, Tag } from 'ant-design-vue';

import { getBarkDeviceApi, updateBarkDeviceApi } from '#/api/bark-device';
import { BotApiError } from '#/api/bot-api-error';
import { useAuthStore } from '#/store';

import NotificationSettings from './notification-settings.vue';

const props = defineProps<{ user: TelegramUser }>();
const auth = useAuthStore();
const lifetime = new AbortController();
const device = shallowRef<BarkDevice>();
const error = shallowRef('');
const editing = shallowRef(false);
const keyDraft = shallowRef('');
const loading = shallowRef(false);
const saving = shallowRef(false);
const showSettings = shallowRef(false);
const canEdit = computed(
  () =>
    device.value?.can_edit &&
    auth.session?.authenticated &&
    auth.session.user?.id &&
    auth.can('settings.manage') &&
    auth.can('directory.read') &&
    auth.moduleEnabled('directory') &&
    auth.moduleEnabled('bark'),
);

function cancelEdit() {
  editing.value = false;
  keyDraft.value = '';
}

function errorMessage(reason: unknown, writing: boolean) {
  const status = reason instanceof BotApiError ? reason.status : undefined;
  switch (status) {
    case 400: {
      return '请输入有效的设备密钥或官方 Bark 链接。';
    }
    case 401:
    case 403: {
      return '当前会话或权限已变化，请重新登录或检查模块开关。';
    }
    case 404: {
      return '该用户暂不能设置设备。请确认用户有效，并请本人先与当前机器人私聊。';
    }
    case 409: {
      return writing
        ? '设备或机器人身份已变化。请重新加载，核对后再修改。'
        : '请确认机器人已启用并完成身份同步。';
    }
    case 503: {
      return 'Bark 服务不可用，请确认服务端已开启 Bark 推送。';
    }
    default: {
      return writing
        ? '未能确认保存结果，请重新加载核对。'
        : '设备状态加载失败，请重试。';
    }
  }
}

async function load() {
  if (loading.value || saving.value) return;
  cancelEdit();
  device.value = undefined;
  loading.value = true;
  error.value = '';
  try {
    const state = await getBarkDeviceApi(
      props.user.id,
      props.user.bot,
      lifetime.signal,
    );
    if (!lifetime.signal.aborted) device.value = state;
  } catch (error_) {
    if (!lifetime.signal.aborted) error.value = errorMessage(error_, false);
  } finally {
    loading.value = false;
  }
}

async function save() {
  const saved = device.value;
  const key = keyDraft.value.trim();
  if (!saved || !key || !editing.value || !canEdit.value || saving.value) {
    return;
  }
  saving.value = true;
  keyDraft.value = '';
  error.value = '';
  try {
    const result = await updateBarkDeviceApi(saved.user, saved.bot, {
      device_key: key,
      revision: saved.revision,
    });
    if (lifetime.signal.aborted) return;
    device.value = result;
    message.success(
      result.revision === saved.revision
        ? '设备密钥未变化'
        : '密钥已保存，请本人在 /bark 核对并恢复推送。',
    );
  } catch (error_) {
    if (lifetime.signal.aborted) return;
    // 写入超时或版本冲突后，由管理员先回读状态，不能按旧版本重放。
    device.value = undefined;
    error.value = errorMessage(error_, true);
  } finally {
    cancelEdit();
    saving.value = false;
  }
}

function openSettings() {
  if (saving.value) return;
  cancelEdit();
  showSettings.value = true;
}

function closeSettings() {
  showSettings.value = false;
  // 推送内容由单独的通知参数接口更新，可能同时改变设备版本。
  load();
}

onMounted(load);
onBeforeUnmount(() => {
  lifetime.abort();
  cancelEdit();
});
</script>

<template>
  <section class="mt-5 grid gap-4 border-t pt-4" aria-label="当前用户设置">
    <div class="management-toolbar">
      <div class="min-w-0 break-words">
        <h3 class="font-semibold">
          {{ user.bot_name }} · {{ user.telegram_id }}
        </h3>
        <p class="mt-1 text-sm text-muted-foreground">
          在通知参数中设置通知类别和地址监听。<template
            v-if="auth.moduleEnabled('accounts')"
            >已启用的设备还可设置私聊推送内容。</template
          >
        </p>
      </div>
      <Button type="primary" :disabled="saving" @click="openSettings">
        通知参数
      </Button>
    </div>
    <Spin v-if="loading" aria-label="正在读取设备状态" />
    <Alert v-else-if="error" type="warning" :message="error" show-icon>
      <template #action>
        <Button size="small" @click="load">重新加载</Button>
      </template>
    </Alert>
    <template v-else-if="device">
      <div class="management-toolbar">
        <div class="management-toolbar-actions">
          <span class="font-medium">设备密钥</span>
          <code v-if="device.bound">{{ device.masked_key ?? '无法读取' }}</code>
          <Tag v-if="!device.bound">未绑定设备</Tag>
          <template v-else>
            <Tag :color="device.enabled ? 'success' : 'gold'">
              {{ device.enabled ? '设备推送已开启' : '设备推送已暂停' }}
            </Tag>
            <Tag v-if="device.private_enabled">私聊提醒已开启</Tag>
            <Tag v-else>私聊提醒未开启</Tag>
          </template>
        </div>
        <Button v-if="canEdit && !editing" @click="editing = true">
          {{ device.bound ? '修改设备密钥' : '设置设备密钥' }}
        </Button>
      </div>
      <div v-if="canEdit && editing" class="grid gap-3">
        <label class="grid min-w-0 gap-2">
          <span>新设备密钥</span>
          <Input
            v-model:value="keyDraft"
            type="password"
            autocomplete="new-password"
            :spellcheck="false"
            :disabled="saving"
            placeholder="输入新密钥或官方 Bark 链接，留空不修改"
            aria-label="新设备密钥"
          />
        </label>
        <Alert
          show-icon
          type="warning"
          message="更换密钥后将暂停设备推送，关闭原私聊提醒并重置推送内容。须由本人在 /bark 核对设备、恢复推送，并按需重新开启私聊提醒。"
        />
        <div class="management-toolbar-actions">
          <Button
            type="primary"
            :disabled="!keyDraft.trim() || saving"
            :loading="saving"
            @click="save"
          >
            保存密钥
          </Button>
          <Button :disabled="saving" @click="cancelEdit">取消</Button>
        </div>
      </div>
      <div
        v-else-if="!device.enabled || !canEdit"
        class="text-sm text-muted-foreground"
      >
        <p v-if="!device.enabled">
          {{
            device.bound
              ? '请本人在 /bark 中核对并恢复推送。'
              : '请本人在 /bark 中绑定设备，或由管理员设置后本人确认。'
          }}
        </p>
        <p v-if="!canEdit">仅登录的员工超级管理员可修改设备密钥。</p>
      </div>
    </template>
  </section>
  <NotificationSettings
    v-if="showSettings"
    :user="user"
    @close="closeSettings"
  />
</template>
