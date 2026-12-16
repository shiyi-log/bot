import type { CommerceQuery, CommerceSummary } from './commerce';
import type { CommerceOrder } from './commerce-orders';
import type { CommerceRecharge } from './commerce-recharges';
import type { DrfPaginatedResponse } from './pagination';

import { BotApiError, requestBotApi } from './bot-api-error';
import { COMMERCE_PAGE_SIZE } from './commerce';
import { getCommerceOrdersApi } from './commerce-orders';
import { getRechargesApi } from './commerce-recharges';

export type CenterOrder =
  | (CommerceOrder & { kind: 'shop' })
  | (CommerceRecharge & { kind: 'recharge' });
export interface CenterSummary {
  recharge: CommerceSummary | null;
  shop: CommerceSummary | null;
}
export type CenterQuery = CommerceQuery & { bot?: number; pending?: boolean };
export type CenterPage = DrfPaginatedResponse<CenterOrder> & {
  summary: CenterSummary;
};

export function getOrderCenterApi(params: CenterQuery, signal?: AbortSignal) {
  return requestBotApi<CenterPage>(
    '/commerce/order-center/',
    { params, signal },
    [
      'bot',
      'search',
      'currency',
      'created_from',
      'created_to',
      'pending',
      'non_field_errors',
    ],
  );
}

// 本机开发服务可能仍在运行旧版。只有拿到完整的小规模结果集时才能在本地合并分页。
export async function getLocalOrderCenter(
  query: CenterQuery,
  allowed: { recharge: boolean; shop: boolean },
  signal?: AbortSignal,
): Promise<CenterPage> {
  const {
    page = 1,
    page_size = COMMERCE_PAGE_SIZE,
    pending,
    ...filters
  } = query;
  const params = { ...filters, page: 1, page_size: 100 };
  const [shop, recharge] = await Promise.all([
    allowed.shop
      ? getCommerceOrdersApi(
          { ...params, status: pending ? 'paid' : undefined },
          signal,
        )
      : undefined,
    allowed.recharge
      ? getRechargesApi(
          { ...params, status: pending ? 'pending' : undefined },
          signal,
        )
      : undefined,
  ]);
  for (const source of [shop, recharge]) {
    if (source && (source.count !== source.results.length || !source.summary)) {
      throw new BotApiError(undefined, '请重启本地后端以启用统一订单分页。');
    }
  }
  const rows = [
    ...(shop?.results ?? []).map((row) => ({ ...row, kind: 'shop' as const })),
    ...(recharge?.results ?? []).map((row) => ({
      ...row,
      kind: 'recharge' as const,
    })),
  ];
  // Django 同源响应使用相同时区，保留同毫秒内的微秒差异。
  const micros = (date: string) =>
    Date.parse(date) * 1000 + Number(date.match(/\.\d{3}(\d{3})/)?.[1] ?? 0);
  rows.sort((a, b) => micros(b.created_at) - micros(a.created_at));
  const start = (page - 1) * page_size;
  if (page > 1 && start >= rows.length)
    throw new BotApiError(404, '当前页已不存在。');
  return {
    count: rows.length,
    next: null,
    previous: null,
    results: rows.slice(start, start + page_size),
    summary: {
      shop: shop?.summary ?? null,
      recharge: recharge?.summary ?? null,
    },
  };
}
