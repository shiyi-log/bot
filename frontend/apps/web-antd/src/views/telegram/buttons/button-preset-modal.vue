<script setup lang="ts">
import type { FormInstance } from 'ant-design-vue';

import type { EntityOption } from '../use-entity-options';

import type { ButtonPreset } from '#/api/telegram-bots';

import { onBeforeUnmount, reactive, shallowRef, useTemplateRef } from 'vue';

import { Alert, Form, Modal } from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';
import { createButtonPresetApi } from '#/api/telegram-bots';

import ButtonContentFields from './button-content-fields.vue';

const { bot } = defineProps<{ bot: EntityOption }>();
const emit = defineEmits<{
  close: [];
  saved: [preset: ButtonPreset];
}>();
const form = reactive({ callback_text: '', text: '', url: '' });
const formRef = useTemplateRef<FormInstance>('formRef');
const error = shallowRef('');
const saving = shallowRef(false);
let active = true;

async function save() {
  if (saving.value || !formRef.value) return;
  saving.value = true;
  error.value = '';
  try {
    const valid = await formRef.value.validate().then(
      () => true,
      () => false,
    );
    if (!active || !valid) return;
    const preset = await createButtonPresetApi({
      bot: bot.value,
      callback_text: form.callback_text.trim(),
      text: form.text.trim(),
      url: form.url.trim(),
    });
    if (!active) return;
    if (preset.bot === bot.value) emit('saved', preset);
    else error.value = '预设所属机器人不匹配，请刷新后核对。';
  } catch (error_) {
    error.value = botApiErrorMessage(error_, '保存预设失败，请重试。');
  } finally {
    saving.value = false;
  }
}

onBeforeUnmount(() => {
  active = false;
});
</script>

<template>
  <Modal
    open
    centered
    :body-style="{ maxHeight: 'calc(100dvh - 160px)', overflowY: 'auto' }"
    :cancel-button-props="{ disabled: saving }"
    :closable="!saving"
    :confirm-loading="saving"
    :mask-closable="!saving"
    ok-text="保存"
    title="添加预设入口"
    @cancel="!saving && emit('close')"
    @ok="save"
  >
    <p class="mb-5 break-words text-sm text-muted-foreground">
      保存后，可在「{{ bot.label }}」的按钮类型中选择此预设。
    </p>
    <Alert v-if="error" :message="error" class="mb-4" show-icon type="error" />
    <Form ref="formRef" :disabled="saving" :model="form" layout="vertical">
      <ButtonContentFields
        v-model:text="form.text"
        v-model:callback-text="form.callback_text"
        v-model:url="form.url"
        module="preset"
      />
    </Form>
  </Modal>
</template>
