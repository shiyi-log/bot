import type {
  CommerceCurrency,
  CommerceLedgerEntry,
  CommercePage,
  CommerceQuery,
  OrderHandlingState,
} from './commerce';
import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';

export type RechargeStatus = 'credited' | 'expired' | 'pending' | 'rejected';
export type RechargeCurrency = CommerceCurrency;
export type RechargeMode = 'automatic' | 'legacy';
export type RechargeNoticeFilter =
  | 'none'
  | 'retrying'
  | RechargeNotice['status'];

export interface RechargeBot {
  id: number;
  name: string;
  telegram_bot_id: null | string;
}

export interface RechargeNotice {
  attempts: number;
  balance: string;
  last_error: string;
  next_attempt_at: null | string;
  sent_at: null | string;
  status: 'pending' | 'sending' | 'sent';
}

export interface CommerceRecharge extends Partial<OrderHandlingState> {
  amount: null | string;
  block_number: null | string;
  block_timestamp: null | string;
  bot: number;
  bot_name: string;
  created_at: string;
  credited_at: null | string;
  currency: '' | RechargeCurrency;
  display_status: string;
  event_index: null | number;
  expected_amount: null | string;
  expires_at: null | string;
  is_automatic: boolean;
  ledger?: CommerceLedgerEntry | null;
  notification: null | RechargeNotice;
  order_number: string;
  receiving_address: string;
  requested_amount: null | string;
  reviewed_at: null | string;
  status: RechargeStatus;
  telegram_bot_id: string;
  telegram_user_id: string;
  tx_id: null | string;
}

const rechargesPath = '/commerce/recharges/';

export function getRechargesApi(
  params: CommerceQuery & {
    bot?: number;
    mode?: RechargeMode;
    notification_status?: RechargeNoticeFilter;
    status?: RechargeStatus;
  },
  signal?: AbortSignal,
) {
  return requestBotApi<CommercePage<CommerceRecharge>>(
    rechargesPath,
    { params, signal },
    [
      'bot',
      'currency',
      'search',
      'status',
      'created_from',
      'created_to',
      'mode',
      'notification_status',
      'non_field_errors',
    ],
  );
}

export function getRechargeApi(
  target: Pick<CommerceRecharge, 'bot' | 'order_number'>,
  signal?: AbortSignal,
) {
  return requestBotApi<CommerceRecharge>(
    `${rechargesPath}${encodeURIComponent(target.order_number)}/`,
    { params: { bot: target.bot }, signal },
  );
}

export interface RechargeAddress {
  address: string;
  bot: number;
  enabled: boolean;
  telegram_bot_id: null | string;
}

const botsPath = '/commerce/recharge-bots/';

export function getRechargeBotsApi(params: PaginatedQuery & { id?: number }) {
  return requestBotApi<DrfPaginatedResponse<RechargeBot>>(botsPath, { params });
}

export function getRechargeAddressApi(bot: number, signal?: AbortSignal) {
  return requestBotApi<RechargeAddress>(`${botsPath}${bot}/address/`, {
    signal,
  });
}

export function saveRechargeAddressApi(
  current: RechargeAddress,
  next: Pick<RechargeAddress, 'address' | 'enabled'>,
) {
  return requestBotApi<RechargeAddress>(
    `${botsPath}${current.bot}/address/`,
    {
      data: {
        address: next.address,
        enabled: next.enabled,
        previous_address: current.address,
        previous_enabled: current.enabled,
        telegram_bot_id: current.telegram_bot_id,
      },
      method: 'PUT',
    },
    [
      'address',
      'enabled',
      'telegram_bot_id',
      'previous_address',
      'previous_enabled',
      'non_field_errors',
    ],
  );
}
