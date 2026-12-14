import { requestClient } from './request';

export interface BotSettings {
  telegram_api_hash_configured: boolean;
  telegram_api_hash_preview: string;
  telegram_api_id: string;
  tron_api_key_configured: boolean;
  tron_api_key_env_var: string;
  tron_api_key_preview: string;
  tron_api_key_previews: string[];
  tron_api_key_source: 'environment' | 'stored' | null;
  tron_api_url: string;
  tron_default_bandwidth_threshold: string;
  tron_default_energy_threshold: string;
  tron_monitor_enabled: boolean;
  tron_poll_interval: number;
  updated_at: null | string;
}

export interface BotSettingsUpdate {
  telegram_api_hash?: string;
  telegram_api_id?: string;
  tron_api_key?: string;
  tron_api_key_append?: string;
  tron_api_key_env_var?: string;
  tron_api_url?: string;
  tron_default_bandwidth_threshold?: string;
  tron_default_energy_threshold?: string;
  tron_monitor_enabled?: boolean;
  tron_poll_interval?: number;
}

export function getBotSettingsApi() {
  return requestClient.get<BotSettings>('/settings/');
}

export function updateBotSettingsApi(payload: BotSettingsUpdate) {
  return requestClient.request<BotSettings>('/settings/', {
    data: payload,
    method: 'PATCH',
  });
}
