import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';
import { requestClient } from './request';

export interface TelegramUser {
  first_name: string;
  first_seen_at: null | string;
  id: number;
  is_active: boolean;
  is_bot: boolean;
  language_code: string;
  last_name: string;
  last_seen_at: null | string;
  message_count: number;
  telegram_id: number | string;
  username: string;
}

export interface TelegramGroup {
  first_seen_at: null | string;
  group_type: 'channel' | 'group' | 'supergroup' | string;
  id: number;
  is_active: boolean;
  last_seen_at: null | string;
  message_count: number;
  member_count: number;
  telegram_id: number | string;
  title: string;
  username: string;
}

export interface TelegramGroupMember {
  bot: number;
  bot_name: string;
  first_name: string;
  first_spoke_at: string;
  group: number;
  group_telegram_id: number | string;
  group_title: string;
  id: number;
  last_name: string;
  last_spoke_at: string;
  message_count: number;
  telegram_user_id: number | string;
  user: number;
  username: string;
}

export type TelegramMemberListQuery = PaginatedQuery & {
  bot?: number;
  group?: number;
};

export function getTelegramUsersApi(params: PaginatedQuery) {
  return requestClient.get<DrfPaginatedResponse<TelegramUser>>('/users/', {
    params,
  });
}

export function getTelegramGroupsApi(params: PaginatedQuery) {
  return requestClient.get<DrfPaginatedResponse<TelegramGroup>>('/groups/', {
    params,
  });
}

export function getTelegramGroupApi(id: number) {
  return requestBotApi<TelegramGroup>(`/groups/${id}/`);
}

export function getTelegramGroupMembersApi(params: TelegramMemberListQuery) {
  return requestClient.get<DrfPaginatedResponse<TelegramGroupMember>>(
    '/members/',
    { params },
  );
}
