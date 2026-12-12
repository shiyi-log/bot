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

type BotDraft = Omit<TelegramBotPayload, 'token' | 'token_env_var'>;

const newBot: BotDraft = {
  clone_enabled: true,
  enabled: false,
  name: '',
  telegram_id: null,
  username: '',
  welcome_enabled: true,
  welcome_message: '欢迎 {first_name} 加入 {group_title}！',
};

export function useBotEditor(
  onSaved: () => Promise<void>,
  canManage: () => boolean = () => true,
) {
  const editingBot = shallowRef<TelegramBot>();
  const form = reactive<BotDraft>({ ...newBot });
  const tokenInput = shallowRef('');
  const clearStoredToken = shallowRef(false);
  const modalOpen = shallowRef(false);
  const saveError = shallowRef('');
  const saving = shallowRef(false);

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
    editingBot.value = bot;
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
      // The form already identifies the invalid fields.
      saving.value = false;
      return;
    }

    const target = editingBot.value;
    const manage = canManage();
    const telegramId = String(form.telegram_id ?? '').trim();
    const token = tokenInput.value.trim();
    const operation = {
      name: form.name.trim(),
      welcome_enabled: form.welcome_enabled,
      welcome_message: form.welcome_message.trim(),
    };
    const username = form.username.trim().replace(/^@/, '');
    const management = {
      clone_enabled: form.clone_enabled,
      ...(token || clearStoredToken.value
        ? { token: clearStoredToken.value ? '' : token }
        : {}),
    };

    try {
      if (target) {
        await updateTelegramBotApi(target.id, {
          ...operation,
          ...(form.enabled !== target.enabled && { enabled: form.enabled }),
          ...(manage && {
            ...management,
            ...(telegramId !== String(target.telegram_id ?? '') && {
              telegram_id: telegramId || null,
            }),
            ...(username !== target.username.trim().replace(/^@/, '') && {
              username,
            }),
          }),
        });
      } else if (manage) {
        await createTelegramBotApi({
          ...operation,
          ...management,
          enabled: form.enabled,
          telegram_id: telegramId || null,
          username,
        });
      } else {
        return;
      }
    } catch (error) {
      saveError.value = botApiErrorMessage(error, '保存机器人失败，请重试');
      return;
    } finally {
      saving.value = false;
    }
    message.success(target ? '机器人已更新' : '机器人已创建');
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
