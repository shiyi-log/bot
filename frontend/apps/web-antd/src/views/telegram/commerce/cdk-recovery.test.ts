import type { CommerceCdkCode } from '#/api/commerce-cdks';
import type { CommerceProduct } from '#/api/commerce-products';

import { createApp, h, nextTick } from 'vue';

import { afterEach, expect, it, vi } from 'vitest';

import { pendingCdk } from './cdk-pending';
import CdkRechargeManager from './cdk-recharge-manager.vue';
import { button, click, input } from './commerce-test-helpers';
import Products from './products.vue';

const request = vi.hoisted(() => vi.fn());
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: (grant: string) =>
      [
        'commerce.orders',
        'commerce.orders.read',
        'commerce.products.manage',
      ].includes(grant),
    session: { user: { id: '16' } },
  }),
}));

const path = '/commerce/cdks/';
const telegramBotId = '9007199254740993';
const product: CommerceProduct = {
  bot: 42,
  bot_name: '测试商城',
  cdk_enabled: true,
  currency: 'TRX',
  description: '',
  enabled: true,
  id: 7,
  name: '测试商品',
  position: 1,
  price: '2.5',
  row: 1,
  sort_order: 0,
  stock: 4,
  subscription_days: 0,
  telegram_bot_id: telegramBotId,
  version: 'v1',
};
const code: CommerceCdkCode = {
  amount: null,
  batch: 9,
  bot: product.bot,
  code_suffix: 'CAFE23',
  created_at: '2026-12-20T01:00:00Z',
  currency: null,
  expires_at: null,
  id: '11111111-1111-4111-8111-111111111111',
  kind: 'product',
  product: product.id,
  product_name: product.name,
  redeemed_at: null,
  revoked_at: null,
  status: 'active',
  telegram_bot_id: telegramBotId,
};
const page = <T>(results: T[]) => ({
  data: { count: results.length, next: null, previous: null, results },
});
const writes = () =>
  request.mock.calls.filter(([req]) => req.method === 'POST');
const checks = () =>
  request.mock.calls.filter(
    ([req]) =>
      req.url === path &&
      (req.method ?? 'GET') === 'GET' &&
      req.params?.request_id,
  );

let unmount: (() => void) | undefined;
function leave() {
  unmount?.();
  unmount = undefined;
  document.body.replaceChildren();
}

function mount(kind: CommerceCdkCode['kind']) {
  const app = createApp({
    setup: () => () =>
      kind === 'product'
        ? h(Products)
        : h(CdkRechargeManager, { bot: product.bot, telegramBotId }),
  });
  const host = document.createElement('div');
  document.body.append(host);
  app.mount(host);
  unmount = () => app.unmount();
}

function pendingId(): string {
  expect(writes()).toHaveLength(1);
  const id = writes()[0]?.[0].data.request_id;
  expect(id).toMatch(/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/iu);
  expect(sessionStorage.length).toBe(1);
  expect(sessionStorage.getItem(sessionStorage.key(0)!)).toBe(id);
  return id;
}

afterEach(() => {
  leave();
  sessionStorage.clear();
  request.mockReset();
});

it('商品码超时后重新进入商品页，按原请求核对掩码并二次确认清除标记', async () => {
  const lookup =
    Promise.withResolvers<ReturnType<typeof page<CommerceCdkCode>>>();
  let remounted = false;
  request.mockImplementation(({ url }) => {
    if (url === '/commerce/products/') return page([product]);
    if (url === path + 'generate-product/') throw new Error('timeout');
    if (url === path) return remounted ? lookup.promise : page([code]);
    return page([]);
  });
  mount('product');
  await click('生成');
  await click('生成并显示一次');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('••••••CAFE23'),
  );
  const id = pendingId();
  leave();
  remounted = true;
  mount('product');
  await vi.waitFor(() => expect(button('核对上次请求')).toBeDefined());
  expect(button('生成')).toBeUndefined();
  expect(checks()).toHaveLength(1);
  await click('核对上次请求');
  await vi.waitFor(() => expect(checks()).toHaveLength(2));
  expect(checks()[1]?.[0].params).toMatchObject({
    bot: product.bot,
    kind: 'product',
    product: product.id,
    request_id: id,
  });
  expect(button('已核对')?.disabled ?? true).toBe(true);
  expect(button('生成并显示一次')).toBeUndefined();
  expect(pendingId()).toBe(id);
  lookup.resolve(page([code]));
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('••••••CAFE23'),
  );
  expect(button('重试原请求')).toBeUndefined();
  await click('已核对');
  expect(pendingId()).toBe(id);
  await click('确认清除');
  await vi.waitFor(() => expect(button('生成')?.disabled).toBe(false));
  expect(sessionStorage.length).toBe(0);
  expect(writes()).toHaveLength(1);
});

