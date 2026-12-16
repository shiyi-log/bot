<script setup lang="ts">
import type { OrderHandlingState, OrderHandlingStatus } from '#/api/commerce';
import type { HandlingTarget } from '#/api/commerce-handling';

import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';

import { Button, Segmented, Tag } from 'ant-design-vue';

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
const draft = shallowRef<OrderHandlingStatus>();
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

// 编辑期间同样暂停外层轮询、审核与交付，避免刷新替换正在核对的记录。
function edit() {
  if (!editable.value || props.disabled || error.value || saving.value) return;
  draft.value = props.record.handling_status;
  emit('busyChange', true);
}

function finish() {
  draft.value = undefined;
  emit('busyChange', false);
}

watch(
  () => props.record,
  () => {
    error.value = '';
    if (!saving.value && draft.value) finish();
  },
);
watch(editable, (allowed) => {
  if (!allowed && !saving.value && draft.value) finish();
});
onBeforeUnmount(() => {
  active = false;
});

async function save() {
  const record = props.record;
  const status = draft.value;
  if (
    !active ||
    !editable.value ||
    props.disabled ||
    saving.value ||
    error.value ||
    !status ||
    status === record.handling_status ||
    record.handling_version === undefined
  )
    return;

  saving.value = true;
  try {
    const result = await updateOrderHandlingApi(record, {
      handling_status: status,
      handling_version: record.handling_version,
    });
    if (active && props.record === record && editable.value)
      emit('updated', result);
  } catch (error_) {
    if (!active || props.record !== record || !editable.value) return;
    // 保存超时也可能已成功，等详情重新读取后再允许修改。
    error.value =
      error_ instanceof BotApiError && error_.status === 409
        ? '人工处理状态更新冲突，请刷新详情后重试。'
        : botApiErrorMessage(error_, '未能确认人工处理状态，请刷新详情核对。');
  } finally {
    saving.value = false;
    if (active) finish();
  }
}
</script>

<template>
  <div v-if="record.handling_status" class="handling-control">
    <template v-if="editable && draft">
      <Segmented
        v-model:value="draft"
        role="radiogroup"
        aria-label="人工处理"
        :disabled="disabled || saving"
        :options="handlingOptions"
      />
      <div class="handling-actions">
        <Button :disabled="saving" @click="finish">取消</Button>
        <Button
          type="primary"
          :loading="saving"
          :disabled="disabled || saving || draft === record.handling_status"
          @click="save"
        >
          保存
        </Button>
      </div>
    </template>
    <template v-else>
      <Tag
        role="status"
        :color="
          record.handling_status === 'handled'
            ? 'success'
            : record.handling_status === 'processing'
              ? 'processing'
              : 'default'
        "
      >
        {{ handlingLabel(record.handling_status) }}
      </Tag>
      <Button
        v-if="editable"
        type="primary"
        :disabled="disabled || !!error"
        @click="edit"
      >
        编辑状态
      </Button>
    </template>
    <span v-if="error" class="w-full text-destructive text-sm" role="alert">{{
      error
    }}</span>
  </div>
</template>

<style scoped>
.handling-control,
.handling-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
}
.handling-control {
  flex: 1;
  justify-content: space-between;
}
.handling-actions {
  margin-inline-start: auto;
}
.handling-control :deep(.ant-segmented) {
  max-width: 100%;
  background: var(--bot-raised);
}
.handling-control :deep(.ant-segmented-item-selected) {
  color: var(--bot-accent);
  background: var(--bot-surface);
}
.handling-control :deep(.ant-btn) {
  height: 2rem;
  padding-inline: 0.875rem;
  border-radius: 0.5rem;
}
@media (max-width: 520px) {
  .handling-control :deep(.ant-segmented-item-label) {
    padding-inline: 0.4rem;
    font-size: 0.8125rem;
  }
}
</style>
