import type { TelegramBot } from '../../../api/telegram-bots';

import { reactive, readonly } from 'vue';

import { message } from 'ant-design-vue';

import { botApiErrorMessage } from '../../../api/bot-api-error';
import { updateTelegramBotApi } from '../../../api/telegram-bots';

export function useBotEnabled(onUpdated: (bot: TelegramBot) => Promise<void>) {
  const updatingEnabledIds = reactive(new Set<number>());

  async function toggleBotEnabled(bot: TelegramBot) {
    if (updatingEnabledIds.has(bot.id)) {
      return;
    }
    const enabled = !bot.enabled;
    if (enabled && !bot.credential_configured) {
      message.warning('请先在「编辑」中配置可用的机器人令牌');
      return;
    }

    updatingEnabledIds.add(bot.id);
    try {
      const updated = await updateTelegramBotApi(bot.id, { enabled });
      message.success(updated.enabled ? '启动配置已保存' : '停止配置已保存');
      await onUpdated(updated);
    } catch (error) {
      message.error(botApiErrorMessage(error, '保存机器人启停配置失败'));
    } finally {
      updatingEnabledIds.delete(bot.id);
    }
  }

  return { toggleBotEnabled, updatingEnabledIds: readonly(updatingEnabledIds) };
}
