import { requestBotApi } from './bot-api-error';

export interface PrivateNoticeChannel {
  channel: 'bark' | 'email' | 'pushplus' | 'webhook';
  enabled: number;
  failed_24h: number;
  pending: number;
  sent_24h: number;
}

export interface PrivateNoticeOverview {
  bark_network_enabled: boolean;
  bark_worker_enabled: boolean;
  channels: PrivateNoticeChannel[];
  connections: number;
  last_delivery_at: null | string;
  network_enabled: boolean;
  subscribers: number;
}

export function getPrivateNoticeOverviewApi(signal?: AbortSignal) {
  return requestBotApi<PrivateNoticeOverview>('/private-notices/overview/', {
    signal,
  });
}
