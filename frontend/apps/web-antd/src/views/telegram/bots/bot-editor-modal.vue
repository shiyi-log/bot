<script setup lang="ts">
import type { FormInstance } from 'ant-design-vue';

import type { TelegramBot } from '#/api/telegram-bots';

import { computed, useId, useTemplateRef, watch } from 'vue';

import {
  Alert,
  Button,
  Checkbox,
  Form,
  FormItem,
  Input,
  Modal,
  Switch,
  Tag,
} from 'ant-design-vue';

import { useAuthStore } from '#/store';

import RechargeAddressSettings from '../commerce/recharge-address-settings.vue';
import { tokenStatus } from './credential-status';
import PrivateSupportModal from './private-support-modal.vue';
import { useBotEditor } from './use-bot-editor';

const { canManage, canStart, onSaved } = defineProps<{
  canManage: boolean;
  canStart: boolean;
  onSaved: () => Promise<void>;
}>();

const welcomeVariables = [
  {
    description: '用户的 Telegram 名。缺失时依次使用用户名、用户 ID。',
    placeholder: '{first_name}',
  },
  {
    description: '用户的 Telegram 姓。未设置时留空。',
    placeholder: '{last_name}',
  },
  {
    description: '用户的 Telegram 用户名（不带 @）。未设置时留空。',
    placeholder: '{username}',
  },
  {
    description: '用户的 Telegram 数字 ID。',
    placeholder: '{user_id}',
  },
  {
    description: '当前群组的名称。私聊时留空。',
    placeholder: '{group_title}',
  },
  {
    description: '当前聊天的 Telegram ID。群聊时是群组 ID，私聊时是私聊 ID。',
    placeholder: '{group_id}',
  },
];

const auth = useAuthStore();
const {
  changingToken,
  clearStoredToken,
  closeEditor,
  editingBot,
  form,
  modalOpen,
  needsReload,
  openEditor,
  saveBot,
  saveError,
  saving,
  tokenInput,
} = useBotEditor(
  onSaved,
  () => canManage,
  auth.moduleEnabled,
  () => canStart,
);
const formRef = useTemplateRef<FormInstance>('formRef');
const supportModal = useTemplateRef('supportModal');
const canOpenSupport = computed(
  () => auth.can('support.manage') && auth.moduleEnabled('support'),
);
const canOpenRecharge = computed(
  () => auth.can('commerce.orders') && auth.moduleEnabled('recharge'),
);
// 子设置始终针对已保存的身份，父表单的未保存改动不参与提交。
const rechargeTarget = computed(() => {
  const bot = editingBot.value;
  if (!bot) return;
  return {
    id: bot.id,
    name: bot.name,
    telegram_bot_id: bot.telegram_id === null ? null : String(bot.telegram_id),
  };
});
const fieldId = useId();
const modalTitle = computed(() =>
  editingBot.value ? '编辑机器人' : '新增机器人',
);

