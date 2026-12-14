import type { CommerceRecharge, RechargeCurrency } from './commerce-recharges';

import { requestBotApi } from './bot-api-error';

export interface ReviewReceipt {
  amount: string;
  block_number: string;
  block_timestamp: null | string;
  contract_address: string;
  currency: RechargeCurrency;
  event_index: number;
  from_address: string;
  snapshot: string;
  to_address: string;
}

export interface ReviewOptions {
  bot: number;
  historical_lookup: boolean;
  order_number: string;
  receipts: ReviewReceipt[];
  receiving_address: string;
  snapshot: string;
  telegram_bot_id: string;
  telegram_user_id: string;
  tx_id: string;
}

export type ReviewChoice =
  | { decision: 'confirm'; event_index: number; snapshot: string }
  | { decision: 'reject'; snapshot: string };

interface ReviewResult {
  bot: number;
  order_number: string;
  reviewed_at: string;
  status: 'credited' | 'rejected';
}

function reviewPath(orderNumber: string) {
  return `/commerce/recharges/${encodeURIComponent(orderNumber)}/review/`;
}

export function getReviewOptionsApi(
  order: CommerceRecharge,
  signal: AbortSignal,
  index?: number,
) {
  return requestBotApi<ReviewOptions>(reviewPath(order.order_number), {
    params: { bot: order.bot, event_index: index },
    signal,
  });
}

export function submitReviewApi(order: CommerceRecharge, choice: ReviewChoice) {
  return requestBotApi<ReviewResult>(
    reviewPath(order.order_number),
    { data: { bot: order.bot, ...choice, verified: true }, method: 'POST' },
    [
      'bot',
      'decision',
      'event_index',
      'snapshot',
      'verified',
      'non_field_errors',
    ],
  );
}
