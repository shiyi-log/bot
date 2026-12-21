<script lang="ts" setup>
import type { CommerceCdkSettings } from '#/api/commerce-cdks';

import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';

import { Alert, Button, message, Spin, Switch } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import {
  getCommerceCdkSettingsApi,
  saveCommerceCdkSettingsApi,
} from '#/api/commerce-cdks';
import { useAuthStore } from '#/store';

import CdkCodeList from './cdk-code-list.vue';
import CdkGenerateDialog from './cdk-generate-dialog.vue';

const props = defineProps<{ bot: number; telegramBotId: null | string }>();
const auth = useAuthStore();
const viewer = auth.session?.user?.id;
const canRead = computed(
  () => auth.session?.user?.id === viewer && auth.can('commerce.orders.read'),
);
const canManage = computed(() => canRead.value && auth.can('commerce.orders'));
const settings = shallowRef<CommerceCdkSettings>();
const saving = shallowRef(false);
const loading = shallowRef(false);
const dialogOpen = shallowRef(false);
const version = shallowRef(0);
const settingsError = shallowRef('');
const saveError = shallowRef('');
let session = 0;
let controller: AbortController | undefined;

async function loadSettings() {
  if (!canManage.value) return;
  controller?.abort();
  controller = new AbortController();
  const { signal } = controller;
  loading.value = true;
  settings.value = undefined;
  settingsError.value = '';
  try {
    const result = await getCommerceCdkSettingsApi(props.bot, signal);
    if (signal.aborted) return;
    if (
      result.bot !== props.bot ||
      typeof result.recharge_enabled !== 'boolean'
    ) {
      throw new BotApiError(undefined, '充值码设置与所选机器人不一致。');
    }
    settings.value = result;
  } catch (cause) {
    if (!signal.aborted)
      settingsError.value = botApiErrorMessage(
        cause,
        '充值码设置加载失败，请重试。',
      );
  } finally {
    if (!signal.aborted) loading.value = false;
  }
}

function reset() {
  session++;
  controller?.abort();
  settings.value = undefined;
  settingsError.value = '';
  saveError.value = '';
  dialogOpen.value = false;
  saving.value = false;
  loading.value = false;
}

watch(
  [() => props.bot, () => props.telegramBotId, canRead, canManage],
  () => {
    reset();
    return loadSettings();
  },
  { immediate: true },
);
onBeforeUnmount(reset);

async function changeEnabled(enabled: boolean) {
  if (
    !canManage.value ||
    !props.telegramBotId ||
    saving.value ||
    loading.value ||
    settings.value?.bot !== props.bot ||
    settings.value.recharge_enabled === enabled
  )
    return;
  const owner = session;
  saving.value = true;
  saveError.value = '';
  try {
    const result = await saveCommerceCdkSettingsApi(
      props.bot,
      enabled,
      props.telegramBotId,
    );
    if (owner !== session) return;
    if (result.bot !== props.bot || result.recharge_enabled !== enabled) {
      throw new BotApiError(undefined, '充值码设置与提交内容不一致。');
    }
    settings.value = result;
    message.success(enabled ? '充值码渠道已开启' : '充值码渠道已关闭');
  } catch (cause) {
    if (owner !== session) return;
    saveError.value = botApiErrorMessage(
      cause,
      '未能确认充值码开关状态，请核对最新设置。',
    );
    await loadSettings();
  } finally {
    if (owner === session) saving.value = false;
  }
}

function closeDialog() {
  dialogOpen.value = false;
  version.value++;
}
</script>

<template>
  <template v-if="canRead">
    <div class="mb-4 flex flex-wrap items-center gap-3">
      <span>充值码渠道</span>
      <template v-if="canManage">
        <Spin v-if="loading" size="small" />
        <Switch
          v-else-if="settings"
          aria-label="开启充值码渠道"
          :checked="settings.recharge_enabled"
          :disabled="saving || !telegramBotId"
          :loading="saving"
          @change="(checked) => changeEnabled(checked === true)"
        />
        <Button
          v-if="settings?.recharge_enabled && telegramBotId"
          type="primary"
          :disabled="saving"
          @click="dialogOpen = true"
          >生成充值码</Button
        >
        <span v-if="!telegramBotId">请先绑定机器人身份。</span>
      </template>
      <span v-else class="text-muted-foreground text-sm">只读</span>
    </div>
    <Alert
      v-if="saveError"
      class="mb-3"
      show-icon
      type="warning"
      :message="saveError"
    />
    <Alert
      v-if="settingsError"
      class="mb-3"
      show-icon
      type="error"
      :message="settingsError"
    >
      <template #action>
        <Button size="small" @click="loadSettings">重试</Button>
      </template>
    </Alert>
    <CdkCodeList :key="version" :bot="bot" :telegram-bot-id="telegramBotId" />
    <CdkGenerateDialog
      v-if="
        dialogOpen && canManage && settings?.recharge_enabled && telegramBotId
      "
      :bot="bot"
      :telegram-bot-id="telegramBotId"
      kind="recharge"
      @close="closeDialog"
    />
  </template>
</template>
