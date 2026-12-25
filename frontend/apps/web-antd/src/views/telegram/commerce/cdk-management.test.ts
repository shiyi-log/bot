import type { CommerceCdkCode } from '#/api/commerce-cdks';
import type { CommerceProduct } from '#/api/commerce-products';

import { createApp, h, nextTick, shallowRef, type Component } from 'vue';

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { button, choose, click, input } from './commerce-test-helpers';
import CdkRechargeManager from './cdk-recharge-manager.vue';
import CdkGenerateDialog from './cdk-generate-dialog.vue';
import Products from './products.vue';

const request = vi.hoisted(() => vi.fn());
const permissions = shallowRef<string[]>([]);
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: (code: string) => permissions.value.includes(code),
    session: { user: { id: '55' } },
  }),
}));

const productPath = '/commerce/products/';
const settingsPath = '/commerce/cdk-bots/';
const cdkPath = '/commerce/cdks/';
const product: CommerceProduct = {
  bot: 42,
  bot_name: '测试商城',
  cdk_enabled: false,
  telegram_bot_id: '9007199254740993',
  currency: 'USDT',
  description: '',
  enabled: true,
  id: 7,
  name: '月度订阅',
  position: 1,
  price: '12.50',
  row: 1,
  sort_order: 0,
  stock: 4,
  subscription_days: 30,
  version: 'product-v1',
};
const code: CommerceCdkCode = {
  amount: '20.5',
  batch: 3,
  bot: 42,
  code_suffix: 'ABC123',
  created_at: '2026-12-20T01:00:00Z',
  currency: 'USDT',
  expires_at: null,
  id: '11111111-1111-4111-8111-111111111111',
  kind: 'recharge',
  product: null,
  product_name: null,
  redeemed_at: null,
  revoked_at: null,
  status: 'active',
  telegram_bot_id: '9007199254740993',
};
const productCode: CommerceCdkCode = {
  ...code,
  amount: null,
  currency: null,
  kind: 'product',
  product: product.id,
  product_name: product.name,
};
const page = <T>(results: T[], count = results.length) => ({
  data: { count, next: null, previous: null, results },
});
const settings = {
  bot: 42,
  recharge_enabled: true,
  telegram_bot_id: '9007199254740993',
};
const grants = [
  'commerce.products.manage',
  'commerce.orders.read',
  'commerce.orders',
];
let unmount: (() => void) | undefined;

function mount(component: Component, capabilities = grants) {
  permissions.value = capabilities;
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(component);
  app.mount(host);
  unmount = () => app.unmount();
}

afterEach(() => {
  unmount?.();
  unmount = undefined;
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  sessionStorage.clear();
  request.mockReset();
});

beforeEach(() => {
  permissions.value = grants;
});

it('商品页按商品开关控制生成入口，并将目标商品绑定到生成请求', async () => {
  let current = product;
  request.mockImplementation(({ url, method, data }) => {
    if (url === `${productPath}${current.id}/` && method === 'PATCH') {
      current = { ...current, ...data, version: 'product-v2' };
      return { data: current };
    }
    if (url === `${cdkPath}generate-product/`) {
      return {
        data: {
          batch: 3,
          codes: ['BOT-' + 'A'.repeat(48)],
          count: 1,
          expires_at: null,
          kind: 'product',
        },
      };
    }
    if (url === productPath) return page([current]);
    return page([]);
  });
  mount(Products);
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain(product.name),
  );
  expect(button('生成')?.disabled).toBe(true);
  const switcher = document.querySelector<HTMLButtonElement>(
    '[aria-label="商品码兑换 月度订阅"]',
  );
  expect(switcher).toBeTruthy();
  switcher!.click();
  await vi.waitFor(() => {
    const write = request.mock.calls.find(
      ([payload]) => payload.method === 'PATCH',
    )?.[0];
    expect(write?.data).toEqual({
      bot: 42,
      cdk_enabled: true,
      version: 'product-v1',
    });
  });
  await vi.waitFor(() => {
    expect(
      document.querySelector<HTMLButtonElement>(
        '[aria-label="商品码兑换 月度订阅"]',
      )?.disabled,
    ).toBe(false);
    expect(button('生成')?.disabled).toBe(false);
  });
  await click('生成');
  await click('生成并显示一次');
  await vi.waitFor(() =>
    expect(
      request.mock.calls.some(
        ([payload]) => payload.url === `${cdkPath}generate-product/`,
      ),
    ).toBe(true),
  );
  const submitted = request.mock.calls.find(
    ([payload]) => payload.url === `${cdkPath}generate-product/`,
  )?.[0];
  expect(submitted?.data).toMatchObject({
    bot: 42,
    telegram_bot_id: product.telegram_bot_id,
    product: 7,
    count: 1,
  });
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('只显示这一次'),
  );
});

