import type { CommerceOrder } from '#/api/commerce-orders';
import type { CommerceRecharge } from '#/api/commerce-recharges';

import { createApp, h, nextTick, shallowRef } from 'vue';
import { createMemoryHistory, createRouter, RouterView } from 'vue-router';

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { button, choose, click, input } from './commerce-test-helpers';
import OrderCenter from './order-center.vue';

const request = vi.hoisted(() => vi.fn());
const permissions = shallowRef<string[]>([]);
const local = shallowRef(true);
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: (code: string) => permissions.value.includes(code),
    session: { local_access: local.value, user: null },
  }),
}));

const shopUrl = '/commerce/orders/';
const rechargeUrl = '/commerce/recharges/';
const common = {
  bot: 17,
  bot_name: '合成商城',
  created_at: '2026-12-15T05:00:00Z',
  currency: 'USDT',
  telegram_bot_id: '9007199254740995',
  telegram_user_id: '9007199254740993',
} as const;
const shop: CommerceOrder = {
  ...common,
  delivered_at: null,
  product_name: '月度会员',
  public_id: 'aaaaaaaa-1111-4111-8111-000000000001',
  quantity: 1,
  status: 'paid',
  total: '9007199254.740993',
  unit_price: '9007199254.740993',
};
const recharge: CommerceRecharge = {
  ...common,
  amount: null,
  block_number: null,
  block_timestamp: null,
  credited_at: null,
  display_status: '待到账',
  event_index: null,
  expected_amount: '10.000001',
  expires_at: '2026-12-15T05:30:00Z',
  is_automatic: true,
  notification: null,
  order_number: 'RCTEST001',
  receiving_address: 'T' + 'a'.repeat(33),
  requested_amount: '10',
  reviewed_at: null,
  status: 'pending',
  tx_id: null,
};

function page(row: CommerceOrder | CommerceRecharge, count = 6) {
  return {
    data: {
      count,
      next: null,
      previous: null,
      results: count ? [row] : [],
      summary: {
        amounts: { TRX: '0', USDT: 'total' in row ? row.total : '3.100009' },
        status_counts: { [row.status]: count },
      },
    },
  };
}

let unmount: () => void;
async function mountPage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { component: OrderCenter, path: '/center' },
      { component: RouterView, name: 'CommerceOrders', path: '/orders' },
      {
        component: RouterView,
        name: 'CommerceRechargeReview',
        path: '/recharges',
      },
    ],
  });
  await router.push('/center');
  const app = createApp({ render: () => h(RouterView) }).use(router);
  const host = document.createElement('div');
  document.body.append(host);
  app.mount(host);
  unmount = () => app.unmount();
  await nextTick();
}

const panel = (name: string) =>
  document.querySelector<HTMLElement>(`section[aria-label="${name}"]`)!;
const calls = (path: string) =>
  request.mock.calls.filter(([config]) => config.url === path);

beforeEach(() => {
  local.value = true;
  permissions.value = ['commerce.orders.read', 'commerce.recharges'];
  request.mockImplementation(({ url }) => {
    if (url === shopUrl) return page(shop);
    if (url === rechargeUrl) return page(recharge);
    if (url === shopUrl + shop.public_id + '/') return { data: shop };
    if (url === rechargeUrl + recharge.order_number + '/')
      return { data: recharge };
    if (url === '/commerce/recharge-bots/')
      return { data: { count: 1, results: [{ id: 17, name: '合成商城' }] } };
    throw new Error('未预期的订单请求');
  });
});

afterEach(() => {
  unmount();
  document.body.replaceChildren();
  request.mockReset();
});

it('本机只读分别显示全量实付和入账，详情按记录查询并保留完整标识', async () => {
  await mountPage();
  await vi.waitFor(() =>
    expect(panel('商城订单').textContent).toContain(shop.total),
  );
  expect(request).toHaveBeenCalledTimes(2);
  expect(panel('充值订单').textContent).toContain('3.100009');
  expect(panel('充值订单').textContent).not.toContain(shop.total);
  expect(panel('商城订单').textContent).toContain(shop.telegram_user_id);
  expect(panel('商城订单').textContent).toContain('2026-12-15 13:00');
  panel('商城订单').querySelector<HTMLButtonElement>('.order-row')!.click();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('实付金额'),
  );
  expect(button('标记交付')).toBeUndefined();
  await click('关闭');
  panel('充值订单').querySelector<HTMLButtonElement>('.order-row')!.click();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain(recharge.receiving_address),
  );
  expect(request.mock.lastCall?.[0]).toMatchObject({
    params: { bot: 17 },
    url: rechargeUrl + recharge.order_number + '/',
  });
  expect(button('审核到账申请')).toBeUndefined();
  expect(
    request.mock.calls.every(([cfg]) => !cfg.method || cfg.method === 'GET'),
  ).toBe(true);
});

