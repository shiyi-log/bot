import type { CommerceCurrency } from './commerce';
import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';

export type ProductKind = 'ordinary' | 'subscription';

export const DEFAULT_PRODUCT_SORT_ORDER = 100;

export interface ProductFields {
  currency: CommerceCurrency;
  description: string;
  enabled: boolean;
  name: string;
  price: string;
  sort_order: number;
  stock: null | number;
  subscription_days: number;
}

export interface CommerceProduct extends ProductFields {
  bot: number;
  bot_name: string;
  id: number;
  version: string;
}

export type NewProduct = ProductFields & { bot: number; request_id: string };

const productsPath = '/commerce/products/';
const validationFields = [
  'bot',
  'name',
  'description',
  'currency',
  'price',
  'sort_order',
  'stock',
  'subscription_days',
  'enabled',
  'version',
  'request_id',
  'non_field_errors',
];

export function getCommerceProductsApi(
  params: PaginatedQuery & {
    bot?: number;
    enabled?: boolean;
    kind?: ProductKind;
  },
  signal?: AbortSignal,
) {
  return requestBotApi<DrfPaginatedResponse<CommerceProduct>>(
    productsPath,
    { params, signal },
    ['bot', 'search', 'enabled', 'kind', 'non_field_errors'],
  );
}

export function getCommerceProductApi(id: number, signal?: AbortSignal) {
  return requestBotApi<CommerceProduct>(`${productsPath}${id}/`, { signal });
}

export function createCommerceProductApi(data: NewProduct) {
  return requestBotApi<CommerceProduct>(
    productsPath,
    { data, method: 'POST' },
    validationFields,
  );
}

export function updateCommerceProductApi(
  { bot, id, version }: CommerceProduct,
  changes: Partial<ProductFields>,
) {
  return requestBotApi<CommerceProduct>(
    `${productsPath}${id}/`,
    { data: { ...changes, bot, version }, method: 'PATCH' },
    validationFields,
  );
}
