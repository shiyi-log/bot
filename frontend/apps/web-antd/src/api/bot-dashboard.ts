import { requestBotApi } from './bot-api-error';

export interface BotDashboardSummary {
  active_tron_addresses: number;
  bot_enabled: boolean;
  generated_at: string;
  telegram_bots: number;
  telegram_groups: number;
  telegram_users: number;
  total_balance_sun: number;
  tron_errors: number;
  tron_monitor_enabled: boolean;
}

export function getBotDashboardSummaryApi() {
  return requestBotApi<BotDashboardSummary>('/dashboard/summary/');
}
