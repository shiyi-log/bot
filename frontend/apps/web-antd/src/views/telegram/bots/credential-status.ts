import type { TelegramBot } from '../../../api/telegram-bots';

export function tokenStatus(
  configured: boolean,
  source: TelegramBot['credential_source'],
) {
  if (source === 'stored') {
    return configured ? '已保存' : '已保存，当前不可用';
  }
  return configured ? '使用环境变量' : '未配置';
}
