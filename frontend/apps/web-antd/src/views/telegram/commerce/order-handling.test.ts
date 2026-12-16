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
    ?.querySelector<HTMLInputElement>('input[type="radio"]');
}

function expectStatus(label: string) {
  expect(document.body.textContent).toContain(label);
  expect(document.querySelector('input[type="radio"]')).toBeNull();
  expect(button('保存')).toBeUndefined();
  expect(button('取消')).toBeUndefined();
}

async function selectStatus(label: string) {
  const input = radio(label);
  assert(input);
  input.click();
  await nextTick();
  expect(radio(label)?.checked).toBe(true);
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

it('点击编辑后才能选择，未修改时不能保存，取消后丢弃草稿', async () => {
  await mountDetail();
  expectStatus('未处理');
  await click('编辑状态');
  expect(radio('未处理')?.checked).toBe(true);
  expect(button('保存')?.disabled).toBe(true);
  await selectStatus('处理中');
  expect(button('保存')?.disabled).toBe(false);
  await selectStatus('未处理');
  expect(button('保存')?.disabled).toBe(true);
  await selectStatus('已处理');
  await click('取消');
  expectStatus('未处理');
  expect(button('刷新订单')?.disabled).toBe(false);
  await click('编辑状态');
  expect(radio('未处理')?.checked).toBe(true);
  expect(radio('已处理')?.checked).toBe(false);
  expect(request).toHaveBeenCalledTimes(1);
  expect(updated).not.toHaveBeenCalled();
});

it('双击保存只发一次 PATCH，使用返回的新版本续改，交付保持独立', async () => {
  capabilities.value = ['commerce.orders', 'commerce.orders.handle'];
  await mountDetail();
  let finish!: () => void;
  request.mockReturnValueOnce(
    new Promise((resolve) => {
      finish = () => resolve({ data: result });
    }),
  );
  await click('编辑状态');
  await selectStatus('已处理');
  await selectStatus('处理中');
  expect(button('刷新订单')?.disabled).toBe(true);
  expect(button('标记交付')?.disabled).toBe(true);
  expect(request).toHaveBeenCalledTimes(1);
  expect(updated).not.toHaveBeenCalled();
  const save = button('保存');
  assert(save);
  save.click();
  save.click();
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
  expect(button('保存')?.disabled).toBe(true);
  expect(button('取消')?.disabled).toBe(true);
  expect(button('关闭')?.disabled).toBe(true);
  expect(button('刷新订单')?.disabled).toBe(true);
  expect(button('标记交付')?.disabled).toBe(true);
  finish();
  await vi.waitFor(() => expect(updated).toHaveBeenCalledTimes(1));
  expectStatus('处理中');
  await click('编辑状态');
  expect(radio('处理中')?.checked).toBe(true);
  expect(radio('已处理')?.checked).toBe(false);

  request.mockResolvedValueOnce({
    data: { ...result, handling_status: 'handled', handling_version: 2 },
  });
  await selectStatus('已处理');
  await click('保存');
  await vi.waitFor(() => expect(updated).toHaveBeenCalledTimes(2));
  expect(request.mock.lastCall?.[0].data).toEqual({
    bot: order.bot,
    handling_status: 'handled',
    handling_version: 1,
  });
  expectStatus('已处理');
  expect(document.body.textContent).toContain('待交付');
  await click('标记交付');
  expect(button('编辑状态')?.disabled).toBe(true);
  await click('取消');
  expect(button('编辑状态')?.disabled).toBe(false);
});

it.each([
  {
    error: { isAxiosError: true, response: { status: 409, data: {} } },
    message: '更新冲突',
  },
  { error: new Error('模拟超时'), message: '刷新详情核对' },
])(
  '保存失败提示「$message」，保留原值并在刷新后使用新版本重试',
  async ({ error, message }) => {
    await mountDetail();
    expect(button('标记交付')).toBeUndefined();
    request.mockRejectedValueOnce(error);
    await click('编辑状态');
    await selectStatus('已处理');
    await click('保存');
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain(message),
    );
    expectStatus('未处理');
    expect(button('编辑状态')?.disabled).toBe(true);
    expect(updated).not.toHaveBeenCalled();
    capabilities.value = ['commerce.orders.read'];
    await nextTick();
    expect(button('编辑状态')).toBeUndefined();
    capabilities.value = ['commerce.orders.read', 'commerce.orders.handle'];
    await nextTick();
    expect(button('编辑状态')?.disabled).toBe(true);
    request.mockResolvedValueOnce({ data: { ...order, ...result } });
    await click('刷新订单');
    await vi.waitFor(() => expect(updated).toHaveBeenCalledTimes(1));
    expectStatus('处理中');
    expect(document.body.textContent).not.toContain(message);
    await click('编辑状态');
    expect(radio('处理中')?.checked).toBe(true);
    request.mockResolvedValueOnce({
      data: { ...result, handling_status: 'handled', handling_version: 2 },
    });
    await selectStatus('已处理');
    await click('保存');
    await vi.waitFor(() => expect(updated).toHaveBeenCalledTimes(2));
    expect(request.mock.lastCall?.[0].data.handling_version).toBe(1);
    expectStatus('已处理');
    expect(button('标记交付')).toBeUndefined();
  },
);

it.each([{ bot: 1 }, { public_id: 'other' }, { handling_version: 0 }])(
  '机器人、订单号或版本不符时不覆盖原状态 %o',
  async (mismatch) => {
    await mountDetail();
    request.mockResolvedValueOnce({ data: { ...result, ...mismatch } });
    await click('编辑状态');
    await selectStatus('处理中');
    await click('保存');
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('刷新详情核对'),
    );
    expect(updated).not.toHaveBeenCalled();
    expectStatus('未处理');
    expect(button('编辑状态')?.disabled).toBe(true);
  },
);

it('失去人工权限后旧保存按钮不能写入，权限恢复后不保留草稿', async () => {
  await mountDetail();
  await click('编辑状态');
  await selectStatus('处理中');
  const previous = button('保存');
  assert(previous);
  expect(previous.disabled).toBe(false);
  capabilities.value = ['commerce.orders', 'commerce.recharges.handle'];
  previous.click();
  await nextTick();
  expect(request).toHaveBeenCalledTimes(1);
  expectStatus('未处理');
  expect(button('编辑状态')).toBeUndefined();
  capabilities.value = ['commerce.orders.read', 'commerce.orders.handle'];
  await nextTick();
  expectStatus('未处理');
  await click('编辑状态');
  expect(radio('未处理')?.checked).toBe(true);
  expect(button('保存')?.disabled).toBe(true);
});

it('旧版服务缺少人工处理字段时保留原交易详情', async () => {
  await mountDetail({
    ...order,
    handling_status: undefined,
    handling_version: undefined,
  });
  expect(radio('处理中')).toBeUndefined();
  expect(button('编辑状态')).toBeUndefined();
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
  expectStatus('处理中');
  await click('编辑状态');
  await selectStatus('已处理');
  expect(request).not.toHaveBeenCalled();
  await click('保存');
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
