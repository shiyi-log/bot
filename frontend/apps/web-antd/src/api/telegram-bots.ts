import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';
import { requestClient } from './request';

export interface TelegramBot {
  button_count: number;
  clone_count: number;
  clone_enabled: boolean;
  cloned_from: null | number;
  created_at: string;
  credential_configured: boolean;
  credential_source: 'environment' | 'stored' | null;
  enabled: boolean;
  id: number;
  inline_buttons_visible: boolean;
  name: string;
  reply_keyboard_visible: boolean;
  telegram_id: null | number | string;
  telegram_name?: null | string;
  token_env_var: null | string;
  updated_at: string;
  username: string;
  welcome_enabled: boolean;
  welcome_message: string;
}

export interface TelegramBotClonePayload {
  billing_plan?: string;
  name?: string;
  token_env_var?: string;
}

export interface TelegramBotCloneResult extends TelegramBot {
  billing: {
    message: string;
    plan: string;
    provider: string;
    status: 'reserved';
  };
}

export interface TelegramBotPayload {
  clone_enabled: boolean;
  enabled: boolean;
  inline_buttons_visible?: boolean;
  name: string;
  reply_keyboard_visible?: boolean;
  telegram_id: null | number | string;
  token?: string;
  token_env_var?: null | string;
  username: string;
  welcome_enabled: boolean;
  welcome_message: string;
}

export type TelegramBotButtonModule =
  | ''
  | 'clone'
  | 'profile'
  | 'shop'
  | 'tron_monitor'
  | 'welcome';
export type TelegramBotButtonPlacement = 'inline' | 'keyboard';

export interface TelegramBotButton {
  bot: number;
  bot_name: string;
  created_at: string;
  enabled: boolean;
  id: number;
  module?: TelegramBotButtonModule;
  placement?: TelegramBotButtonPlacement;
  position: number;
  row: number;
  text: string;
  updated_at: string;
  url: string;
}

export interface TelegramBotButtonPayload {
  bot: number;
  enabled: boolean;
  module?: TelegramBotButtonModule;
  placement: TelegramBotButtonPlacement;
  position: number;
  row: number;
  text: string;
  url: string;
}

export type TelegramBotListQuery = PaginatedQuery & { enabled?: boolean };
export type TelegramButtonListQuery = TelegramBotListQuery & { bot?: number };

export function getTelegramBotsApi(
  params: TelegramBotListQuery = {},
  {
    pageHandlesError = false,
    signal,
  }: { pageHandlesError?: boolean; signal?: AbortSignal } = {},
) {
  return requestBotApi<DrfPaginatedResponse<TelegramBot>>('/bots/', {
    pageHandlesError,
    params,
    signal,
  });
}

export function getTelegramBotApi(id: number) {
  return requestBotApi<TelegramBot>(`/bots/${id}/`);
}

export function createTelegramBotApi(payload: TelegramBotPayload) {
  return requestBotApi<TelegramBot>('/bots/', {
    data: payload,
    method: 'POST',
  });
}

export function updateTelegramBotApi(
  id: number,
  payload: Partial<TelegramBotPayload>,
) {
  return requestBotApi<TelegramBot>(`/bots/${id}/`, {
    data: payload,
    method: 'PATCH',
  });
}

export function cloneTelegramBotApi(
  id: number,
  payload: TelegramBotClonePayload = {},
) {
  return requestClient.post<TelegramBotCloneResult>(
    `/bots/${id}/clone/`,
    payload,
  );
}

export function deleteTelegramBotApi(id: number) {
  return requestClient.delete(`/bots/${id}/`);
}

export function getTelegramBotButtonsApi(params: TelegramButtonListQuery = {}) {
  return requestClient.get<DrfPaginatedResponse<TelegramBotButton>>(
    '/bot-buttons/',
    { params },
  );
}

const buttonFormRequestOptions = {
  pageHandlesError: true,
  responseReturn: 'data',
} as const;

export function createTelegramBotButtonApi(payload: TelegramBotButtonPayload) {
  return requestClient.post<TelegramBotButton>(
    '/bot-buttons/',
    payload,
    buttonFormRequestOptions,
  );
}

export function updateTelegramBotButtonApi(
  id: number,
  payload: Partial<TelegramBotButtonPayload>,
  params?: { bot: number },
) {
  return requestClient.request<TelegramBotButton>(`/bot-buttons/${id}/`, {
    ...buttonFormRequestOptions,
    data: payload,
    method: 'PATCH',
    params,
  });
}

export function deleteTelegramBotButtonApi(id: number) {
  return requestClient.delete(`/bot-buttons/${id}/`);
}
