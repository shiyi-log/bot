import type { CommerceProduct } from '#/api/commerce-products';

import { createApp, nextTick, shallowRef } from 'vue';

import { afterEach, assert, beforeEach, expect, it, vi } from 'vitest';

import { button, choose, click, input } from './commerce-test-helpers';
import Products from './products.vue';

const request = vi.hoisted(() => vi.fn());
const allowed = shallowRef(true);
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: () => allowed.value,
    session: { user: { id: '7' } },
  }),
}));

const path = '/commerce/products/';
const product: CommerceProduct = {
  bot: 42,
  bot_name: '演示商城',
  currency: 'USDT',
  description: '按天计时',
  enabled: true,
  id: 9,
  name: '月度订阅',
  price: '9.99',
  stock: 5,
  subscription_days: 30,
  version: 'initial',
};
const detail = `${path}${product.id}/`;
const page = (results: unknown[]) => ({
  data: { count: results.length, next: null, previous: null, results },
});
const modal = () => document.querySelector('[role="dialog"]');
const field = (label: string) =>
  modal()?.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`);
const writes = () =>
  request.mock.calls
    .map(([config]) => config)
    .filter((config) => config.method);
let unmount: () => void;

function mountPage() {
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(Products);
  app.mount(host);
  unmount = () => app.unmount();
}

async function add() {
  mountPage();
  await click('添加商品');
  await choose('选择机器人', '演示商城 · #42');
  await input('商品名称', ' 新品 ');
  await input('单价', '9223372036854.775807');
}

async function selectKind(name: string) {
  const radio = [...document.querySelectorAll('[role="dialog"] label')]
    .find((label) => label.textContent?.trim() === name)
    ?.querySelector('input');
  assert(radio);
  radio.click();
  await nextTick();
}

beforeEach(() => {
  allowed.value = true;
  request.mockImplementation(({ url }) => {
    if (url === '/commerce/recharge-bots/')
      return page([{ id: product.bot, name: product.bot_name }]);
    if (url === detail) return { data: product };
    return page([product]);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  unmount();
  document.body.replaceChildren();
  request.mockReset();
});

it('没有 randomUUID 的调试环境能创建普通商品，机器人失效后可以保留草稿重选', async () => {
  vi.stubGlobal('crypto', {
    getRandomValues: crypto.getRandomValues.bind(crypto),
  });
  await add();
  request.mockRejectedValueOnce({
    isAxiosError: true,
    response: { status: 404, data: { detail: '机器人不存在' } },
  });
  await click('保存');
  await vi.waitFor(() =>
    expect(modal()?.textContent).toContain('机器人不存在'),
  );
  expect(field('商品名称')?.disabled).toBe(false);
  expect(writes()[0].data.request_id).toMatch(
    /^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/u,
  );
  request.mockResolvedValueOnce({ data: { ...product, subscription_days: 0 } });
  await click('保存');
  await vi.waitFor(() => expect(modal()).toBeNull());
  expect(writes()[1].data.request_id).not.toEqual(writes()[0].data.request_id);
});

it('添加订阅套餐保留精确价格，双击和超时重试共用一次创建请求', async () => {
  await add();
  await selectKind('订阅套餐');
  await input('每份订阅天数', '3650');
  const first = Promise.withResolvers<never>();
  request.mockReturnValueOnce(first.promise);
  const save = button('保存');
  assert(save);
  save.click();
  save.click();
  await nextTick();
  expect(writes()).toHaveLength(1);
  const body = writes()[0].data;
  expect(body).toEqual({
    bot: 42,
    currency: 'USDT',
    description: '',
    enabled: true,
    name: '新品',
    price: '9223372036854.775807',
    request_id: expect.stringMatching(
      /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/u,
    ),
    stock: null,
    subscription_days: 3650,
  });
  expect(writes()[0]).toMatchObject({ url: path, method: 'POST' });
  first.reject(new Error('超时'));
  await vi.waitFor(() => expect(field('商品名称')?.disabled).toBe(true));
  request
    .mockResolvedValueOnce({ data: { ...product, ...body } })
    .mockRejectedValueOnce(new Error());
  await click('重试原请求');
  await vi.waitFor(() => expect(button('重试')).toBeDefined());
  expect(writes()[1].data).toEqual(body);
  expect(modal()).toBeNull();
  await click('重试');
  expect(writes()).toHaveLength(2);
});

it('普通商品校验库存与金额，明确区分零库存、空库存和下架', async () => {
  await add();
  await selectKind('订阅套餐');
  for (const days of ['0', '1.5', '3651']) {
    await input('每份订阅天数', days);
    await click('保存');
    expect(modal()?.textContent).toContain('1 至 3650');
  }
  await selectKind('普通商品');
  for (const price of ['0', '1e5', '0.0000001', '9223372036854.775808']) {
    await input('单价', price);
    await click('保存');
    expect(modal()?.textContent).toContain('价格');
  }
  await input('单价', '0.000001');
  await choose('计价币种', 'TRX');
  await input('库存', '2147483648');
  await click('保存');
  expect(modal()?.textContent).toContain('2147483647');
  expect(writes()).toHaveLength(0);
  await input('库存', '0');
  const toggle = modal()?.querySelector<HTMLElement>('[aria-label="上架销售"]');
  assert(toggle);
  toggle.click();
  await nextTick();
  request.mockRejectedValueOnce({
    isAxiosError: true,
    response: { status: 400, data: { name: ['请核对商品名称'] } },
  });
  await click('保存');
  await vi.waitFor(() =>
    expect(modal()?.textContent).toContain('请核对商品名称'),
  );
  expect(field('商品名称')?.disabled).toBe(false);
  expect(writes()[0].data).toMatchObject({
    price: '0.000001',
    currency: 'TRX',
    stock: 0,
    subscription_days: 0,
    enabled: false,
  });
});

it('编辑时绑定最新机器人和版本，冲突保留草稿，刷新后用新库存继续', async () => {
  mountPage();
  await vi.waitFor(() => expect(button('编辑')).toBeDefined());
  const newer = { ...product, version: 'latest', stock: 2 };
  request.mockResolvedValueOnce({ data: newer });
  await click('编辑');
  await vi.waitFor(() => expect(field('库存')?.value).toBe('2'));
  expect(modal()?.textContent).toContain('演示商城 · #42');
  expect(modal()?.querySelector('[aria-label="选择机器人"]')).toBeNull();
  expect(
    modal()?.querySelector<HTMLInputElement>('[type="radio"]')?.disabled,
  ).toBe(true);
  await input('每份订阅天数', '45');
  request.mockRejectedValueOnce({
    isAxiosError: true,
    response: { status: 409, data: {} },
  });
  await click('保存');
  await vi.waitFor(() => expect(modal()?.textContent).toContain('库存已变化'));
  expect(writes()[0]).toMatchObject({
    method: 'PATCH',
    url: detail,
    data: {
      bot: product.bot,
      version: 'latest',
      subscription_days: 45,
      stock: 2,
    },
  });
  expect(writes()[0].data).not.toHaveProperty('request_id');
  expect(field('每份订阅天数')?.value).toBe('45');
  expect(button('保存')).toBeUndefined();
  const final = { ...product, version: 'sold', stock: 0 };
  request.mockResolvedValueOnce({ data: final });
  await click('重新加载');
  await vi.waitFor(() => expect(field('库存')?.value).toBe('0'));
  await input('库存', '');
  request.mockResolvedValueOnce({ data: { ...final, stock: null } });
  await click('保存');
  await vi.waitFor(() => expect(modal()).toBeNull());
  expect(writes()[1].data).toMatchObject({ version: 'sold', stock: null });
});

it('拒绝错配的详情，取消编辑后迟到响应不影响新草稿，撤权后拒绝保存', async () => {
  mountPage();
  await vi.waitFor(() => expect(button('编辑')).toBeDefined());
  request.mockResolvedValueOnce({ data: { ...product, bot: 52 } });
  await click('编辑');
  await vi.waitFor(() => expect(modal()?.textContent).toContain('不一致'));
  expect(button('保存')).toBeUndefined();
  const pending = Promise.withResolvers<{ data: CommerceProduct }>();
  request.mockReturnValueOnce(pending.promise);
  await click('重新加载');
  const signal = request.mock.lastCall?.[0].signal;
  await click('取消');
  expect(signal.aborted).toBe(true);
  await click('添加商品');
  await choose('选择机器人', '演示商城 · #42');
  await input('商品名称', '新草稿');
  await input('单价', '1');
  pending.resolve({ data: product });
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(field('商品名称')?.value).toBe('新草稿');
  const save = button('保存');
  assert(save);
  allowed.value = false;
  save.click();
  await nextTick();
  expect(writes()).toHaveLength(0);
  expect(modal()).toBeNull();
});
