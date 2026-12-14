import type { CommerceOrder } from '#/api/commerce-orders';

import { createApp, nextTick } from 'vue';

import { afterEach, expect, it, vi } from 'vitest';

import { button, choose, click } from './commerce-test-helpers';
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
  vi.useRealTimers();
  unmount();
  document.body.replaceChildren();
  request.mockReset();
});

it('按北京时间和币种跨页查单，丢弃旧汇总，重置后清除全部筛选', async () => {
  vi.setSystemTime(new Date('2026-12-13T16:01:00Z'));
  const summary = {
    amounts: { TRX: '0', USDT: '9007199254740993.000001' },
    status_counts: { delivered: 25, paid: 6 },
  };
  const data = {
    ...page({ ...order, created_at: '2026-12-13T16:01:00Z' }).data,
    count: 31,
    summary,
  };
  let finish!: (result: { data: typeof data }) => void;
  request
    .mockResolvedValueOnce({ data })
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce({ data })
    .mockResolvedValueOnce({ data })
    .mockResolvedValueOnce(page(delivered));
  mountPage();
  const totals = () =>
    document.querySelector('[aria-label="筛选结果汇总"]')?.textContent;
  await vi.waitFor(() => expect(totals()).toContain('31 笔'));
  expect(document.querySelector('tbody')?.textContent).toContain('2026-12-14');
  await choose('订单币种', 'USDT');
  await click('今天');
  await vi.waitFor(() => expect(totals()).toContain(summary.amounts.USDT));
  expect(totals()).toMatch(/待交付\s*6/);
  expect(totals()).toMatch(/已交付\s*25/);
  finish({
    data: {
      ...data,
      summary: { ...summary, amounts: { TRX: '9', USDT: '7' } },
    },
  });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(totals()).toContain(summary.amounts.USDT);
  document.querySelector<HTMLElement>('.ant-pagination-item-2')!.click();
  await vi.waitFor(() =>
    expect(request.mock.lastCall?.[0].params).toEqual({
      currency: 'USDT',
      created_from: '2026-12-14',
      created_to: '2026-12-14',
      page: 2,
      page_size: 20,
    }),
  );
  expect(totals()).toContain(summary.amounts.USDT);
  await click('重置');
  expect(request.mock.lastCall?.[0].params).toEqual({ page: 1, page_size: 20 });
  await vi.waitFor(() => expect(totals()).toBeUndefined());
  for (const input of document.querySelectorAll<HTMLInputElement>(
    '.ant-picker input',
  )) {
    expect(input.value).toBe('');
  }
});

it('按起止日期单独查询，允许同日，禁止选择早于起日的截止日期', async () => {
  vi.setSystemTime(new Date('2026-12-14T02:00:00Z'));
  const data = {
    ...page(order).data,
    summary: {
      amounts: { TRX: '0', USDT: order.total },
      status_counts: { paid: 1 },
    },
  };
  request.mockResolvedValue({ data });
  mountPage();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain(order.public_id),
  );
  const start = document.querySelector('input[placeholder="开始日期"]')!;
  start.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
  // 两个日期弹层会同时挂载，后打开的截止日期在文档末尾。
  const pick = (date: string) =>
    [
      ...document.querySelectorAll<HTMLElement>(
        `.ant-picker-dropdown td[title="${date}"]`,
      ),
    ].at(-1);
  await vi.waitFor(() => expect(pick('2026-12-11')).toBeTruthy());
  pick('2026-12-11')!.click();
  await nextTick();
  expect(request.mock.lastCall?.[0].params).toEqual({
    created_from: '2026-12-11',
    page: 1,
    page_size: 20,
  });
  const end = document.querySelector('input[placeholder="结束日期"]')!;
  end.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
  await vi.waitFor(() =>
    expect(
      pick('2026-12-10')?.classList.contains('ant-picker-cell-disabled'),
    ).toBe(true),
  );
  pick('2026-12-11')!.click();
  await nextTick();
  expect(request.mock.lastCall?.[0].params).toMatchObject({
    created_from: '2026-12-11',
    created_to: '2026-12-11',
  });
  start
    .closest('.ant-picker')!
    .querySelector('.ant-picker-clear')!
    .dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
  await nextTick();
  expect(request.mock.lastCall?.[0].params).toEqual({
    created_to: '2026-12-11',
    page: 1,
    page_size: 20,
  });
});

it('订单详情显示精确扣款和北京时间，流水缺失与旧接口区分', async () => {
  const ledger = {
    amount: '-9007199254.740994',
    created_at: '2026-12-13T02:30:01Z',
    currency: 'USDT',
  };
  request
    .mockResolvedValueOnce(page(order))
    .mockResolvedValueOnce({ data: { ...order, ledger } })
    .mockResolvedValueOnce({ data: { ...order, ledger: null } })
    .mockResolvedValueOnce({ data: order });
  mountPage();
  await click('详情');
  const dialog = () => document.querySelector('[role="dialog"]')?.textContent;
  await vi.waitFor(() => expect(dialog()).toContain(ledger.amount));
  expect(dialog()).toContain('2026-12-13 10:30:01 +08:00');
  await click('刷新订单');
  await vi.waitFor(() => expect(dialog()).toContain('未找到匹配的流水'));
  await click('刷新订单');
  await vi.waitFor(() => expect(dialog()).toContain('实付金额'));
  expect(dialog()).not.toContain('余额流水');
  expect(dialog()).not.toContain('未找到匹配的流水');
});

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
