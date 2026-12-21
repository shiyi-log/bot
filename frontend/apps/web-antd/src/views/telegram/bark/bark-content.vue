<script lang="ts" setup>
import type {
  BarkContentMode,
  BarkContentSettings,
} from '#/api/telegram-directory';

import { computed } from 'vue';

import { RadioGroup, Tag } from 'ant-design-vue';

const props = defineProps<{
  disabled: boolean;
  settings: BarkContentSettings | null;
}>();
const selected = defineModel<BarkContentMode>({ required: true });

const modes = ['private', 'summary', 'full'] as const;
const labels = { private: '隐私', summary: '摘要', full: '正文' };
const options = modes.map((value) => ({ label: labels[value], value }));
const descriptions = {
  private: '只提示收到新私聊和时间，隐藏发送者及正文。',
  summary: '显示发送者名称、时间和消息类型，隐藏正文。',
  full: '在摘要后附上最多 1000 字的文字或媒体说明，不发送附件。受保护的消息或识别出的疑似验证码仅提示时间。',
};
const examples = {
  private: '14:30 · 你收到一条新的私聊消息。',
  summary: '14:30 · 小林 · 文字消息',
  full: '14:30 · 小林 · 文字消息 · 明天上午见。',
};

const hint = computed(() => {
  const current = props.settings;
  if (!current) return '';
  if (selected.value === current.pending) {
    return '本人在 /bark 确认后生效。选回当前模式并保存可撤销申请。';
  }
  if (selected.value === current.mode) {
    return current.pending
      ? '保存后将撤销待确认的申请，保留当前模式。'
      : '更改内容不会开启私聊提醒。本人可在 /bark 管理提醒。';
  }
  return modes.indexOf(selected.value) > modes.indexOf(current.mode)
    ? '保存后，需本人在 /bark 确认才会向 Bark 发送更多信息。'
    : '保存后立即按新模式减少推送内容。';
});
</script>

<template>
  <section class="mb-4 border-t pt-4" aria-label="Bark 私聊推送内容">
    <div class="mb-3 flex flex-wrap items-center gap-2">
      <h3 class="font-semibold">Bark 私聊推送内容</h3>
      <template v-if="settings">
        <Tag>当前模式 · {{ labels[settings.mode] }}</Tag>
        <Tag v-if="settings.pending" color="gold">
          待本人确认 · {{ labels[settings.pending] }}
        </Tag>
      </template>
    </div>
    <template v-if="settings">
      <RadioGroup
        v-model:value="selected"
        name="bark-content"
        role="radiogroup"
        aria-label="推送内容"
        button-style="solid"
        option-type="button"
        :disabled="disabled"
        :options="options"
      />
      <div class="mt-3 rounded-md border p-3 text-sm" aria-live="polite">
        <p>{{ descriptions[selected] }}</p>
        <p class="mt-1 text-muted-foreground">
          示例 · {{ examples[selected] }}
        </p>
      </div>
      <p class="mt-2 text-sm text-muted-foreground">{{ hint }}</p>
    </template>
    <p v-else class="text-sm text-muted-foreground">
      暂无可配置的设备。请本人在机器人私聊中发送
      <code>/bark</code> 绑定设备或恢复推送。
    </p>
  </section>
</template>