it('生成成功只展示一次明文码并且不提供再次生成入口', async () => {
  permissions.value = ['commerce.products.manage'];
  request.mockResolvedValueOnce({
    data: {
      batch: 3,
      codes: ['BOT-' + 'A'.repeat(48)],
      count: 1,
      expires_at: null,
      kind: 'product',
    },
  });
  mount({
    components: { CdkGenerateDialog },
    template:
      '<CdkGenerateDialog :bot="42" telegram-bot-id="9007199254740993" :product="product" kind="product" />',
    setup: () => ({ product }),
  });
  await click('生成并显示一次');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('只显示这一次'),
  );
  expect(
    document.querySelector<HTMLTextAreaElement>('[aria-label="一次性兑换码"]')
      ?.value,
  ).toContain('BOT-' + 'A'.repeat(48));
  expect(button('生成并显示一次')).toBeUndefined();
  expect(request.mock.calls[0]?.[0]).toMatchObject({
    method: 'POST',
    url: `${cdkPath}generate-product/`,
    data: { bot: 42, product: 7, count: 1 },
  });
  expect(request.mock.calls[0]?.[0].data.request_id).toMatch(
    /^[0-9a-f-]{36}$/u,
  );
});

it('超时后仅按原请求号与商品核对批次，已发码不允许再提交', async () => {
  request
    .mockRejectedValueOnce(new Error('timeout'))
    .mockResolvedValueOnce(page([productCode]));
  mount({
    components: { CdkGenerateDialog },
    template:
      '<CdkGenerateDialog :bot="42" telegram-bot-id="9007199254740993" :product="product" kind="product" />',
    setup: () => ({ product }),
  });
  await click('生成并显示一次');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('已查到 1 个'),
  );
  const original = request.mock.calls[0]?.[0].data;
  expect(request.mock.calls[1]?.[0]).toMatchObject({
    url: cdkPath,
    params: {
      bot: 42,
      product: 7,
      kind: 'product',
      request_id: original.request_id,
    },
  });
  expect(button('生成并显示一次')).toBeUndefined();
  expect(button('重试原请求')).toBeUndefined();
  expect(button('作废')).toBeDefined();
  expect(document.body.textContent).toContain('批次 #3');
});

it('充值码页绑定机器人、生成请求并展示状态和作废确认', async () => {
  request.mockImplementation(({ url }) => {
    if (url === `${settingsPath}42/settings/`) return { data: settings };
    if (url === cdkPath) return page([code]);
    if (url === `${cdkPath}${code.id}/revoke/`)
      return { data: { ...code, status: 'revoked' } };
    if (url === `${cdkPath}generate-recharge/`) {
      return {
        data: {
          batch: 4,
          codes: ['BOT-' + 'D'.repeat(48)],
          count: 1,
          expires_at: null,
          kind: 'recharge',
        },
      };
    }
    return { data: {} };
  });
  mount({
    components: { CdkRechargeManager },
    template:
      '<CdkRechargeManager :bot="42" telegram-bot-id="9007199254740993" />',
  });
  await vi.waitFor(() => expect(document.body.textContent).toContain('ABC123'));
  expect(document.body.textContent).toContain('未兑换');
  expect(document.body.textContent).not.toContain('BOT-');
  await click('作废');
  await click('确认作废');
  await vi.waitFor(() =>
    expect(
      request.mock.calls.some(
        ([payload]) => payload.url === `${cdkPath}${code.id}/revoke/`,
      ),
    ).toBe(true),
  );
  expect(
    request.mock.calls.find(
      ([payload]) => payload.url === `${cdkPath}${code.id}/revoke/`,
    )?.[0].data,
  ).toEqual({ bot: 42 });
  await click('生成充值码');
  await input('单个充值金额', '20.50');
  await click('生成并显示一次');
  await vi.waitFor(() =>
    expect(
      request.mock.calls.some(
        ([payload]) => payload.url === `${cdkPath}generate-recharge/`,
      ),
    ).toBe(true),
  );
  const submitted = request.mock.calls.find(
    ([payload]) => payload.url === `${cdkPath}generate-recharge/`,
  )?.[0];
  expect(submitted?.data).toMatchObject({
    bot: 42,
    amount: '20.50',
    currency: 'USDT',
    count: 1,
  });
});

