<script setup lang="ts">
import type { OrderHandlingState } from '#/api/commerce';
import type { HandlingTarget } from '#/api/commerce-handling';

import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';

import { Segmented, Spin } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { updateOrderHandlingApi } from '#/api/commerce-handling';
import { useAuthStore } from '#/store';

import { handlingLabel, handlingOptions } from './commerce-display';

const props = defineProps<{
  disabled?: boolean;
  record: HandlingTarget & Partial<OrderHandlingState>;
}>();
const emit = defineEmits<{
  busyChange: [boolean];
  updated: [OrderHandlingState];
}>();
const auth = useAuthStore();
const viewerId = auth.session?.user?.id;
const saving = shallowRef(false);
const error = shallowRef('');
const editable = computed(() => {
  const record = props.record;
  const capability =
    'public_id' in record
      ? 'commerce.orders.handle'
      : 'commerce.recharges.handle';
  return (
    auth.session?.user?.id === viewerId &&
    auth.can(capability) &&
    handlingOptions.some((item) => item.value === record.handling_status) &&
    record.handling_version !== undefined &&
    Number.isSafeInteger(record.handling_version) &&
    record.handling_version >= 0
  );
});
let active = true;

watch(
  () => props.record,
  () => {
    error.value = '';
  },
);
onBeforeUnmount(() => {
  active = false;
});

async function change(value: number | string) {
  const record = props.record;
  const option = handlingOptions.find((item) => item.value === value);
  if (
    !active ||
    !editable.value ||
    props.disabled ||
    saving.value ||
    error.value ||
    !option ||
    option.value === record.handling_status ||
    record.handling_version === undefined
  )
    return;

  saving.value = true;
  emit('busyChange', true);
  try {
    const result = await updateOrderHandlingApi(record, {
      handling_status: option.value,
      handling_version: record.handling_version,
    });
    if (active && props.record === record) emit('updated', result);
  } catch (cause) {
    if (!active || props.record !== record) return;
    // 保存超时也可能已成功，等详情重新读取后再允许修改。
    error.value =
      cause instanceof BotApiError && cause.status === 409
        ? '人工处理状态更新冲突，请刷新详情后重试。'
        : botApiErrorMessage(cause, '未能确认人工处理状态，请刷新详情核对。');
  } finally {
    saving.value = false;
    if (active) emit('busyChange', false);
  }
}
</script>

<template>
  <div v-if="record.handling_status" class="flex flex-wrap items-center gap-2">
    <span>人工处理</span>
    <!-- 分段控件会保留原生单选框的点击状态，保存期间始终以服务端确认为准。 -->
    <Segmented
      v-if="editable"
      :key="saving ? 'saving' : 'ready'"
      role="radiogroup"
      aria-label="人工处理"
      :disabled="disabled || saving || Boolean(error)"
      :options="handlingOptions"
      :value="record.handling_status"
      @change="change"
    />
    <span v-else>{{ handlingLabel(record.handling_status) }}</span>
    <Spin v-if="saving" size="small" aria-label="正在保存人工处理状态" />
    <span v-if="error" class="text-destructive text-sm" role="alert">{{
      error
    }}</span>
  </div>
</template>
