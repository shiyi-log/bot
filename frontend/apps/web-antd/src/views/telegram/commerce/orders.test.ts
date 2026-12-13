import type { CommerceOrder } from '#/api/commerce-orders';

import { createApp, nextTick } from 'vue';

import { afterEach, expect, it, vi } from 'vitest';

import Orders from './orders.vue';

const request = vi.hoisted(() => vi.fn());
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));

const order: CommerceOrder = {
  bot: 42,
  bot_name: '商品测试',
  created_at: '2026-12-13T10:30:00+08:00',
  currency: 'USDT',
  delivered_at: null,
  product_name: '订阅商品',
  public_id: '11111111-2222-4333-8444-555555555555',
  quantity: 2,
  status: 'paid',
  telegram_bot_id: '9007199254740993',
  telegram_user_id: '9007199254740995',
  total: '9007199254.740994',
  unit_price: '4503599627.370497',
};
const delivered: CommerceOrder = {
  ...order,
  delivered_at: '2026-12-13T11:30:00+08:00',
  status: 'delivered',
};
const detailUrl = `/commerce/orders/${order.public_id}/`;
let unmount: () => void;

function page(item: CommerceOrder) {
  return { data: { count: 1, next: null, previous: null, results: [item] } };
}

function mountPage() {
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(Orders);
  app.mount(host);
  unmount = () => app.unmount();
}

afterEach(() => {
  unmount();
  document.body.replaceChildren();
  request.mockReset();
});

function button(label: string) {
  return [...document.querySelectorAll('button')].find(
    (node) => node.textContent?.replaceAll(/\s+/gu, '') === label,
  );
}

async function click(label: string) {
  const element = await vi.waitFor(() => {
    const result = button(label);
    if (!result || result.disabled) throw new Error(`按钮不可用 ${label}`);
    return result;
  });
  element.click();
  await nextTick();
}

async function choose(label: string, text: string) {
  const trigger = document
    .querySelector(`[aria-label="${label}"]`)
    ?.closest('.ant-select')
    ?.querySelector('.ant-select-selector');
  if (!trigger) throw new Error(`找不到筛选项 ${label}`);
  trigger.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
  const option = await vi.waitFor(() => {
    const option = [
      ...document.querySelectorAll<HTMLElement>('.ant-select-item-option'),
    ].find((node) => node.textContent?.trim() === text);
    if (!option) throw new Error(`找不到选项 ${text}`);
    return option;
  });
  option.click();
  await nextTick();
}

it('按机器人、状态和搜索词查询，旧请求不能覆盖已重置的列表', async () => {
  let finish!: (response: ReturnType<typeof page>) => void;
  request
    .mockResolvedValueOnce(page(order))
    .mockResolvedValueOnce({
      data: {
        count: 1,
        next: null,
        results: [{ id: 42, name: order.bot_name }],
      },
    })
    .mockResolvedValueOnce(page(order))
    .mockResolvedValueOnce(page(order))
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce(page(delivered));
  mountPage();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain(order.telegram_user_id),
  );
  expect(document.body.textContent).toContain(order.total);
  await choose('筛选机器人', '商品测试 · #42');
  await choose('订单状态', '待交付');
  const input = document.querySelector<HTMLInputElement>(
    'input[aria-label="搜索订单"]',
  )!;
  input.value = `  ${order.public_id}  `;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();
  await click('搜索');
  expect(request.mock.lastCall?.[0]).toMatchObject({
    params: {
      bot: 42,
      page: 1,
      page_size: 20,
      search: order.public_id,
      status: 'paid',
    },
    url: '/commerce/orders/',
  });
  await click('重置');
  expect(request.mock.lastCall?.[0].params).toEqual({ page: 1, page_size: 20 });
  await vi.waitFor(() =>
    expect(document.querySelector('tbody')?.textContent).toContain('已交付'),
  );
  finish(page(order));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(document.querySelector('tbody')?.textContent).toContain('已交付');
});

it('详情核对后再确认，双击只提交当前订单一次并刷新列表', async () => {
  let finish!: (response: { data: CommerceOrder }) => void;
  request
    .mockResolvedValueOnce(page(order))
    .mockResolvedValueOnce({ data: order })
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce(page(delivered));
  mountPage();
  await click('详情');
  await click('标记交付');
  expect(request.mock.lastCall?.[0].url).toBe(detailUrl);
  expect(document.body.textContent).toContain(order.unit_price);
  expect(document.body.textContent).toContain(
    `已向用户 ${order.telegram_user_id}`,
  );
  await click('取消');
  await click('标记交付');
  const confirm = button('确认已交付')!;
  confirm.click();
  confirm.click();
  await nextTick();
  expect(request).toHaveBeenCalledTimes(3);
  expect(request.mock.lastCall?.[0]).toMatchObject({
    data: { bot: order.bot },
    method: 'POST',
    url: `${detailUrl}deliver/`,
  });
  finish({ data: delivered });
  await vi.waitFor(() => {
    expect(document.querySelector('tbody')?.textContent).toContain('已交付');
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain(
      '交付时间',
    );
  });
  expect(button('标记交付')).toBeUndefined();
});

it('交付响应超时后先刷新状态，已交付记录没有再次提交的入口', async () => {
  request
    .mockResolvedValueOnce(page(order))
    .mockResolvedValueOnce({ data: order })
    .mockRejectedValueOnce(new Error('模拟网络中断'))
    .mockResolvedValueOnce({ data: delivered })
    .mockResolvedValueOnce(page(delivered));
  mountPage();
  await click('详情');
  await click('标记交付');
  await click('确认已交付');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('未能确认交付结果'),
  );
  expect(button('标记交付')).toBeUndefined();
  await click('刷新订单');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('交付时间'),
  );
  expect(button('标记交付')).toBeUndefined();
  expect(
    request.mock.calls.filter(([item]) => item.method === 'POST'),
  ).toHaveLength(1);
});

it('列表加载失败可以重试，详情归属不一致时不能提交', async () => {
  request
    .mockRejectedValueOnce(new Error('模拟请求失败'))
    .mockResolvedValueOnce(page(order))
    .mockResolvedValueOnce({ data: { ...order, bot: 123 } });
  mountPage();
  await click('重试');
  await click('详情');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('订单或机器人与所选记录不一致'),
  );
  expect(button('标记交付')).toBeUndefined();
  expect(request).toHaveBeenCalledTimes(3);
});

it('关闭详情后丢弃旧回包，再次打开时以最新交付状态为准', async () => {
  let finish!: (response: { data: CommerceOrder }) => void;
  request
    .mockResolvedValueOnce(page(order))
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce({ data: delivered })
    .mockResolvedValueOnce(page(delivered));
  mountPage();
  await click('详情');
  await click('关闭');
  expect(request.mock.calls[1]?.[0].signal.aborted).toBe(true);
  await click('详情');
  await vi.waitFor(() =>
    expect(document.querySelector('tbody')?.textContent).toContain('已交付'),
  );
  finish({ data: order });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(button('标记交付')).toBeUndefined();
  expect(document.body.textContent).toContain('交付时间');
  expect(request).toHaveBeenCalledTimes(4);
});
