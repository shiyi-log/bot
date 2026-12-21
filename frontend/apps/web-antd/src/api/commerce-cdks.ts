import type { CommerceCurrency } from './commerce';
import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';

export type CommerceCdkKind = 'product' | 'recharge';
export type CommerceCdkStatus = 'active' | 'expired' | 'redeemed' | 'revoked';

export interface CommerceCdkSettings {
  bot: number;
  recharge_enabled: boolean;
  // 旧服务未返回身份，不能把这种情况视为当前机器人已解绑。
  telegram_bot_id?: null | string;
}

export interface CommerceCdkCode {
  amount: null | string;
  batch: number;
  bot: number;
  code_suffix: string;
  created_at: string;
  currency: CommerceCurrency | null;
  expires_at: null | string;
  id: string;
  kind: CommerceCdkKind;
  product: null | number;
  product_name: null | string;
  redeemed_at: null | string;
  revoked_at: null | string;
  status: CommerceCdkStatus;
  telegram_bot_id: string;
}

export interface CommerceCdkGenerationResult {
  batch: number;
  codes: string[];
  count: number;
  expires_at: null | string;
  kind: CommerceCdkKind;
}

export interface ProductCdkGeneration {
  bot: number;
  count: number;
  expires_at?: string;
  product: number;
  request_id: string;
  telegram_bot_id: string;
}

export interface RechargeCdkGeneration {
  amount: string;
  bot: number;
  count: number;
  currency: CommerceCurrency;
  expires_at?: string;
  request_id: string;
  telegram_bot_id: string;
}

const cdksPath = '/commerce/cdks/';
const settingsPath = '/commerce/cdk-bots/';
const cdkValidationFields = [
  'amount',
  'bot',
  'count',
  'currency',
  'expires_at',
  'product',
  'request_id',
  'telegram_bot_id',
  'non_field_errors',
];

export function getCommerceCdkSettingsApi(bot: number, signal?: AbortSignal) {
  return requestBotApi<CommerceCdkSettings>(
    `${settingsPath}${bot}/settings/`,
    { signal },
    ['recharge_enabled', 'non_field_errors'],
  );
}

export function saveCommerceCdkSettingsApi(
  bot: number,
  recharge_enabled: boolean,
  telegram_bot_id: string,
) {
  return requestBotApi<CommerceCdkSettings>(
    `${settingsPath}${bot}/settings/`,
    { data: { recharge_enabled, telegram_bot_id }, method: 'PUT' },
    ['recharge_enabled', 'telegram_bot_id', 'non_field_errors'],
  );
}

export function getCommerceCdksApi(
  params: PaginatedQuery & {
    bot: number;
    kind: CommerceCdkKind;
    product?: number;
    request_id?: string;
    status?: CommerceCdkStatus;
  },
  signal?: AbortSignal,
) {
  return requestBotApi<DrfPaginatedResponse<CommerceCdkCode>>(
    cdksPath,
    { params, signal },
    ['bot', 'kind', 'product', 'request_id', 'status', 'non_field_errors'],
  );
}

export function generateProductCdksApi(data: ProductCdkGeneration) {
  return requestBotApi<CommerceCdkGenerationResult>(
    `${cdksPath}generate-product/`,
    { data, method: 'POST' },
    cdkValidationFields,
  );
}

export function generateRechargeCdksApi(data: RechargeCdkGeneration) {
  return requestBotApi<CommerceCdkGenerationResult>(
    `${cdksPath}generate-recharge/`,
    { data, method: 'POST' },
    cdkValidationFields,
  );
}

export function revokeCommerceCdkApi(id: string, bot: number) {
  return requestBotApi<CommerceCdkCode>(
    `${cdksPath}${encodeURIComponent(id)}/revoke/`,
    { data: { bot }, method: 'POST' },
    ['bot', 'non_field_errors'],
  );
}
