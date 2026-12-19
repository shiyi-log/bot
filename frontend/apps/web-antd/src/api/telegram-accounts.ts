import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';

export type TelegramLoginAccountStatus =
  | 'code_sent'
  | 'error'
  | 'logged_in'
  | 'password_required'
  | 'pending'
  | 'session_expired';

export interface TelegramLoginAccount {
  created_at: string;
  first_name: string;
  has_session: boolean;
  id: number;
  label: string;
  last_checked_at: null | string;
  last_error: string;
  last_name: string;
  phone: string;
  status: TelegramLoginAccountStatus;
  telegram_id: null | number | string;
  updated_at: string;
  username: string;
}

export type TelegramLoginAccountPage =
  DrfPaginatedResponse<TelegramLoginAccount>;

export interface TelegramAccountLoginRuntimeStatus {
  credentials_configured: boolean;
  network_enabled: boolean;
  network_version: number;
  ready: boolean;
}

export interface TelegramLoginStartPayload {
  label?: string;
  phone: string;
}

export interface TelegramLoginCodePayload {
  account_id: number;
  code: string;
}

export interface TelegramLoginPasswordPayload {
  account_id: number;
  password: string;
}

export interface TelegramLoginStartResult {
  account: TelegramLoginAccount;
  account_id: number;
  next_step: 'code';
}

export interface TelegramLoginCodeResult {
  account: TelegramLoginAccount;
  account_id: number;
  next_step: 'complete' | 'password';
}

export interface TelegramLoginPasswordResult {
  account: TelegramLoginAccount;
  account_id: number;
  next_step: 'complete';
}

export function getTelegramLoginAccountsApi(params: PaginatedQuery = {}) {
  return requestBotApi<TelegramLoginAccountPage>('/telegram-accounts/', {
    params,
  });
}

export function getTelegramAccountLoginRuntimeStatusApi() {
  return requestBotApi<TelegramAccountLoginRuntimeStatus>(
    '/telegram-accounts/runtime-status/',
  );
}

export function deleteTelegramLoginAccountApi(id: number) {
  return requestBotApi<void>(`/telegram-accounts/${id}/`, { method: 'DELETE' });
}

export function startTelegramLoginApi(payload: TelegramLoginStartPayload) {
  return requestBotApi<TelegramLoginStartResult>(
    '/telegram-accounts/login/start/',
    {
      data: payload,
      method: 'POST',
      timeout: 180_000,
    },
  );
}

export function submitTelegramLoginCodeApi(payload: TelegramLoginCodePayload) {
  return requestBotApi<TelegramLoginCodeResult>(
    '/telegram-accounts/login/code/',
    {
      data: payload,
      method: 'POST',
      timeout: 180_000,
    },
  );
}

export function submitTelegramLoginPasswordApi(
  payload: TelegramLoginPasswordPayload,
) {
  return requestBotApi<TelegramLoginPasswordResult>(
    '/telegram-accounts/login/password/',
    {
      data: payload,
      method: 'POST',
      timeout: 180_000,
    },
  );
}

export function checkTelegramLoginAccountApi(id: number) {
  return requestBotApi<TelegramLoginAccount>(
    `/telegram-accounts/${id}/check/`,
    {
      method: 'POST',
    },
  );
}
