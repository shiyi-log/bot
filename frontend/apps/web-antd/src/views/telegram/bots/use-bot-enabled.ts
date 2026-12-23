import type { TelegramBot } from '../../../api/telegram-bots';

import { reactive, readonly } from 'vue';

import { message } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '../../../api/bot-api-error';
import { updateTelegramBotApi } from '../../../api/telegram-bots';
import { validBotVersion } from './bot-version';

export function useBotEnabled(
  onUpdated: (bot: TelegramBot) => Promise<void>,
  reload?: () => Promise<void>,
) {
  const updatingEnabledIds = reactive(new Set<number>());

  async function reconcile() {
    try {
      await reload?.();
    } catch {
      message.warning('列表刷新失败，请手动刷新核对');
    }
  }

  async function toggleBotEnabled(bot: TelegramBot) {
    if (updatingEnabledIds.has(bot.id)) {
      return;
    }
    if (!validBotVersion(bot.updated_at)) {
      message.warning('无法核对机器人配置版本，未发送启停请求，请刷新重试');
      await reconcile();
      return;
    }
    const enabled = !bot.enabled;
    if (enabled && !bot.credential_configured) {
      message.warning('请先由管理员在「编辑」中配置可用的机器人令牌');
      return;
    }

    updatingEnabledIds.add(bot.id);
    try {
      const updated = await updateTelegramBotApi(bot.id, {
        enabled,
        expected_updated_at: bot.updated_at,
      });
      if (
        updated?.id !== bot.id ||
        updated.enabled !== enabled ||
        !validBotVersion(updated.updated_at, bot.updated_at)
      ) {
        message.warning('启停回执不一致，请刷新核对配置后再操作');
        await reconcile();
        return;
      }
      message.success(
        enabled
          ? '启动配置已保存，请核对本机轮询状态'
          : '停止配置已保存，在途请求可能仍在结束中',
      );
      try {
        await onUpdated(updated);
      } catch {
        message.warning('配置已保存，列表刷新失败，请手动刷新核对');
      }
    } catch (error) {
      if (error instanceof BotApiError && error.status && error.status < 500) {
        message.error(
          botApiErrorMessage(error, '启停请求被拒绝，请刷新并检查操作权限'),
        );
      } else {
        message.warning('启停保存结果未知，请刷新核对配置后再操作');
      }
      await reconcile();
    } finally {
      updatingEnabledIds.delete(bot.id);
    }
  }

  return { toggleBotEnabled, updatingEnabledIds: readonly(updatingEnabledIds) };
}
