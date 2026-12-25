import type { Broadcast, BroadcastPreview } from './broadcasts';
import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';

interface PrivateTarget {
  bot: number;
  user: number;
}

interface PrivateDraft extends PrivateTarget {
  text: string;
}

export interface PrivateRecipient {
  first_name: string;
  id: number;
  last_name: string;
  telegram_id: string;
  username: string;
}

export type PrivateMessage = Broadcast & PrivateTarget;
export type PrivateMessagePreview = BroadcastPreview & PrivateTarget;

const path = '/broadcasts/';

export function getPrivateRecipientsApi(
  params: PaginatedQuery & { bot: number },
  signal?: AbortSignal,
) {
  return requestBotApi<DrfPaginatedResponse<PrivateRecipient>>(
    `${path}private-recipients/`,
    { params, signal },
  );
}

export function previewPrivateMessageApi(
  data: PrivateDraft,
  signal?: AbortSignal,
) {
  return requestBotApi<PrivateMessagePreview>(
    `${path}private-preview/`,
    { data, method: 'POST', signal },
    ['bot', 'user', 'text'],
  );
}

export function sendPrivateMessageApi(
  data: PrivateDraft & { confirmation: string },
) {
  return requestBotApi<PrivateMessage>(
    `${path}private-send/`,
    { data, method: 'POST' },
    ['bot', 'user', 'text', 'confirmation'],
  );
}

export function getPrivateMessageHistoryApi(
  params: Pick<PaginatedQuery, 'page' | 'page_size'> & PrivateTarget,
  signal?: AbortSignal,
) {
  return requestBotApi<DrfPaginatedResponse<PrivateMessage>>(
    `${path}private-history/`,
    { params, signal },
  );
}

export function cancelPrivateMessageApi({
  bot,
  request_id,
  user,
}: PrivateMessage) {
  return requestBotApi<PrivateMessage>(`${path}${request_id}/cancel/`, {
    data: { bot, user },
    method: 'POST',
  });
}
