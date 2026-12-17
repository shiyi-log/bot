import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';
import { requestClient } from './request';

export interface TronAddress {
  address: string;
  balance_sun: number;
  usdt_balance_sun: number;
  created_at: string;
  enabled: boolean;
  id: number;
  label: string;
  last_checked_at: null | string;
  last_error: string;
  last_transaction_id: string;
  status: 'error' | 'ok' | 'pending';
  updated_at: string;
}

export interface TronAddressPayload {
  address: string;
  enabled: boolean;
  label: string;
}

export interface TronFreezeBalances {
  sampled_at: string;
  trx_sun?: string;
  usdt_sun?: string;
}

export type TronAlertChange =
  | {
      alert_type: 'usdt_freeze_proposed' | 'usdt_frozen';
      current_value: {
        balances?: TronFreezeBalances;
        contract_address: string;
        multisig_address: string;
        proposal_id: null | string;
        submission_tx_id: null | string;
        target_address: string;
      };
    }
  | {
      alert_type:
        | 'authorization_changed'
        | 'permission_changed'
        | 'resource_changed'
        | 'trc10_transfer';
      current_value: Record<string, unknown>;
    }
  | {
      alert_type:
        | 'usdt_freeze_pending'
        | 'usdt_freeze_sentinel'
        | 'usdt_frozen_sentinel';
      current_value: {
        balances?: TronFreezeBalances;
        expires_at: string;
        message_id?: number;
        observed_at: string;
        target_address: string;
      };
    };

export type TronAlertType = TronAlertChange['alert_type'];

export interface TronSampleTransaction {
  block_number: null | number;
  block_timestamp: null | string;
  tx_id: string;
}

export type TronAlert = TronAlertChange & {
  address: number;
  address_label: string;
  address_value: string;
  block_number: null | number;
  block_timestamp: null | string;
  created_at: string;
  event_index: number;
  id: number;
  previous_sampled_at?: null | string;
  previous_value: Record<string, unknown>;
  sample_transaction?: null | TronSampleTransaction;
  sampled_at?: null | string;
  tx_id: string;
};

export interface TronAlertListQuery extends PaginatedQuery {
  address?: number;
  alert_type?: TronAlertType;
  block_number?: number;
  ordering?: string;
}

export type TronAddressListQuery = PaginatedQuery & { enabled?: boolean };

export function getTronAddressesApi(params: TronAddressListQuery) {
  return requestClient.get<DrfPaginatedResponse<TronAddress>>(
    '/tron/addresses/',
    { params },
  );
}

export function createTronAddressApi(payload: TronAddressPayload) {
  return requestClient.post<TronAddress>('/tron/addresses/', payload);
}

export function updateTronAddressApi(
  id: number,
  payload: Partial<TronAddressPayload>,
) {
  return requestClient.request<TronAddress>(`/tron/addresses/${id}/`, {
    data: payload,
    method: 'PATCH',
  });
}

export function checkTronAddressApi(id: number) {
  return requestBotApi<TronAddress>(`/tron/addresses/${id}/check/`, {
    method: 'POST',
  });
}

export function deleteTronAddressApi(id: number) {
  return requestClient.delete(`/tron/addresses/${id}/`);
}

export function getTronAlertsApi(params: TronAlertListQuery = {}) {
  return requestClient.get<DrfPaginatedResponse<TronAlert>>('/tron/alerts/', {
    params,
  });
}