it('只读权限可查看末尾掩码，不能读取设置、生成或作废', async () => {
  request.mockResolvedValue(page([code]));
  mount(
    {
      components: { CdkRechargeManager },
      template:
        '<CdkRechargeManager :bot="42" telegram-bot-id="9007199254740993" />',
    },
    ['commerce.orders.read'],
  );
  await vi.waitFor(() => expect(document.body.textContent).toContain('ABC123'));
  expect(document.body.textContent).toContain('••••••ABC123');
  expect(button('作废')).toBeUndefined();
  expect(button('生成充值码')).toBeUndefined();
  expect(
    request.mock.calls.every(
      ([payload]) => payload.url !== `${settingsPath}42/settings/`,
    ),
  ).toBe(true);
});

it('离开当前 bot 后不展示迟到的明文生成结果', async () => {
  const issued = Promise.withResolvers<{ data: object }>();
  permissions.value = ['commerce.products.manage'];
  request.mockReturnValue(issued.promise);
  const host = document.createElement('div');
  document.body.append(host);
  const bot = shallowRef(42);
  const app = createApp({
    setup: () => () =>
      h(CdkGenerateDialog, {
        bot: bot.value,
        telegramBotId: product.telegram_bot_id,
        product,
        kind: 'product',
      }),
  });
  app.mount(host);
  unmount = () => app.unmount();
  await click('生成并显示一次');
  bot.value = 43;
  await nextTick();
  const codeText = 'BOT-' + 'B'.repeat(48);
  issued.resolve({
    data: {
      batch: 4,
      codes: [codeText],
      count: 1,
      expires_at: null,
      kind: 'product',
    },
  });
  await nextTick();
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(document.body.textContent).not.toContain(codeText);
});

it('充值码金额先校验再提交，字段按十进制字符串发送', async () => {
  request.mockResolvedValueOnce({
    data: {
      batch: 5,
      codes: ['BOT-' + 'C'.repeat(48)],
      count: 1,
      expires_at: null,
      kind: 'recharge',
    },
  });
  mount(
    {
      components: { CdkGenerateDialog },
      template:
        '<CdkGenerateDialog :bot="42" telegram-bot-id="9007199254740993" kind="recharge" />',
    },
    ['commerce.orders'],
  );
  const submit = button('生成并显示一次');
  expect(submit?.disabled).toBe(false);
  await input('单个充值金额', '20.500001');
  await click('生成并显示一次');
  const sent = request.mock.calls[0]?.[0];
  expect(sent).toMatchObject({
    method: 'POST',
    url: `${cdkPath}generate-recharge/`,
    data: { bot: 42, amount: '20.500001', currency: 'USDT', count: 1 },
  });
});

it('商品码关闭后仍可管理，按商品、状态与请求号查询，拒绝其他商品的响应', async () => {
  request.mockImplementation(({ url, params }) => {
    if (url === productPath) return page([product]);
    if (params.status === 'expired') {
      return page([
        { ...productCode, product: product.id + 1, code_suffix: 'FFBBAA' },
      ]);
    }
    return page([productCode]);
  });
  mount(Products);
  await click('管理');
  await vi.waitFor(() => expect(document.body.textContent).toContain('ABC123'));
  expect(button('生成')?.disabled).toBe(true);
  expect(request.mock.lastCall?.[0]).toMatchObject({
    url: cdkPath,
    params: { bot: 42, kind: 'product', product: 7, page: 1, page_size: 50 },
  });
  const before = request.mock.calls.length;
  await input('发码请求编号', 'BOT-' + 'F'.repeat(48));
  await click('查询');
  expect(document.body.textContent).toContain('不要输入兑换码');
  expect(request.mock.calls).toHaveLength(before);
  await input('发码请求编号', code.id);
  await click('查询');
  expect(request.mock.lastCall?.[0].params.request_id).toBe(code.id);
  await choose('商品码状态', '已过期');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('与当前机器人或商品不一致'),
  );
  expect(document.body.textContent).not.toContain('FFBBAA');
  expect(document.body.textContent).not.toContain('ABC123');
  expect(button('作废')).toBeUndefined();
});

