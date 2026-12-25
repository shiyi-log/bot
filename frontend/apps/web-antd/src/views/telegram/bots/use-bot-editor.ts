import type {
  TelegramBot,
  TelegramBotPayload,
} from '../../../api/telegram-bots';

import { computed, reactive, readonly, shallowRef } from 'vue';

import { message } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '../../../api/bot-api-error';
import {
  createTelegramBotApi,
  updateTelegramBotApi,
} from '../../../api/telegram-bots';
import { changedFields } from '../changed-fields';
import { validBotVersion } from './bot-version';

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

function decimalTelegramId(value: BotDraft['telegram_id']) {
  const id = String(value ?? '').trim();
  // 与服务端整数回执对齐，保留 64 位精度，其他输入仍交给服务端校验。
  if (!/^[+-]?\d+$/u.test(id)) return id || null;
  const digits = id.replace(/^[+-]?0*/u, '');
  if (!digits) return '0';
  return id.startsWith('-') ? `-${digits}` : digits;
}

function managementFields(draft: BotDraft) {
  return {
    clone_enabled: draft.clone_enabled,
    telegram_id: decimalTelegramId(draft.telegram_id),
    username: draft.username.trim().replace(/^@/, ''),
  };
}

function matchesSave(
  saved: TelegramBot,
  fields: Partial<TelegramBotPayload>,
  target?: TelegramBot,
) {
  if (
    !Number.isSafeInteger(saved?.id) ||
    saved.id <= 0 ||
    (target && saved.id !== target.id)
  )
    return false;
  if (!validBotVersion(saved.updated_at, target?.updated_at)) return false;
  const { token, ...changes } = fields;
  if (token !== undefined) {
    if (token) {
      if (
        saved.credential_source !== 'stored' ||
        saved.credential_configured !== true
      )
        return false;
    } else if (
      !(
        saved.credential_source === null &&
        saved.credential_configured === false
      ) &&
      !(
        saved.credential_source === 'environment' &&
        saved.credential_configured === true
      )
    )
      return false;
  }
  const current = { ...operationFields(saved), ...managementFields(saved) };
  return Object.entries(changes).every(
    ([key, value]) => current[key as keyof typeof current] === value,
  );
}

export function useBotEditor(
  onSaved: () => Promise<void>,
  canManage: () => boolean = () => true,
  moduleEnabled: (key: string) => boolean = () => true,
  canStart: () => boolean = () => true,
) {
  const editingBot = shallowRef<TelegramBot>();
  const form = reactive<BotDraft>({ ...newBot });
  const tokenInput = shallowRef('');
  const clearStoredToken = shallowRef(false);
  const changingToken = computed(
    () => canManage() && (clearStoredToken.value || !!tokenInput.value.trim()),
  );
  const modalOpen = shallowRef(false);
  const saveError = shallowRef('');
  const needsReload = shallowRef(false);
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
    needsReload.value = false;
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

  function requireReload(detail: string) {
    resetTokenForm();
    needsReload.value = true;
    saveError.value = `${detail} 请关闭弹窗，刷新列表核对后再操作。`;
  }

  async function saveBot(validate: () => Promise<unknown>) {
    if (saving.value || !modalOpen.value || needsReload.value) {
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
      changingToken.value && manage
        ? { enabled: false, token: clearStoredToken.value ? '' : token }
        : {};

    try {
      if (target && form.enabled && !target.enabled && !changingToken.value) {
        if (!canStart()) {
          saveError.value = '列表刷新失败，请先核对最新配置再启动。';
          return;
        }
        if (!target.credential_configured) {
          saveError.value = '请先由管理员保存可用令牌，再从列表启动。';
          return;
        }
      }
      if (target) {
        if (!validBotVersion(target.updated_at)) {
          requireReload('无法核对机器人配置版本，本次编辑未提交。');
          return;
        }
        const changes = {
          ...changedFields(operationFields(target), operationFields(form)),
          ...(manage && {
            ...changedFields(managementFields(target), managementFields(form)),
            ...credential,
          }),
        };
        omitDisabledFields(changes);
        if (Object.keys(changes).length > 0) {
          const saved = await updateTelegramBotApi(target.id, {
            ...changes,
            expected_updated_at: target.updated_at,
          });
          if (!matchesSave(saved, changes, target)) {
            requireReload('保存回执与本次修改不一致。');
            return;
          }
          message.success(
            'token' in credential
              ? '令牌变更和停止配置已保存，如需运行请单独启动'
              : '配置已保存，请在列表核对实际轮询状态',
          );
        }
      } else if (manage) {
        const payload: TelegramBotPayload = {
          ...operationFields(form),
          ...managementFields(form),
          ...credential,
          enabled: false,
        };
        omitDisabledFields(payload);
        const created = await createTelegramBotApi(payload);
        if (!matchesSave(created, payload)) {
          requireReload('未能核对创建结果，请勿重复创建。');
          return;
        }
        message.success('机器人已创建，请核对配置后单独启动');
      } else {
        return;
      }
    } catch (error) {
      if (
        !(error instanceof BotApiError) ||
        !error.status ||
        error.status >= 500
      ) {
        requireReload('保存结果未知，请勿重复提交。');
      } else if (error.status === 409) {
        requireReload('机器人配置已变更，本次编辑未保存。');
      } else {
        saveError.value = changingToken.value
          ? '保存被拒绝，请检查令牌格式和管理权限。'
          : botApiErrorMessage(error, '保存被拒绝，请核对填写内容和操作权限。');
      }
      return;
    } finally {
      saving.value = false;
    }
    closeEditor();
    try {
      await onSaved();
    } catch {
      message.warning('列表刷新失败，请手动刷新核对，勿重复提交');
    }
  }

  return {
    changingToken,
    clearStoredToken,
    closeEditor,
    editingBot: readonly(editingBot),
    form,
    modalOpen: readonly(modalOpen),
    needsReload: readonly(needsReload),
    openEditor,
    saveBot,
    saveError: readonly(saveError),
    saving: readonly(saving),
    tokenInput,
  };
}