watch(
  () => canManage,
  (allowed) => {
    if (!allowed) {
      tokenInput.value = '';
      clearStoredToken.value = false;
      if (!editingBot.value) closeEditor();
    }
  },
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
    :ok-button-props="{ disabled: needsReload }"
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
    <div
      v-if="modalOpen && editingBot && (canOpenSupport || canOpenRecharge)"
      class="editor-settings"
    >
      <strong class="break-all">{{ editingBot.name }}</strong>
      <div class="management-toolbar-actions">
        <Button
          v-if="canOpenSupport"
          :disabled="saving"
          @click="supportModal?.open(editingBot)"
        >
          客服设置
        </Button>
        <RechargeAddressSettings
          v-if="canOpenRecharge && rechargeTarget"
          :key="editingBot.id"
          :bot="rechargeTarget"
          :disabled="saving"
          in-editor
        />
      </div>
    </div>
    <Form
      ref="formRef"
      :disabled="saving || needsReload"
      :model="form"
      layout="vertical"
    >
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
        <div v-if="canManage" class="editor-identity">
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
        <legend class="editor-section-title">
          {{ canManage ? '令牌与权限' : '运行配置' }}
        </legend>
        <FormItem
          v-if="canManage"
          :html-for="`${fieldId}-token`"
          label="机器人令牌"
        >
          <Input.Password
            :id="`${fieldId}-token`"
            v-model:value="tokenInput"
            :disabled="saving || needsReload || clearStoredToken"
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
            清除后仍可能使用旧环境变量中的令牌。请核对列表中的令牌来源，再决定是否启动。
          </p>
          <p v-if="changingToken || !editingBot" class="editor-hint">
            保存令牌变更会同时保存停止配置。在途请求可能先完成。请核对令牌来源，再从列表单独启动并查看身份校验与实际轮询结果。
          </p>
        </FormItem>
        <p v-if="editingBot" class="editor-hint">
          当前配置版本
          {{ editingBot.updated_at }}。保存时会检查是否已有其他修改。
        </p>
        <p v-if="editingBot && !canStart" class="editor-hint">
          列表刷新失败，请先刷新核对配置后再启动。仍可保存停止配置。
        </p>
        <div class="editor-toggle-panel">
          <FormItem
            v-if="editingBot"
            class="editor-toggle"
            label="启动配置"
            name="enabled"
          >
            <Switch
              :checked="!changingToken && form.enabled"
              :disabled="
                saving ||
                needsReload ||
                changingToken ||
                (!canStart && !form.enabled)
              "
              aria-label="启动配置"
              @update:checked="form.enabled = !!$event"
            />
          </FormItem>
          <FormItem
            v-if="canManage && auth.moduleEnabled('clone')"
            class="editor-toggle"
            label="允许克隆"
            name="clone_enabled"
          >
            <Switch
              v-model:checked="form.clone_enabled"
              aria-label="允许克隆"
            />
          </FormItem>
        </div>
      </fieldset>

      <fieldset v-if="auth.moduleEnabled('welcome')" class="editor-section">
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
            :disabled="saving || needsReload || !form.welcome_enabled"
            :maxlength="2000"
            placeholder="欢迎 {first_name} 加入 {group_title}！"
            show-count
          />
        </FormItem>
        <div class="editor-variables">
          <strong class="editor-variables-title">可用变量</strong>
          <p :id="`${fieldId}-variables`" class="editor-hint">
            在消息中填入带英文花括号的变量，机器人发送时会自动替换。
          </p>
          <dl class="editor-variables-list">
            <div
              v-for="variable in welcomeVariables"
              :key="variable.placeholder"
            >
              <dt>
                <code>{{ variable.placeholder }}</code>
              </dt>
              <dd class="editor-variable-description">
                {{ variable.description }}
              </dd>
            </div>
          </dl>
          <p class="editor-hint">
            群聊中填写
            <code>欢迎{first_name}加入{group_title}！</code>
            ，可以显示为「欢迎小明加入读书群！」。
          </p>
        </div>
      </fieldset>
    </Form>
  </Modal>
  <PrivateSupportModal
    v-if="modalOpen && editingBot && canOpenSupport"
    :key="editingBot.id"
    ref="supportModal"
  />
</template>

<style scoped>
.editor-settings {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: center;
  justify-content: space-between;
  padding: 0.75rem 1rem;
  margin-block-end: 1rem;
  background: var(--bot-canvas, transparent);
  border-radius: 0.5rem;
}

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

.editor-token-state {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem;
  align-items: center;
  margin-block-start: 0.45rem;
}

.editor-hint {
  margin-block-start: 0.45rem;
  font-size: 0.8125rem;
  color: var(--bot-muted, var(--muted-foreground));
}

.editor-variables-title {
  font-size: 0.8125rem;
  color: var(--bot-ink, inherit);
}

.editor-variables .editor-hint {
  margin: 0.3rem 0 0;
}

.editor-variables-list {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 15rem), 1fr));
  gap: 0.65rem 1rem;
  margin: 0.65rem 0;
}

.editor-variable-description {
  margin: 0.25rem 0 0;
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
