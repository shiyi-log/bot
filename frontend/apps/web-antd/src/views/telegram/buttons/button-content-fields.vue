<script setup lang="ts">
import type { FormItemProps } from 'ant-design-vue';

import type { TelegramBotButtonModule } from '#/api/telegram-bots';

import { computed } from 'vue';

import { FormItem, Input } from 'ant-design-vue';

import { buttonModules } from './button-options';

const { keyboardHint = undefined, module } = defineProps<{
  keyboardHint?: string;
  module: TelegramBotButtonModule;
}>();
const text = defineModel<string>('text', { required: true });
const callbackText = defineModel<string>('callbackText', { required: true });
const url = defineModel<string>('url', { required: true });

const isPreset = computed(() => module === 'preset');
const callbackHint = computed(() => {
  if (isPreset.value) return '可用 {content} 插入按钮文字。';
  if (!module) return '留空时只回复链接。可用 {content} 指定链接的位置。';
  if (['menu', 'tron_monitor', 'welcome'].includes(module))
    return '填写后替换入口回复，保留菜单。可用 {content} 插入默认回复。';
  return '文案显示在模块内容前。可用 {content} 指定原有内容的位置。';
});
const callbackRules: FormItemProps['rules'] = [
  {
    validator: async (_rule, value: string) => {
      if (value.length > 4096) throw new Error('回调文案不能超过 4096 个字符');
      if (value.indexOf('{content}') !== value.lastIndexOf('{content}'))
        throw new Error('{content} 只能使用一次');
    },
  },
];
const textRules = computed<FormItemProps['rules']>(() => [
  ...(module && !isPreset.value
    ? []
    : [{ required: true, whitespace: true, message: '请输入按钮文字' }]),
  ...(keyboardHint
    ? [{ pattern: /^(?!\s*\/)/u, message: '底部键盘文字不能以 / 开头' }]
    : []),
]);
const linkHint = computed(() => {
  if (isPreset.value) return;
  return keyboardHint
    ? '点击后，机器人会回复此链接。'
    : '消息中的链接按钮直接打开网址，不触发机器人回复。';
});
</script>

<template>
  <FormItem
    label="按钮文字"
    name="text"
    :extra="keyboardHint"
    :rules="textRules"
  >
    <Input
      v-model:value="text"
      :maxlength="64"
      :placeholder="
        module && !isPreset ? buttonModules[module].label : '例如：帮助中心'
      "
      show-count
    />
  </FormItem>
  <FormItem
    v-if="module || keyboardHint"
    label="回调文案"
    name="callback_text"
    :extra="callbackHint"
    :rules="callbackRules"
  >
    <Input.TextArea
      v-model:value="callbackText"
      :auto-size="{ minRows: 3, maxRows: 7 }"
      :maxlength="4096"
      :placeholder="
        isPreset
          ? '选填，例如「点击下方链接查看使用指南」'
          : '用户点击按钮后收到的回复，留空使用默认文案'
      "
      show-count
    />
  </FormItem>
  <FormItem
    v-if="!module || isPreset"
    label="链接"
    name="url"
    :extra="linkHint"
    :rules="[
      { required: !isPreset, message: '请输入链接' },
      {
        type: 'url',
        message: '请输入完整的 http 或 https 链接',
      },
      {
        pattern: /^https?:\/\//iu,
        message: '请输入完整的 http 或 https 链接',
      },
    ]"
  >
    <Input
      v-model:value="url"
      :maxlength="500"
      :placeholder="
        isPreset ? '选填，例如 https://example.com/help' : 'https://example.com'
      "
    />
  </FormItem>
</template>
