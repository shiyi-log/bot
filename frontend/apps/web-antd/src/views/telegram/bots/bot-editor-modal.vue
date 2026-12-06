<script setup lang="ts">
import type { FormInstance } from 'ant-design-vue';

import type { TelegramBot } from '#/api/telegram-bots';

import { computed, useId, useTemplateRef } from 'vue';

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
const fieldId = useId();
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
    cancel-text="取消"
    ok-text="保存机器人"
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
      <fieldset class="editor-section">
        <legend class="editor-section-title">基本信息</legend>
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
        <div class="editor-identity">
          <FormItem label="用户名" name="username">
            <Input
              v-model:value="form.username"
              :maxlength="64"
              placeholder="例如 @service_bot"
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
        </div>
      </fieldset>

      <fieldset class="editor-section">
        <legend class="editor-section-title">令牌与权限</legend>
        <FormItem :html-for="`${fieldId}-token`" label="机器人令牌">
          <Input.Password
            :id="`${fieldId}-token`"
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
          <div v-if="editingBot" class="editor-token-state">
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
          <p
            v-if="clearStoredToken && editingBot?.token_env_var"
            class="editor-hint"
          >
            清除后会使用仍有效的环境变量令牌。
          </p>
        </FormItem>
        <div class="editor-toggle-panel">
          <FormItem class="editor-toggle" label="启用机器人" name="enabled">
            <Switch v-model:checked="form.enabled" aria-label="启用机器人" />
          </FormItem>
          <FormItem class="editor-toggle" label="允许克隆" name="clone_enabled">
            <Switch
              v-model:checked="form.clone_enabled"
              aria-label="允许克隆"
            />
          </FormItem>
        </div>
      </fieldset>

      <fieldset class="editor-section">
        <legend class="editor-section-title">欢迎消息</legend>
        <FormItem
          class="editor-toggle"
          label="发送欢迎消息"
          name="welcome_enabled"
        >
          <Switch
            v-model:checked="form.welcome_enabled"
            aria-label="发送欢迎消息"
          />
        </FormItem>
        <FormItem
          label="消息内容"
          name="welcome_message"
          :rules="[{ required: true, message: '请输入欢迎消息' }]"
        >
          <Input.TextArea
            v-model:value="form.welcome_message"
            :aria-describedby="`${fieldId}-variables`"
            :auto-size="{ minRows: 3, maxRows: 10 }"
            :disabled="!form.welcome_enabled"
            :maxlength="2000"
            placeholder="欢迎 {first_name} 加入 {group_title}！"
            show-count
          />
        </FormItem>
        <p :id="`${fieldId}-variables`" class="editor-hint editor-variables">
          可用变量
          <code>{first_name}</code> <code>{last_name}</code>
          <code>{username}</code> <code>{user_id}</code>
          <code>{group_title}</code> <code>{group_id}</code>
        </p>
      </fieldset>
    </Form>
  </Modal>
</template>

<style scoped>
.editor-section {
  min-inline-size: 0;
  padding: 0;
  margin: 0;
  border: 0;
}

.editor-section + .editor-section {
  margin-block-start: 1.125rem;
}

.editor-section-title {
  width: 100%;
  padding: 0 0 0.5rem;
  margin-block-end: 0.75rem;
  font-size: 0.9375rem;
  font-weight: 650;
  color: var(--bot-ink, inherit);
  border-block-end: 1px solid var(--bot-border, var(--border));
}

.editor-identity {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 14rem), 1fr));
  gap: 0 0.75rem;
}

.editor-section :deep(.ant-form-item) {
  margin-block-end: 0.85rem;
}

.editor-identity :deep(.ant-form-item),
.editor-toggle-panel :deep(.ant-form-item) {
  margin-block-end: 0;
}

.editor-toggle-panel {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 13rem), 1fr));
  gap: 0.45rem;
}

.editor-toggle {
  padding: 0.25rem 0.65rem;
  background: var(--bot-canvas, transparent);
  border: 1px solid var(--bot-border, var(--border));
  border-radius: 0.375rem;
}

.editor-toggle :deep(.ant-form-item-row.ant-form-item-row) {
  flex-flow: row wrap;
  gap: 0 0.55rem;
  align-items: center;
  justify-content: space-between;
}

.editor-toggle :deep(.ant-form-item-row > .ant-form-item-label),
.editor-toggle :deep(.ant-form-item-row > .ant-form-item-control) {
  flex: 0 0 auto;
  padding: 0;
}

.editor-token-state,
.editor-variables {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
  align-items: center;
}

.editor-token-state,
.editor-hint {
  margin-block-start: 0.45rem;
}

.editor-hint {
  font-size: 0.8125rem;
  color: var(--bot-muted, var(--muted-foreground));
}

.editor-variables code {
  padding: 0.06em 0.36em;
  background: var(--bot-canvas, transparent);
  border: 1px solid var(--bot-border, var(--border));
  border-radius: 0.2rem;
}
</style>
