import type {
  CommerceCurrency,
  CommerceLedgerEntry,
  CommercePage,
  CommerceQuery,
  OrderHandlingState,
} from './commerce';

import { requestBotApi } from './bot-api-error';

export type OrderStatus = 'delivered' | 'paid';

export interface CommerceOrder extends Partial<OrderHandlingState> {
  bot: number;
  bot_name: string;
  created_at: string;
  currency: CommerceCurrency;
  delivered_at: null | string;
  ledger?: CommerceLedgerEntry | null;
  // 旧服务仅支持余额支付，未返回此字段。
  payment_channel?: 'balance' | 'cdk';
  product_name: string;
  public_id: string;
  quantity: number;
  status: OrderStatus;
  subscription_days?: number;
  subscription_expires_at?: string;
  subscription_starts_at?: string;
  telegram_bot_id: string;
  telegram_user_id: string;
  total: string;
  unit_price: string;
}

const ordersPath = '/commerce/orders/';

export function getCommerceOrdersApi(
  params: CommerceQuery & { bot?: number; status?: OrderStatus },
  signal?: AbortSignal,
) {
  return requestBotApi<CommercePage<CommerceOrder>>(
    ordersPath,
    { params, signal },
    [
      'bot',
      'search',
      'status',
      'currency',
      'created_from',
      'created_to',
      'non_field_errors',
    ],
  );
}

export function getCommerceOrderApi(id: string, signal?: AbortSignal) {
  return requestBotApi<CommerceOrder>(
    `${ordersPath}${encodeURIComponent(id)}/`,
    {
      signal,
    },
  );
}

export function deliverCommerceOrderApi(
  order: Pick<CommerceOrder, 'bot' | 'public_id'>,
) {
  return requestBotApi<CommerceOrder>(
    `${ordersPath}${encodeURIComponent(order.public_id)}/deliver/`,
    { data: { bot: order.bot }, method: 'POST' },
    ['bot'],
  );
}
