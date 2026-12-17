import type {
  TelegramBot,
  TelegramBotPayload,
} from '../../../api/telegram-bots';

import { reactive, readonly, shallowRef } from 'vue';

import { message } from 'ant-design-vue';

import { botApiErrorMessage } from '../../../api/bot-api-error';
import {
  createTelegramBotApi,
  updateTelegramBotApi,
} from '../../../api/telegram-bots';
import { changedFields } from '../changed-fields';

type BotDraft = Required<
  Omit<
    TelegramBotPayload,
    | 'inline_buttons_visible'
    | 'reply_keyboard_visible'
    | 'token'
    | 'token_env_var'
  >
>;

const newBot: BotDraft = {
  clone_enabled: true,
  enabled: false,
  name: '',
  telegram_id: null,
  username: '',
  welcome_enabled: true,
  welcome_message: '欢迎 {first_name} 加入 {group_title}！',
};

function operationFields(draft: BotDraft) {
  return {
    enabled: draft.enabled,
    name: draft.name.trim(),
    welcome_enabled: draft.welcome_enabled,
    welcome_message: draft.welcome_message.trim(),
  };
}

function managementFields(draft: BotDraft) {
  return {
    clone_enabled: draft.clone_enabled,
    telegram_id: String(draft.telegram_id ?? '').trim() || null,
    username: draft.username.trim().replace(/^@/, ''),
  };
}

export function useBotEditor(
  onSaved: () => Promise<void>,
  canManage: () => boolean = () => true,
  moduleEnabled: (key: string) => boolean = () => true,
) {
  const editingBot = shallowRef<TelegramBot>();
  const form = reactive<BotDraft>({ ...newBot });
  const tokenInput = shallowRef('');
  const clearStoredToken = shallowRef(false);
  const modalOpen = shallowRef(false);
  const saveError = shallowRef('');
  const saving = shallowRef(false);

  // 模块可能在弹窗打开后关闭，保存时再次过滤，保留服务端原配置。
  function omitDisabledFields(payload: Partial<TelegramBotPayload>) {
    if (!moduleEnabled('clone')) delete payload.clone_enabled;
    if (!moduleEnabled('welcome')) {
      delete payload.welcome_enabled;
      delete payload.welcome_message;
    }
  }

  function resetTokenForm() {
    tokenInput.value = '';
    clearStoredToken.value = false;
  }

  function openEditor(bot?: TelegramBot) {
    if (saving.value || (!bot && !canManage())) {
      return;
    }
    resetTokenForm();
    saveError.value = '';
    editingBot.value = bot && { ...bot };
    const draft: BotDraft = bot
      ? {
          clone_enabled: bot.clone_enabled,
          enabled: bot.enabled,
          name: bot.name,
          telegram_id:
            bot.telegram_id === null ? null : String(bot.telegram_id),
          username: bot.username,
          welcome_enabled: bot.welcome_enabled,
          welcome_message: bot.welcome_message,
        }
      : newBot;
    Object.assign(form, draft);
    modalOpen.value = true;
  }

  function closeEditor() {
    if (!saving.value) {
      modalOpen.value = false;
      resetTokenForm();
    }
  }

  async function saveBot(validate: () => Promise<unknown>) {
    if (saving.value || !modalOpen.value) {
      return;
    }
    saving.value = true;
    saveError.value = '';
    try {
      await validate();
    } catch {
      // 表单已指出校验失败的字段。
      saving.value = false;
      return;
    }

    const target = editingBot.value;
    const manage = canManage();
    const token = tokenInput.value.trim();
    const credential =
      token || clearStoredToken.value
        ? { token: clearStoredToken.value ? '' : token }
        : {};

    try {
      if (target) {
        const changes = {
          ...changedFields(operationFields(target), operationFields(form)),
          ...(manage && {
            ...changedFields(managementFields(target), managementFields(form)),
            ...credential,
          }),
        };
        omitDisabledFields(changes);
        if (Object.keys(changes).length) {
          await updateTelegramBotApi(target.id, changes);
          message.success('机器人已更新');
        }
      } else if (manage) {
        const payload: TelegramBotPayload = {
          ...operationFields(form),
          ...managementFields(form),
          ...credential,
        };
        omitDisabledFields(payload);
        await createTelegramBotApi(payload);
        message.success('机器人已创建');
      } else {
        return;
      }
    } catch (error) {
      saveError.value = botApiErrorMessage(error, '保存机器人失败，请重试');
      return;
    } finally {
      saving.value = false;
    }
    closeEditor();
    await onSaved();
  }

  return {
    clearStoredToken,
    closeEditor,
    editingBot: readonly(editingBot),
    form,
    modalOpen: readonly(modalOpen),
    openEditor,
    saveBot,
    saveError: readonly(saveError),
    saving: readonly(saving),
    tokenInput,
  };
}
