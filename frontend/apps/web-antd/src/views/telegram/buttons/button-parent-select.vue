<script setup lang="ts">
import type { FormItemProps } from 'ant-design-vue';

import type {
  TelegramBotButton,
  TelegramBotButtonPlacement,
} from '#/api/telegram-bots';

import { computed, onBeforeUnmount, onMounted, shallowRef, watch } from 'vue';

import { Button, FormItem, Select } from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';

import {
  buttonPlacements,
  loadButtonPages,
  nextButtonSlot,
  parentButtonOptions,
} from './button-options';

const { autoPlace, bot, editing, newPreset, parentText, placement } =
  defineProps<{
    autoPlace: boolean;
    bot: number;
    editing: TelegramBotButton | undefined;
    newPreset: boolean;
    parentText: string | undefined;
    placement: TelegramBotButtonPlacement;
  }>();
const emit = defineEmits<{
  slot: [slot: ReturnType<typeof nextButtonSlot>];
}>();
const parent = defineModel<null | number>('value', { required: true });
const buttons = shallowRef<TelegramBotButton[]>();
const choices = computed(
  () => buttons.value && parentButtonOptions(buttons.value, editing?.id),
);
const loading = shallowRef(false);
const error = shallowRef('');
const full = shallowRef(false);
let needsSlot = false;
let active = true;

const missing = computed(
  () =>
    parent.value !== null &&
    choices.value !== undefined &&
    !choices.value.some((option) => option.value === parent.value),
);
const unavailable = '原上级已不可用，请重新选择。';
const options = computed(() => {
  const root = { label: '/start（首页）', value: '/start' };
  const candidates = choices.value ?? [];
  if (parent.value === null || (choices.value && !missing.value)) {
    return [root, ...candidates];
  }
  // 未展开选择框或读取失败时，保留原上级，不能静默改回首页。
  return [
    root,
    {
      disabled: true,
      label: `${parentText ?? '原上级'} #${parent.value}`,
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

function placeButton() {
  needsSlot = true;
  if (!buttons.value) {
    emit('slot', undefined);
    void loadOptions();
    return;
  }
  needsSlot = false;
  const slot = nextButtonSlot(
    buttons.value,
    parent.value,
    placement,
    editing?.id,
  );
  full.value = !slot;
  emit('slot', missing.value ? undefined : slot);
}

async function loadOptions() {
  if (loading.value || buttons.value) return;
  loading.value = true;
  error.value = '';
  try {
    const result = await loadButtonPages(bot, () => active);
    if (!active || !result) return;
    buttons.value = result;
    // 同一次加载期间可能已切换上级或显示位置，只按最后一次选择分配。
    if (needsSlot) placeButton();
  } catch (error_) {
    if (active) error.value = botApiErrorMessage(error_, '读取上级按钮失败。');
  } finally {
    loading.value = false;
  }
}

watch([parent, () => placement], placeButton);
watch(
  () => newPreset,
  (selected) => {
    if (selected && !autoPlace) placeButton();
  },
);
onMounted(() => {
  if (autoPlace) placeButton();
  else if (editing && parent.value !== (editing.parent ?? null))
    void loadOptions();
});
onBeforeUnmount(() => {
  active = false;
});
</script>

<template>
  <FormItem label="上级按钮" name="parent" :rules="rules">
    <Select
      v-model:value="selection"
      :loading="loading"
      :options="options"
      option-filter-prop="label"
      placeholder="搜索按钮文字、路径或编号"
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
      <span v-else-if="full" role="alert">
        当前上级的{{ buttonPlacements[placement] }}已满，请更换上级或显示位置。
      </span>
      <span v-else-if="loading">正在读取按钮和可用位置…</span>
      <span v-else>首页选 /start。按路径搜索上级，自动分配行列。</span>
    </template>
  </FormItem>
</template>