it('商品码作废时只写选中机器人的记录，冲突后重读并保留错误提示', async () => {
  let redeemed = false;
  request.mockImplementation(({ url, method }) => {
    if (url === productPath) return page([product]);
    if (method === 'POST') {
      redeemed = true;
      throw {
        isAxiosError: true,
        response: { status: 409, data: { detail: '该码已经兑换。' } },
      };
    }
    return page([
      redeemed ? { ...productCode, status: 'redeemed' } : productCode,
    ]);
  });
  mount(Products);
  await click('管理');
  await click('作废');
  await click('确认作废');
  await vi.waitFor(() => expect(document.body.textContent).toContain('已兑换'));
  expect(document.body.textContent).toContain('该码已经兑换。');
  expect(button('作废')).toBeUndefined();
  expect(
    request.mock.calls.filter(([payload]) => payload.method === 'POST'),
  ).toEqual([
    [
      expect.objectContaining({
        url: cdkPath + productCode.id + '/revoke/',
        data: { bot: 42 },
      }),
    ],
  ]);
});

it('充值码超时后在核对请求失败时禁止重试，查无结果才原样重放', async () => {
  request
    .mockRejectedValueOnce(new Error('network timeout'))
    .mockRejectedValueOnce(new Error('temporary outage'))
    .mockResolvedValueOnce(page([]))
    .mockResolvedValueOnce({
      data: {
        batch: 3,
        codes: ['BOT-' + 'F'.repeat(48)],
        count: 1,
        expires_at: null,
        kind: 'recharge',
      },
    });
  mount({
    components: { CdkGenerateDialog },
    template:
      '<CdkGenerateDialog :bot="42" telegram-bot-id="9007199254740993" kind="recharge" />',
  });
  await input('单个充值金额', '9223372036854.775808');
  await click('生成并显示一次');
  expect(request).not.toHaveBeenCalled();
  await input('单个充值金额', '9223372036854.775807');
  await click('生成并显示一次');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('加载失败'),
  );
  expect(button('重试原请求')).toBeUndefined();
  await click('刷新');
  await click('重试原请求');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('只显示这一次'),
  );
  expect(request.mock.calls[0]?.[0].data).toEqual(
    request.mock.calls[3]?.[0].data,
  );
  expect(request.mock.calls[3]?.[0].data).toMatchObject({
    bot: 42,
    telegram_bot_id: product.telegram_bot_id,
    amount: '9223372036854.775807',
    currency: 'USDT',
  });
});

it('发码时机器人身份变更触发冲突，列表为空也不再重放', async () => {
  request
    .mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 409, data: { detail: '机器人身份已变化' } },
    })
    .mockResolvedValueOnce(page([]));
  mount({
    components: { CdkGenerateDialog },
    template:
      '<CdkGenerateDialog :bot="42" telegram-bot-id="9007199254740993" kind="recharge" />',
  });
  await input('单个充值金额', '1.2');
  await click('生成并显示一次');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('暂未查到该批次'),
  );
  expect(document.body.textContent).toContain('机器人身份已变化');
  expect(button('重试原请求')).toBeUndefined();
  expect(button('生成并显示一次')).toBeUndefined();
});

it('切换机器人后不应用迟到的充值渠道写入，启用请求须绑定 Telegram 身份', async () => {
  const current = shallowRef(42);
  const write = Promise.withResolvers<{ data: object }>();
  request.mockImplementation(({ url, method }) => {
    if (method === 'PUT') return write.promise;
    if (url === cdkPath) return page([]);
    return {
      data: {
        bot: current.value,
        recharge_enabled: false,
        telegram_bot_id:
          current.value === 42 ? '9007199254740993' : '9007199254740994',
      },
    };
  });
  mount({
    setup: () => () =>
      h(CdkRechargeManager, {
        bot: current.value,
        telegramBotId:
          current.value === 42 ? '9007199254740993' : '9007199254740994',
      }),
  });
  const toggle = () =>
    document.querySelector<HTMLButtonElement>('[aria-label="开启充值码渠道"]');
  await vi.waitFor(() => expect(toggle()).toBeTruthy());
  toggle()!.click();
  await nextTick();
  expect(request.mock.lastCall?.[0]).toMatchObject({
    method: 'PUT',
    url: settingsPath + '42/settings/',
    data: { recharge_enabled: true, telegram_bot_id: '9007199254740993' },
  });
  current.value = 43;
  await vi.waitFor(() => expect(toggle()?.disabled).toBe(false));
  write.resolve({ data: settings });
  await nextTick();
  await nextTick();
  expect(button('生成充值码')).toBeUndefined();
  expect(toggle()?.getAttribute('aria-checked')).toBe('false');
});

