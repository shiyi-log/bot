<script setup lang="ts">
import type { FormItemProps } from 'ant-design-vue';

import type { TelegramBotButton } from '#/api/telegram-bots';

import { computed, onBeforeUnmount, shallowRef } from 'vue';

import { Button, FormItem, Select } from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';

import { loadButtonPages, parentButtonOptions } from './button-options';

const { bot, editing } = defineProps<{
  bot: number;
  editing: TelegramBotButton | undefined;
}>();
const parent = defineModel<null | number>('value', { required: true });
const choices = shallowRef<ReturnType<typeof parentButtonOptions>>();
const loading = shallowRef(false);
const error = shallowRef('');
let active = true;

const missing = computed(
  () =>
    parent.value !== null &&
    choices.value !== undefined &&
    !choices.value.some((option) => option.value === parent.value),
);
const unavailable = '原上级已不可用，请重新选择。';
const options = computed(() => {
  const root = { label: '/start（一级菜单）', value: '/start' };
  const candidates = choices.value ?? [];
  if (parent.value === null || (choices.value && !missing.value)) {
    return [root, ...candidates];
  }
  // 未展开选择框或读取失败时，保留原上级，不能静默改回一级。
  return [
    root,
    {
      disabled: true,
      label: `${editing?.parent_text ?? '原上级'} #${parent.value}`,
      value: parent.value,
    },
    ...candidates,
  ];
});
const selection = computed({
  get: () => parent.value ?? '/start',
  set(value: number | string) {
    if (value === '/start') parent.value = null;
    else if (
      typeof value === 'number' &&
      choices.value?.some((item) => item.value === value)
    ) {
      parent.value = value;
    }
  },
});
const rules: FormItemProps['rules'] = [
  {
    validator: async () => {
      if (missing.value) throw new Error(unavailable);
    },
  },
];

async function loadOptions() {
  if (loading.value || choices.value) return;
  loading.value = true;
  error.value = '';
  try {
    const buttons = await loadButtonPages(bot, () => active);
    if (buttons) choices.value = parentButtonOptions(buttons, editing?.id);
  } catch (error_) {
    if (active) error.value = botApiErrorMessage(error_, '读取上级按钮失败。');
  } finally {
    loading.value = false;
  }
}

onBeforeUnmount(() => {
  active = false;
});
</script>

<template>
  <FormItem label="上级键盘或按钮" name="parent" :rules="rules">
    <Select
      v-model:value="selection"
      :loading="loading"
      :options="options"
      option-filter-prop="label"
      show-search
      @dropdown-visible-change="(open) => open && loadOptions()"
    />
    <template #extra>
      <span v-if="error" role="alert">
        {{ error }}
        <Button
          html-type="button"
          size="small"
          type="link"
          @click="loadOptions"
        >
          重新加载
        </Button>
      </span>
      <span v-else-if="missing" role="alert">{{ unavailable }}</span>
      <span v-else>一级入口选 /start。子按钮在点击上级后显示。</span>
    </template>
  </FormItem>
</template>
