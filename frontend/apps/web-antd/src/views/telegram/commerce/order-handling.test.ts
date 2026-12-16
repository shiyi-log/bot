import type { CommerceOrder } from '#/api/commerce-orders';

import { createApp, nextTick, shallowRef } from 'vue';

import { afterEach, assert, beforeEach, expect, it, vi } from 'vitest';

import { button, click } from './commerce-test-helpers';
import OrderDetail from './order-detail.vue';
import OrderHandling from './order-handling.vue';

const request = vi.hoisted(() => vi.fn());
const capabilities = shallowRef<string[]>([]);
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: (code: string) => capabilities.value.includes(code),
  }),
}));

const order: CommerceOrder = {
  bot: 42,
  bot_name: '订单测试',
  created_at: '2026-12-13T10:30:00+08:00',
  currency: 'USDT',
  delivered_at: null,
  handling_status: 'unhandled',
  handling_version: 0,
  product_name: '订阅商品',
  public_id: '11111111-2222-4333-8444-555555555555',
  quantity: 2,
  status: 'paid',
  telegram_bot_id: '9007199254740993',
  telegram_user_id: '9007199254740995',
  total: '20',
  unit_price: '10',
};
const result = {
  bot: order.bot,
  public_id: order.public_id,
  handling_status: 'processing',
  handling_version: 1,
} as const;
const updated = vi.fn();
let unmount: () => void;

function radio(label: string) {
  return [...document.querySelectorAll('[aria-label="人工处理"] label')]
    .find((item) => item.textContent?.trim() === label)
    ?.querySelector('input');
}

async function mountDetail(target = order) {
  request.mockResolvedValueOnce({ data: target });
  const app = createApp(OrderDetail, { target, onUpdated: updated });
  app.mount(document.createElement('div'));
  unmount = () => app.unmount();
  await vi.waitFor(() => expect(document.body.textContent).toContain('待交付'));
}

beforeEach(() => {
  capabilities.value = ['commerce.orders.read', 'commerce.orders.handle'];
});

afterEach(() => {
  unmount();
  document.body.replaceChildren();
  request.mockReset();
  updated.mockReset();
});

it('改人工进度只发一次 PATCH，使用返回的新版本续改，交付保持独立', async () => {
  capabilities.value = ['commerce.orders', 'commerce.orders.handle'];
  await mountDetail();
  let finish!: () => void;
  request.mockReturnValueOnce(
    new Promise((resolve) => {
      finish = () => resolve({ data: result });
    }),
  );
  expect(radio('未处理')?.checked).toBe(true);
  radio('处理中')?.click();
  radio('已处理')?.click();
  await nextTick();
  expect(request).toHaveBeenCalledTimes(2);
  expect(request.mock.lastCall?.[0]).toMatchObject({
    method: 'PATCH',
    url: `/commerce/orders/${order.public_id}/handling/`,
  });
  expect(request.mock.lastCall?.[0].data).toEqual({
    bot: order.bot,
    handling_status: 'processing',
    handling_version: 0,
  });
  expect(radio('已处理')?.disabled).toBe(true);
  expect(button('刷新订单')?.disabled).toBe(true);
  expect(button('标记交付')?.disabled).toBe(true);
  finish();
  await vi.waitFor(() => expect(updated).toHaveBeenCalledTimes(1));
  expect(radio('处理中')?.checked).toBe(true);
  expect(radio('已处理')?.checked).toBe(false);

  request.mockResolvedValueOnce({
    data: { ...result, handling_status: 'handled', handling_version: 2 },
  });
  radio('已处理')?.click();
  await vi.waitFor(() => expect(updated).toHaveBeenCalledTimes(2));
  expect(request.mock.lastCall?.[0].data).toEqual({
    bot: order.bot,
    handling_status: 'handled',
    handling_version: 1,
  });
  expect(document.body.textContent).toContain('待交付');
  await click('标记交付');
  expect(radio('未处理')?.disabled).toBe(true);
  await click('取消');
  expect(radio('未处理')?.disabled).toBe(false);
});

it('冲突时保留旧状态，重读后再操作，不获得交付权限', async () => {
  await mountDetail();
  expect(button('标记交付')).toBeUndefined();
  request.mockRejectedValueOnce({
    isAxiosError: true,
    response: { status: 409, data: {} },
  });
  radio('已处理')?.click();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('更新冲突'),
  );
  expect(radio('未处理')?.checked).toBe(true);
  expect(radio('已处理')?.disabled).toBe(true);
  expect(radio('已处理')?.checked).toBe(false);
  expect(updated).not.toHaveBeenCalled();
  request.mockResolvedValueOnce({ data: { ...order, ...result } });
  await click('刷新订单');
  await vi.waitFor(() => expect(radio('处理中')?.checked).toBe(true));
  expect(radio('已处理')?.disabled).toBe(false);
  expect(updated).toHaveBeenCalledTimes(1);
});

it.each([{ bot: 1 }, { public_id: 'other' }, { handling_version: 0 }])(
  '机器人、订单号或版本不符时不覆盖原状态 %o',
  async (mismatch) => {
    await mountDetail();
    request.mockResolvedValueOnce({ data: { ...result, ...mismatch } });
    radio('处理中')?.click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('刷新详情核对'),
    );
    expect(updated).not.toHaveBeenCalled();
    expect(radio('未处理')?.checked).toBe(true);
    expect(radio('处理中')?.disabled).toBe(true);
  },
);

it('失去人工权限后不再允许旧选择器写入，其他操作权限不授予该权限', async () => {
  await mountDetail();
  const previous = radio('处理中');
  assert(previous);
  capabilities.value = ['commerce.orders', 'commerce.recharges.handle'];
  previous.click();
  await nextTick();
  expect(request).toHaveBeenCalledTimes(1);
  expect(radio('处理中')).toBeUndefined();
  expect(document.body.textContent).toContain('未处理');
});

it('旧版服务缺少人工处理字段时保留原交易详情', async () => {
  await mountDetail({
    ...order,
    handling_status: undefined,
    handling_version: undefined,
  });
  expect(radio('处理中')).toBeUndefined();
  expect(document.body.textContent).not.toContain('未处理');
  expect(request).toHaveBeenCalledTimes(1);
});

it('充值进度按充值单号更新，只回传处理状态和版本', async () => {
  capabilities.value = ['commerce.recharges', 'commerce.recharges.handle'];
  const record = {
    bot: 7,
    order_number: 'RC1234',
    handling_status: 'processing',
    handling_version: 4,
  } as const;
  const state = { handling_status: 'handled', handling_version: 5 };
  request.mockResolvedValueOnce({ data: { ...record, ...state } });
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(OrderHandling, { record, onUpdated: updated });
  app.mount(host);
  unmount = () => app.unmount();
  radio('已处理')?.click();
  await vi.waitFor(() => expect(updated).toHaveBeenCalledWith(state));
  expect(request.mock.lastCall?.[0].url).toBe(
    '/commerce/recharges/RC1234/handling/',
  );
  expect(request.mock.lastCall?.[0].data).toEqual({
    bot: 7,
    handling_status: 'handled',
    handling_version: 4,
  });
});
