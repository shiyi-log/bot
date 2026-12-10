<script lang="ts" setup>
import type { OperationLogSettings } from '#/api/operation-logs';

import { onMounted, shallowRef, useId } from 'vue';

import { Alert, Button, Card, Switch } from 'ant-design-vue';

import {
  getOperationLogSettingsApi,
  updateOperationLogSettingsApi,
} from '#/api/operation-logs';

const descriptionId = useId();
const settings = shallowRef<OperationLogSettings>();
const isLoading = shallowRef(false);
const savingField = shallowRef<keyof OperationLogSettings>();
const error = shallowRef('');

const logOptions: {
  description: string;
  key: keyof OperationLogSettings;
  label: string;
}[] = [
  {
    description:
      '开启后，新的后台管理操作会写入日志列表并输出到后端控制台。关闭后保留已有记录。',
    key: 'operation_log_enabled',
    label: '记录并输出操作日志',
  },
  {
    description: '控制扫块器启动、批次和停止时的常规输出。扫块错误仍会输出。',
    key: 'tron_scan_log_enabled',
    label: '输出 TRON 扫块器日志',
  },
];

async function loadSettings() {
  if (isLoading.value || savingField.value) {
    return;
  }
  isLoading.value = true;
  error.value = '';
  try {
    settings.value = await getOperationLogSettingsApi();
  } catch {
    error.value = '无法读取日志开关。';
  } finally {
    isLoading.value = false;
  }
}

async function saveSetting(
  field: keyof OperationLogSettings,
  checked: boolean | number | string,
) {
  if (
    typeof checked !== 'boolean' ||
    !settings.value ||
    settings.value[field] === checked ||
    isLoading.value ||
    savingField.value
  ) {
    return;
  }
  savingField.value = field;
  try {
    settings.value = await updateOperationLogSettingsApi({
      [field]: checked,
    });
  } catch {
    // 请求失败时，服务端可能已经保存。重新读取后再允许修改。
    settings.value = undefined;
    error.value = '无法确认日志开关是否已保存。';
  } finally {
    savingField.value = undefined;
  }
}

onMounted(loadSettings);
</script>

<template>
  <Card :loading="isLoading" class="mb-4">
    <template #title>
      <h2 class="text-base font-semibold">日志开关</h2>
    </template>
    <Alert v-if="error" :message="error" show-icon type="error">
      <template #action>
        <Button size="small" @click="loadSettings">重新读取</Button>
      </template>
    </Alert>
    <div v-else-if="settings" class="grid gap-4">
      <div
        v-for="option in logOptions"
        :key="option.key"
        class="management-toolbar border-t border-border pt-4 first:border-0 first:pt-0"
      >
        <div class="min-w-0">
          <p class="font-medium">{{ option.label }}</p>
          <p
            :id="`${descriptionId}-${option.key}`"
            class="mt-1 text-sm text-muted-foreground"
          >
            {{ option.description }}
          </p>
        </div>
        <Switch
          :aria-describedby="`${descriptionId}-${option.key}`"
          :aria-label="option.label"
          :checked="settings[option.key]"
          :disabled="savingField !== undefined"
          :loading="savingField === option.key"
          @change="(checked) => saveSetting(option.key, checked)"
        />
      </div>
    </div>
  </Card>
</template>