it('数量和期限是否合法在生成前校验，连续点击只提交一次', async () => {
  const response = Promise.withResolvers<{ data: object }>();
  request.mockReturnValue(response.promise);
  mount({
    components: { CdkGenerateDialog },
    template:
      '<CdkGenerateDialog :bot="42" telegram-bot-id="9007199254740993" :product="product" kind="product" />',
    setup: () => ({ product }),
  });
  for (const invalid of ['0', '501', '1.1', '1e2']) {
    await input('生成数量', invalid);
    await click('生成并显示一次');
    expect(document.body.textContent).toContain('生成数量应为');
  }
  await input('生成数量', '2');
  await input('过期时间', '2001-01-01T00:00');
  await click('生成并显示一次');
  expect(document.body.textContent).toContain('过期时间须晚于');
  expect(request).not.toHaveBeenCalled();
  const future = '2099-01-01T00:00';
  await input('过期时间', future);
  const send = button('生成并显示一次')!;
  send.click();
  send.click();
  await nextTick();
  expect(request).toHaveBeenCalledOnce();
  expect(request.mock.lastCall?.[0].data).toMatchObject({
    count: 2,
    expires_at: new Date(future).toISOString(),
  });
  permissions.value = [];
  await nextTick();
  response.resolve({
    data: {
      batch: 12,
      count: 2,
      kind: 'product',
      expires_at: future,
      codes: ['BOT-' + 'A'.repeat(48), 'BOT-' + 'B'.repeat(48)],
    },
  });
  await nextTick();
  expect(document.querySelector('[aria-label="一次性兑换码"]')).toBeNull();
});

it.each([
  ['已换绑', { telegram_bot_id: '9007199254740994' }, '机器人身份已变化'],
  ['已解绑', { telegram_bot_id: null }, '机器人身份已变化'],
  ['旧版响应', {}, '未返回机器人身份'],
] as const)(
  '同一本地编号下的 %s 设置不能用于展示或发码',
  async (_, identity, warning) => {
    request.mockImplementation(({ url }) =>
      url === cdkPath
        ? page([code])
        : { data: { bot: 42, recharge_enabled: true, ...identity } },
    );
    mount({
      components: { CdkRechargeManager },
      template:
        '<CdkRechargeManager :bot="42" telegram-bot-id="9007199254740993" />',
    });
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain(warning),
    );
    expect(document.body.textContent).toContain('ABC123');
    expect(document.querySelector('[aria-label="开启充值码渠道"]')).toBeNull();
    expect(button('生成充值码')).toBeUndefined();
    expect(request.mock.calls.every(([payload]) => !payload.method)).toBe(true);
  },
);

it.each(['换绑后的响应', '409 冲突'])(
  '充值码开关写回遇到 %s，关闭写入并要求重新选择机器人',
  async (caseName) => {
    const reload = vi.fn();
    request.mockImplementation(({ url, method }) => {
      if (url === cdkPath) return page([]);
      if (method === 'PUT') {
        if (caseName === '409 冲突')
          throw { isAxiosError: true, response: { status: 409, data: {} } };
        return { data: { ...settings, telegram_bot_id: '9007199254740994' } };
      }
      return { data: { ...settings, recharge_enabled: false } };
    });
    mount({
      components: { CdkRechargeManager },
      setup: () => ({ reload }),
      template:
        '<CdkRechargeManager :bot="42" telegram-bot-id="9007199254740993" @reload="reload" />',
    });
    const toggle = () =>
      document.querySelector<HTMLButtonElement>(
        '[aria-label="开启充值码渠道"]',
      );
    await vi.waitFor(() => expect(toggle()).toBeTruthy());
    toggle()!.click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('机器人身份已变化'),
    );
    expect(toggle()).toBeNull();
    expect(button('生成充值码')).toBeUndefined();
    await click('重新选择机器人');
    expect(reload).toHaveBeenCalledOnce();
    expect(
      request.mock.calls.filter(([payload]) => payload.method === 'PUT'),
    ).toHaveLength(1);
  },
);

