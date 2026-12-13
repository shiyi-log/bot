import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';

export type OrderStatus = 'delivered' | 'paid';

export interface CommerceOrder {
  bot: number;
  bot_name: string;
  created_at: string;
  currency: 'TRX' | 'USDT';
  delivered_at: null | string;
  product_name: string;
  public_id: string;
  quantity: number;
  status: OrderStatus;
  telegram_bot_id: string;
  telegram_user_id: string;
  total: string;
  unit_price: string;
}

const ordersPath = '/commerce/orders/';

export function getCommerceOrdersApi(
  params: PaginatedQuery & { bot?: number; status?: OrderStatus },
) {
  return requestBotApi<DrfPaginatedResponse<CommerceOrder>>(
    ordersPath,
    { params },
    ['bot', 'search', 'status'],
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
