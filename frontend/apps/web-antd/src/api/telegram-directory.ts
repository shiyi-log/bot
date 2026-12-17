import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';

interface DirectoryBot {
  id: number;
  name: string;
}

export function getDirectoryBotsApi(params: PaginatedQuery) {
  return requestBotApi<DrfPaginatedResponse<DirectoryBot>>('/bots/', {
    params: { ...params, directory: 1 },
  });
}

export function getDirectoryBotApi(id: number) {
  return requestBotApi<DirectoryBot>(`/bots/${id}/`, {
    params: { directory: 1 },
  });
}

export interface TelegramDirectoryEntry {
  bot: number;
  bot_name: string;
}

export interface TelegramUser extends TelegramDirectoryEntry {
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
  trx_balance?: null | string;
  username: string;
  usdt_balance?: null | string;
}

export interface TelegramGroup extends TelegramDirectoryEntry {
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

export interface TelegramGroupMember extends TelegramDirectoryEntry {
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

type TelegramDirectoryQuery = PaginatedQuery & { bot: number };

export type TelegramMemberListQuery = TelegramDirectoryQuery & {
  group?: number;
};

export function getTelegramUsersApi(params: TelegramDirectoryQuery) {
  return requestBotApi<DrfPaginatedResponse<TelegramUser>>('/users/', {
    params,
  });
}

export function getTelegramGroupsApi(params: TelegramDirectoryQuery) {
  return requestBotApi<DrfPaginatedResponse<TelegramGroup>>('/groups/', {
    params,
  });
}

export function getTelegramGroupApi(id: number, bot: number) {
  return requestBotApi<TelegramGroup>(`/groups/${id}/`, {
    params: { bot },
  });
}

export function getTelegramGroupMembersApi(params: TelegramMemberListQuery) {
  return requestBotApi<DrfPaginatedResponse<TelegramGroupMember>>('/members/', {
    params,
  });
}
