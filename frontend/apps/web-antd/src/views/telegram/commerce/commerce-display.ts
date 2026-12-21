import type { OrderHandlingStatus } from '#/api/commerce';
import type { CommerceOrder } from '#/api/commerce-orders';

import dayjs from 'dayjs';
import timezone from 'dayjs/plugin/timezone.js';
import utc from 'dayjs/plugin/utc.js';

dayjs.extend(utc);
dayjs.extend(timezone);

export const handlingOptions = [
  { label: '未处理', value: 'unhandled' },
  { label: '处理中', value: 'processing' },
  { label: '已处理', value: 'handled' },
] satisfies { label: string; value: OrderHandlingStatus }[];

export function handlingLabel(status?: OrderHandlingStatus) {
  return handlingOptions.find((item) => item.value === status)?.label ?? '—';
}

export function paymentLabel(channel: CommerceOrder['payment_channel']) {
  return channel === 'cdk' ? '商品码兑换 · 未扣余额' : '余额支付';
}

export function formatCommerceTime(
  value: string,
  format = 'YYYY-MM-DD HH:mm:ss Z',
) {
  return dayjs(value).tz('Asia/Shanghai').format(format);
}
