<script setup lang="ts">
import type { TelegramBot } from '#/api/telegram-bots';
import type { FormInstance } from 'ant-design-vue';

import { computed, useTemplateRef } from 'vue';

import {
  Alert,
  Checkbox,
  Form,
  FormItem,
  Input,
  Modal,
  Switch,
  Tag,
} from 'ant-design-vue';

import { tokenStatus } from './credential-status';
import { useBotEditor } from './use-bot-editor';

const { onSaved } = defineProps<{ onSaved: () => Promise<void> }>();
const {
  clearStoredToken,
  closeEditor,
  editingBot,
  form,
  modalOpen,
  openEditor,
  saveBot,
  saveError,
  saving,
  tokenInput,
} = useBotEditor(onSaved);
const formRef = useTemplateRef<FormInstance>('formRef');
const modalTitle = computed(() =>
  editingBot.value ? '编辑机器人' : '新增机器人',
);

function open(bot?: TelegramBot) {
  formRef.value?.clearValidate();
  openEditor(bot);
}

function submitBot() {
  return saveBot(async () => formRef.value?.validate());
}

defineExpose({ open });
</script>

<template>
  <Modal
    :open="modalOpen"
    :cancel-button-props="{ disabled: saving }"
    :closable="!saving"
    :confirm-loading="saving"
    :keyboard="!saving"
    :mask-closable="!saving"
    :title="modalTitle"
    ok-text="保存"
    width="680px"
    @cancel="closeEditor"
    @ok="submitBot"
  >
    <Alert
      v-if="saveError"
      :message="saveError"
      class="mb-4"
      show-icon
      type="error"
    />
    <Form ref="formRef" :disabled="saving" :model="form" layout="vertical">
      <FormItem
        label="名称"
        name="name"
        :rules="[{ required: true, message: '请输入机器人名称' }]"
      >
        <Input
          v-model:value="form.name"
          :maxlength="128"
          placeholder="例如：主服务机器人"
        />
      </FormItem>
      <FormItem label="用户名" name="username">
        <Input
          v-model:value="form.username"
          :maxlength="64"
          placeholder="不含或包含 @ 均可"
        />
      </FormItem>
      <FormItem label="Telegram ID" name="telegram_id">
        <Input
          :value="form.telegram_id ?? ''"
          inputmode="numeric"
          placeholder="可选"
          @update:value="form.telegram_id = $event || null"
        />
      </FormItem>
      <FormItem html-for="telegram-bot-token" label="机器人令牌">
        <Input.Password
          id="telegram-bot-token"
          v-model:value="tokenInput"
          :disabled="clearStoredToken"
          :visibility-toggle="false"
          autocomplete="new-password"
          :placeholder="
            editingBot
              ? '输入新令牌，留空则保留当前配置'
              : '粘贴 BotFather 提供的令牌（可选）'
          "
        />
        <div v-if="editingBot" class="mt-2">
          <Tag
            :color="editingBot.credential_configured ? 'success' : 'warning'"
          >
            {{
              tokenStatus(
                editingBot.credential_configured,
                editingBot.credential_source,
              )
            }}
          </Tag>
          <Checkbox
            v-if="editingBot.credential_source === 'stored'"
            v-model:checked="clearStoredToken"
          >
            保存时清除已存令牌
          </Checkbox>
        </div>
        <div
          v-if="clearStoredToken && editingBot?.token_env_var"
          class="mt-2 text-sm text-muted-foreground"
        >
          清除后会使用仍有效的环境变量令牌。
        </div>
      </FormItem>
      <FormItem label="启用机器人" name="enabled">
        <Switch v-model:checked="form.enabled" aria-label="启用机器人" />
      </FormItem>
      <FormItem label="发送欢迎消息" name="welcome_enabled">
        <Switch
          v-model:checked="form.welcome_enabled"
          aria-label="发送欢迎消息"
        />
      </FormItem>
      <FormItem label="允许克隆" name="clone_enabled">
        <Switch v-model:checked="form.clone_enabled" aria-label="允许克隆" />
      </FormItem>
      <FormItem
        label="欢迎消息"
        name="welcome_message"
        :rules="[{ required: true, message: '请输入欢迎消息' }]"
      >
        <Input.TextArea
          v-model:value="form.welcome_message"
          :auto-size="{ minRows: 4, maxRows: 10 }"
          :disabled="!form.welcome_enabled"
          :maxlength="2000"
          placeholder="欢迎 {first_name} 加入 {group_title}！"
          show-count
        />
      </FormItem>
      <Alert
        message="可用变量：{first_name}、{last_name}、{username}、{user_id}、{group_title}、{group_id}"
        show-icon
        type="info"
      />
    </Form>
  </Modal>
</template>
