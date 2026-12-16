import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

export const COMMERCE_PAGE_SIZE = 50;

export type CommerceCurrency = 'TRX' | 'USDT';

export type OrderHandlingStatus = 'handled' | 'processing' | 'unhandled';

export interface OrderHandlingState {
  handling_status: OrderHandlingStatus;
  handling_version: number;
}

export interface CommerceLedgerEntry {
  amount: string;
  created_at: string;
  currency: CommerceCurrency;
}

export interface CommerceSummary {
  amounts: Record<CommerceCurrency, string>;
  status_counts: Record<string, number>;
}

export interface CommercePage<T> extends DrfPaginatedResponse<T> {
  summary?: CommerceSummary;
}

export interface CommerceDates {
  created_from?: string;
  created_to?: string;
}

export type CommerceQuery = CommerceDates &
  PaginatedQuery & {
    currency?: CommerceCurrency;
  };
