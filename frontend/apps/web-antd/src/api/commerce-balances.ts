import type { CommerceCurrency } from './commerce';
import type { DrfPaginatedResponse } from './pagination';

import { requestBotApi } from './bot-api-error';

export interface BalanceOwner {
  bot: number;
  telegram_bot_id: string;
  telegram_user_id: string;
  user: number;
}

export interface BalanceAdjustment extends BalanceOwner {
  amount: string;
  balance_after: string;
  balance_before: string;
  created_at: string;
  currency: CommerceCurrency;
  operator: string;
  public_id: string;
  reason: string;
}

export interface BalanceChange extends BalanceOwner {
  balance_version: string;
  currency: CommerceCurrency;
  expected_balance: string;
  reason: string;
  request_id: string;
  target_balance: string;
}

const path = '/commerce/balance-adjustments/';

function sameOwner(owner: BalanceOwner, entry: BalanceOwner) {
  return (
    entry.bot === owner.bot &&
    entry.user === owner.user &&
    entry.telegram_bot_id === owner.telegram_bot_id &&
    entry.telegram_user_id === owner.telegram_user_id
  );
}

export async function getBalanceAdjustmentsApi(
  owner: BalanceOwner,
  page: { page: number; page_size: number },
  signal: AbortSignal,
) {
  const { bot, telegram_bot_id, user } = owner;
  const result = await requestBotApi<DrfPaginatedResponse<BalanceAdjustment>>(
    path,
    { params: { ...page, bot, telegram_bot_id, user }, signal },
  );
  if (result.results.some((entry) => !sameOwner(owner, entry))) {
    throw new Error('调账记录与所选账户不符');
  }
  return result;
}

export async function adjustBalanceApi(change: BalanceChange) {
  const result = await requestBotApi<BalanceAdjustment>(
    path,
    { data: change, method: 'POST' },
    ['target_balance', 'reason', 'non_field_errors'],
  );
  if (
    !sameOwner(change, result) ||
    result.currency !== change.currency ||
    !result.public_id
  ) {
    throw new Error('调账结果与请求不符');
  }
  return result;
}