it('统一输入、机器人、币种、待处理映射到两套筛选，翻页独立，重置回第一页', async () => {
  await mountPage();
  await vi.waitFor(() =>
    expect(panel('商城订单').textContent).toContain(shop.total),
  );
  panel('商城订单')
    .querySelector<HTMLElement>('.ant-pagination-item-2')!
    .click();
  await vi.waitFor(() =>
    expect(calls(shopUrl).at(-1)?.[0].params.page).toBe(2),
  );
  expect(calls(rechargeUrl)).toHaveLength(1);
  await input('统一查单', '  ' + common.telegram_user_id + '  ');
  await click('搜索');
  await choose('全部机器人', '合成商城 · #17');
  await choose('订单币种', 'USDT');
  document.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click();
  await nextTick();
  for (const [url, status] of [
    [shopUrl, 'paid'],
    [rechargeUrl, 'pending'],
  ] as const) {
    expect(calls(url).at(-1)?.[0].params).toMatchObject({
      bot: 17,
      currency: 'USDT',
      page: 1,
      page_size: 5,
      search: common.telegram_user_id,
      status,
    });
  }
  await click('今天');
  const filtered = calls(shopUrl).at(-1)?.[0].params;
  expect(filtered.created_from).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  expect(calls(rechargeUrl).at(-1)?.[0].params.created_to).toBe(
    filtered.created_from,
  );
  await click('重置');
  for (const url of [shopUrl, rechargeUrl]) {
    expect(calls(url).at(-1)?.[0].params).toEqual({ page: 1, page_size: 5 });
  }
});

it('一类请求失败时另一类可以继续查看，单独重试并丢弃旧筛选迟到的结果', async () => {
  let finish!: (value: ReturnType<typeof page>) => void;
  request.mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve;
    }),
  );
  await mountPage();
  await vi.waitFor(() =>
    expect(panel('充值订单').textContent).toContain(recharge.order_number),
  );
  request.mockRejectedValueOnce(new Error('offline'));
  await click('搜索');
  await vi.waitFor(() =>
    expect(panel('商城订单').textContent).toContain('加载失败'),
  );
  expect(panel('充值订单').textContent).toContain(recharge.order_number);
  request.mockResolvedValueOnce(page(shop, 0));
  await click('重试');
  await vi.waitFor(() =>
    expect(panel('商城订单').textContent).toContain('未找到'),
  );
  finish(page(shop));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(panel('商城订单').textContent).not.toContain(shop.public_id);
  expect(calls(rechargeUrl)).toHaveLength(2);
});

it('旧版本地后端仅有充值读取权限时说明原因，不请求商城订单', async () => {
  permissions.value = ['commerce.recharges'];
  await mountPage();
  expect(document.body.textContent).toContain('重启本地后端');
  expect(calls(rechargeUrl)).toHaveLength(1);
  expect(calls(shopUrl)).toHaveLength(0);
});

it('商城审核员只查充值，撤销读取权限时清空列表和打开的详情', async () => {
  local.value = false;
  permissions.value = ['commerce.review', 'commerce.recharges'];
  await mountPage();
  expect(document.body.textContent).not.toContain('重启本地后端');
  await vi.waitFor(() =>
    expect(panel('充值订单').textContent).toContain(recharge.order_number),
  );
  expect(panel('商城订单')).toBeNull();
  expect(calls(shopUrl)).toHaveLength(0);
  panel('充值订单').querySelector<HTMLButtonElement>('.order-row')!.click();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain(recharge.receiving_address),
  );
  permissions.value = [];
  await nextTick();
  expect(panel('充值订单')).toBeNull();
  expect(document.body.textContent).not.toContain(recharge.receiving_address);
  expect(document.body.textContent).not.toContain(recharge.order_number);
});
