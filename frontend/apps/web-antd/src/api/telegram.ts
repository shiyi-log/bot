import type { PaginatedQuery } from './pagination';

export * from './bot-settings';
export type { DrfPaginatedResponse, PaginatedQuery } from './pagination';
export * from './telegram-accounts';
export * from './telegram-bots';
export * from './telegram-directory';
export * from './tron';

export type TelegramListQuery = PaginatedQuery & {
  bot?: number;
  enabled?: boolean;
  group?: number;
};