it('充值码提交期间离页，渠道关闭后仍可等待原请求结束再查询，迟到明文不回显', async () => {
  const issued = Promise.withResolvers<{ data: object }>();
  let enabled = true;
  request.mockImplementation(({ url, params }) => {
    if (url === '/commerce/cdk-bots/42/settings/')
      return {
        data: {
          bot: product.bot,
          recharge_enabled: enabled,
          telegram_bot_id: telegramBotId,
        },
      };
    if (url === path + 'generate-recharge/') return issued.promise;
    if (url === path && params.request_id)
      return page<CommerceCdkCode>([
        {
          ...code,
          amount: '7.123456',
          currency: 'USDT',
          kind: 'recharge',
          product: null,
          product_name: null,
        },
      ]);
    return page([]);
  });
  mount('recharge');
  await click('生成充值码');
  await input('单个充值金额', '7.123456');
  await click('生成并显示一次');
  const id = pendingId();
  leave();
  enabled = false;
  mount('recharge');
  await click('核对上次请求');
  await nextTick();
  expect(
    document
      .querySelector('[aria-label="开启充值码渠道"]')
      ?.getAttribute('aria-checked'),
  ).toBe('false');
  expect(button('生成充值码')).toBeUndefined();
  expect(button('已核对')?.disabled ?? true).toBe(true);
  expect(checks()).toHaveLength(0);
  const secret = 'BOT-' + 'A'.repeat(48);
  issued.resolve({
    data: {
      batch: code.batch,
      codes: [secret],
      count: 1,
      expires_at: null,
      kind: 'recharge',
    },
  });
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('••••••CAFE23'),
  );
  expect(checks()).toHaveLength(1);
  expect(checks()[0]?.[0].params).toMatchObject({
    bot: product.bot,
    kind: 'recharge',
    request_id: id,
  });
  expect(checks()[0]?.[0].params.product).toBeUndefined();
  expect(document.querySelector('[aria-label="一次性兑换码"]')).toBeNull();
  expect(document.body.textContent).not.toContain(secret);
  expect(pendingId()).toBe(id);
  await click('已核对');
  await click('确认清除');
  await vi.waitFor(() => expect(sessionStorage.length).toBe(0));
  expect(button('生成充值码')).toBeUndefined();
  expect(writes()).toHaveLength(1);
});

it('只在相同操作员、机器人、身份及用途下恢复，不允许并发覆盖或跨批清理', () => {
  const id = code.id;
  const newer = '22222222-2222-4222-8222-222222222222';
  const first = pendingCdk('16', 42, telegramBotId, product.id);
  const other = pendingCdk('16', 42, telegramBotId, product.id);
  expect(first.reserve(id, false)).toBe(true);
  expect(other.reserve(newer, false)).toBe(false);
  expect(other.reserve(id, true)).toBe(false);
  first.finish();
  expect(other.reserve(newer, false)).toBe(false);
  expect(other.read()).toBe(id);
  for (const item of [
    pendingCdk(undefined, 42, telegramBotId, product.id),
    pendingCdk('17', 42, telegramBotId, product.id),
    pendingCdk('16', 43, telegramBotId, product.id),
    pendingCdk('16', 42, '9007199254740994', product.id),
    pendingCdk('16', 42, telegramBotId, product.id + 1),
    pendingCdk('16', 42, telegramBotId),
  ]) {
    expect(item.read()).toBeNull();
  }
  expect(other.clear(id)).toBe(true);
  expect(other.reserve(newer, false)).toBe(true);
  other.finish();
  expect(first.clear(id)).toBe(false);
  expect(first.read()).toBe(newer);
});

it('异常存储值不能进入查询串或被新发码静默覆盖', () => {
  const marker = pendingCdk('16', 42, telegramBotId);
  expect(marker.reserve(code.id, false)).toBe(true);
  marker.finish();
  sessionStorage.setItem(sessionStorage.key(0)!, 'unexpected-data');
  expect(marker.read()).toBeUndefined();
  expect(marker.reserve(code.id, false)).toBe(false);
});