it('会话存储写入失败时不发码，也不退回仅在内存中记录', async () => {
  vi.stubGlobal('sessionStorage', {
    getItem: () => null,
    setItem: () => {
      throw new Error('quota');
    },
  });
  mount({
    components: { CdkGenerateDialog },
    template:
      '<CdkGenerateDialog :bot="42" telegram-bot-id="9007199254740993" kind="recharge" />',
  });
  await input('单个充值金额', '2.000001');
  await click('生成并显示一次');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('请检查当前标签页的会话存储'),
  );
  expect(request).not.toHaveBeenCalled();
  expect(button('生成并显示一次')).toBeUndefined();
});

it('首次明确拒绝与收到有效明文后都清理本批编号，提交前已写入且不留明文', async () => {
  const stored: (null | string)[] = [];
  const secret = 'BOT-' + 'E'.repeat(48);
  request.mockImplementation(() => {
    stored.push(sessionStorage.getItem(sessionStorage.key(0)!));
    if (stored.length === 1)
      throw {
        isAxiosError: true,
        response: { status: 400, data: { detail: '请修改输入' } },
      };
    return {
      data: {
        batch: 13,
        codes: [secret],
        count: 1,
        expires_at: null,
        kind: 'recharge',
      },
    };
  });
  mount({
    components: { CdkGenerateDialog },
    template:
      '<CdkGenerateDialog :bot="42" telegram-bot-id="9007199254740993" kind="recharge" />',
  });
  await input('单个充值金额', '5');
  await click('生成并显示一次');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('请修改输入'),
  );
  expect(sessionStorage.length).toBe(0);
  await input('单个充值金额', '6');
  await click('生成并显示一次');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('只显示这一次'),
  );
  expect(stored).toEqual(
    request.mock.calls.map(([req]) => req.data.request_id),
  );
  expect(stored[0]).not.toBe(stored[1]);
  expect(sessionStorage.length).toBe(0);
});

it.each(['product', 'recharge'] as const)(
  '%s 过期时间仅填写一部分时禁止发码，主动清空后才可生成永久码',
  async (kind) => {
    request.mockResolvedValue({
      data: {
        batch: 14,
        codes: ['BOT-' + 'D'.repeat(48)],
        count: 1,
        expires_at: null,
        kind,
      },
    });
    mount({
      setup: () => () =>
        h(CdkGenerateDialog, {
          bot: product.bot,
          telegramBotId: product.telegram_bot_id,
          kind,
          product: kind === 'product' ? product : undefined,
        }),
    });
    if (kind === 'recharge') await input('单个充值金额', '1');
    const expiry = document.querySelector<HTMLInputElement>(
      '[aria-label="过期时间"]',
    )!;
    // happy-dom 无法模拟分段日期输入。浏览器在未填完时保留空值并报告 badInput。
    const native = expiry.validity;
    Object.defineProperty(expiry, 'validity', {
      configurable: true,
      value: { badInput: true, valid: false },
    });
    expect(expiry.value).toBe('');
    await click('生成并显示一次');
    expect(document.body.textContent).toContain('请填写完整的过期时间');
    expect(request).not.toHaveBeenCalled();
    expect(sessionStorage.length).toBe(0);
    Object.defineProperty(expiry, 'validity', {
      configurable: true,
      value: native,
    });
    await input('过期时间', '2099-01-01T00:00');
    await input('过期时间', '');
    await click('生成并显示一次');
    expect(request).toHaveBeenCalledOnce();
    expect(request.mock.lastCall?.[0].data).not.toHaveProperty('expires_at');
  },
);

it('无需改动输入，重新提交时仍要按当前时间判断过期', async () => {
  request.mockRejectedValue({
    isAxiosError: true,
    response: { status: 400, data: { detail: '请重试' } },
  });
  mount({
    components: { CdkGenerateDialog },
    template:
      '<CdkGenerateDialog :bot="42" telegram-bot-id="9007199254740993" kind="recharge" />',
  });
  const future = '2099-01-01T00:00';
  await input('单个充值金额', '1');
  await input('过期时间', future);
  await click('生成并显示一次');
  await vi.waitFor(() => expect(document.body.textContent).toContain('请重试'));
  expect(request.mock.lastCall?.[0].data.expires_at).toBe(
    new Date(future).toISOString(),
  );
  const now = vi.spyOn(Date, 'now').mockReturnValue(new Date(future).getTime());
  try {
    button('生成并显示一次')!.click();
    await nextTick();
  } finally {
    now.mockRestore();
  }
  expect(document.body.textContent).toContain('过期时间须晚于');
  expect(request).toHaveBeenCalledOnce();
});
