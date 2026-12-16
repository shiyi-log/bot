import type { OrderHandlingState } from './commerce';
import type { CommerceOrder } from './commerce-orders';
import type { CommerceRecharge } from './commerce-recharges';

import { requestBotApi } from './bot-api-error';

export type HandlingTarget =
  | Pick<CommerceOrder, 'bot' | 'public_id'>
  | Pick<CommerceRecharge, 'bot' | 'order_number'>;

export async function updateOrderHandlingApi(
  target: HandlingTarget,
  update: OrderHandlingState,
): Promise<OrderHandlingState> {
  const path =
    'public_id' in target
      ? `orders/${encodeURIComponent(target.public_id)}`
      : `recharges/${encodeURIComponent(target.order_number)}`;
  const result = await requestBotApi<HandlingTarget & OrderHandlingState>(
    `/commerce/${path}/handling/`,
    {
      data: {
        bot: target.bot,
        handling_status: update.handling_status,
        handling_version: update.handling_version,
      },
      method: 'PATCH',
    },
    ['bot', 'handling_status', 'handling_version', 'non_field_errors'],
  );
  const matches =
    'public_id' in target
      ? 'public_id' in result && result.public_id === target.public_id
      : 'order_number' in result && result.order_number === target.order_number;
  if (
    !matches ||
    result.bot !== target.bot ||
    result.handling_status !== update.handling_status ||
    !Number.isSafeInteger(result.handling_version) ||
    result.handling_version <= update.handling_version
  ) {
    throw new Error('人工处理结果与请求不一致');
  }
  return {
    handling_status: result.handling_status,
    handling_version: result.handling_version,
  };
}
