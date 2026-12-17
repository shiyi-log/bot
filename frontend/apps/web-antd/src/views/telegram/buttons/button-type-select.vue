<script setup lang="ts">
import type {
  ButtonPreset,
  TelegramBotButtonModule,
} from '#/api/telegram-bots';

import { computed, onBeforeUnmount, onMounted, shallowRef } from 'vue';

import { useMediaQuery } from '@vueuse/core';
import { Button, FormItem, Select } from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';
import { useAuthStore } from '#/store';

import {
  buttonAvailable,
  buttonModules,
  loadPresetPages,
} from './button-options';

const { bot, created, module, preset } = defineProps<{
  bot: number;
  created: ButtonPreset[];
  module: TelegramBotButtonModule;
  preset: null | number;
}>();
const emit = defineEmits<{
  change: [module: TelegramBotButtonModule, preset?: ButtonPreset];
}>();

const expanded = useMediaQuery('(min-width: 640px) and (min-height: 840px)');
const loading = shallowRef(false);
const error = shallowRef('');
const presets = shallowRef<ButtonPreset[]>([]);
let active = true;

const auth = useAuthStore();
const builtIns = computed(() =>
  (Object.keys(buttonModules) as TelegramBotButtonModule[])
    .filter((value) => value !== 'preset')
    .map((value) => {
      const disabled = !buttonAvailable(value, auth.moduleEnabled);
      const label = buttonModules[value].label;
      return {
        disabled,
        label: disabled ? `${label}（模块停用）` : label,
        value,
      };
    })
    .filter((option) => !option.disabled || option.value === module),
);
const custom = computed(() => {
  // 新保存的预设立刻可选，刷新失败时也保留服务端已确认的结果。
  const choices = new Map<string, ButtonPreset>();
  for (const item of [...created, ...presets.value]) {
    if (item.bot === bot) choices.set(`preset:${item.id}`, item);
  }
  return choices;
});
const options = computed(() => {
  const entries = [...custom.value].map(([value, item]) => ({
    label: `预设 · ${item.text}`,
    value,
  }));
  if (preset && !custom.value.has(`preset:${preset}`)) {
    entries.push({ label: `预设 #${preset}`, value: `preset:${preset}` });
  }
  return [...entries, ...builtIns.value];
});
const selection = computed({
  get() {
    if (module !== 'preset') return module;
    return preset ? `preset:${preset}` : undefined;
  },
  set(value: string) {
    const item = custom.value.get(value);
    if (item) emit('change', 'preset', item);
    else {
      const builtIn = builtIns.value.find((option) => option.value === value);
      if (builtIn && !builtIn.disabled) emit('change', builtIn.value);
    }
  },
});

async function load() {
  if (loading.value) return;
  loading.value = true;
  error.value = '';
  try {
    const result = await loadPresetPages(bot, () => active);
    if (active && result) presets.value = result;
  } catch (error_) {
    if (active) error.value = botApiErrorMessage(error_, '读取预设按钮失败。');
  } finally {
    loading.value = false;
  }
}

onMounted(load);
onBeforeUnmount(() => {
  active = false;
});
</script>

<template>
  <FormItem label="按钮类型" name="module">
    <Select
      v-model:value="selection"
      :list-height="expanded ? 380 : 256"
      :loading="loading"
      :options="options"
      :virtual="false"
      option-filter-prop="label"
      placeholder="请选择按钮类型"
      show-search
    />
    <template #extra>
      <span v-if="error" role="alert">
        {{ error }}
        <Button html-type="button" size="small" type="link" @click="load">
          重新加载
        </Button>
      </span>
      <span v-else-if="module === 'preset' && !preset">
        请为当前机器人重新选择按钮类型。
      </span>
      <template v-else>{{ buttonModules[module].hint }}</template>
    </template>
  </FormItem>
</template>
