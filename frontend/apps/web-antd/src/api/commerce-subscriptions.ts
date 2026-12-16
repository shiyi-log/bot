import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';

export type SubscriptionStatus = 'active' | 'expired';

export interface ShopSubscription {
  bot: number;
  bot_name: string;
  expires_at: string;
  id: number;
  latest_order: string;
  latest_quantity: number;
  product: number;
  product_name: string;
  starts_at: string;
  status: SubscriptionStatus;
  subscription_days: number;
  telegram_bot_id: string;
  telegram_user_id: string;
}

export function getShopSubscriptionsApi(
  params: PaginatedQuery & { bot?: number; status?: SubscriptionStatus },
  signal?: AbortSignal,
) {
  return requestBotApi<DrfPaginatedResponse<ShopSubscription>>(
    '/commerce/subscriptions/',
    { params, signal },
    ['bot', 'search', 'status', 'non_field_errors'],
  );
}
