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
  runtime_blocking_reason?: null | string;
  runtime_checked_at?: null | string;
  runtime_state?:
    | 'blocked'
    | 'error'
    | 'running'
    | 'stopped'
    | 'stopping'
    | 'unknown'
    | 'waiting';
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
  clone_enabled?: boolean;
  enabled: boolean;
  inline_buttons_visible?: boolean;
  name: string;
  reply_keyboard_visible?: boolean;
  telegram_id: null | number | string;
  token?: string;
  token_env_var?: null | string;
  username: string;
  welcome_enabled?: boolean;
  welcome_message?: string;
}

export type TelegramBotButtonModule =
  | ''
  | 'balance'
  | 'channel_id'
  | 'clone'
  | 'group_id'
  | 'menu'
  | 'notifications'
  | 'orders'
  | 'preset'
  | 'price_888_floor'
  | 'price_888_mine'
  | 'price_888_rate'
  | 'profile'
  | 'recharge'
  | 'shop'
  | 'tron_addresses'
  | 'tron_bark'
  | 'tron_gram'
  | 'tron_monitor'
  | 'tron_price_888'
  | 'tron_resource'
  | 'tron_threshold'
  | 'tron_transfer'
  | 'usdt_price'
  | 'user_id'
  | 'welcome';
export type TelegramBotButtonPlacement = 'inline' | 'keyboard';

export interface ButtonPresetPayload {
  bot: number;
  callback_text: string;
  text: string;
  url: string;
}

export interface ButtonPreset extends ButtonPresetPayload {
  id: number;
}

// 二级项用动作名，三级项用「上级动作.动作名」，提交时保留服务端提供的完整键。
export type TelegramButtonSubmenu = Record<
  string,
  { enabled: boolean; position: number; row: number; text: string }
>;
export type TelegramButtonPresets = Partial<
  Record<TelegramBotButtonModule, TelegramButtonSubmenu>
>;

export interface TelegramBotButton {
  bot: number;
  bot_name: string;
  callback_text?: string;
  created_at: string;
  enabled: boolean;
  id: number;
  module?: TelegramBotButtonModule;
  parent?: null | number;
  readonly parent_text?: string;
  placement?: TelegramBotButtonPlacement;
  position: number;
  preset?: null | number;
  row: number;
  submenu?: TelegramButtonSubmenu;
  submenu_presets?: TelegramButtonSubmenu;
  text: string;
  updated_at: string;
  url: string;
}

export interface TelegramBotButtonPayload {
  bot: number;
  callback_text?: string;
  enabled: boolean;
  module?: TelegramBotButtonModule;
  parent?: null | number;
  placement: TelegramBotButtonPlacement;
  position: number;
  preset?: null | number;
  row: number;
  submenu?: TelegramButtonSubmenu;
  text: string;
  url: string;
}

export interface TelegramBotButtonVersion {
  bot: number;
  expected_updated_at: string;
}

export type TelegramBotListQuery = PaginatedQuery & { enabled?: boolean };
export type TelegramButtonListQuery = TelegramBotListQuery & {
  bot?: number;
  placement?: TelegramBotButtonPlacement;
};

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
  payload: Partial<TelegramBotPayload> & { expected_updated_at?: string },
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
  return requestBotApi<DrfPaginatedResponse<TelegramBotButton>>(
    '/bot-buttons/',
    { params },
  );
}

export function getTelegramButtonPresetsApi() {
  return requestBotApi<TelegramButtonPresets>('/bot-buttons/submenu-presets/');
}

export function getButtonPresetsApi(params: PaginatedQuery & { bot: number }) {
  return requestBotApi<DrfPaginatedResponse<ButtonPreset>>('/button-presets/', {
    params,
  });
}

export function createButtonPresetApi(payload: ButtonPresetPayload) {
  return requestBotApi<ButtonPreset>(
    '/button-presets/',
    { data: payload, method: 'POST' },
    ['non_field_errors', 'bot', 'text', 'callback_text', 'url'],
  );
}

const buttonValidationFields = [
  'non_field_errors',
  'bot',
  'parent',
  'text',
  'callback_text',
  'submenu',
  'url',
  'module',
  'preset',
  'placement',
  'row',
  'position',
  'enabled',
] satisfies ('non_field_errors' | keyof TelegramBotButtonPayload)[];

export function createTelegramBotButtonApi(payload: TelegramBotButtonPayload) {
  return requestBotApi<TelegramBotButton>(
    '/bot-buttons/',
    { data: payload, method: 'POST' },
    buttonValidationFields,
  );
}

export function updateTelegramBotButtonApi(
  id: number,
  payload: Partial<TelegramBotButtonPayload>,
  params: TelegramBotButtonVersion,
) {
  return requestBotApi<TelegramBotButton>(
    `/bot-buttons/${id}/`,
    { data: payload, method: 'PATCH', params },
    buttonValidationFields,
  );
}

export function deleteTelegramBotButtonApi(
  id: number,
  params: TelegramBotButtonVersion,
) {
  return requestBotApi<unknown>(`/bot-buttons/${id}/`, {
    method: 'DELETE',
    params,
  });
}
