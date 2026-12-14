import type {
  ReviewOptions,
  ReviewReceipt,
} from '#/api/commerce-recharge-review';
import type { CommerceRecharge } from '#/api/commerce-recharges';

import { createApp, h, nextTick } from 'vue';

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { button, click, input } from './commerce-test-helpers';
import RechargeDetail from './recharge-detail.vue';

const request = vi.hoisted(() => vi.fn());
const can = vi.hoisted(() => vi.fn());
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({ useAuthStore: () => ({ can }) }));

const target = {
  bot: 12,
  order_number: 'RCL123',
  receiving_address: 'T' + 'b'.repeat(33),
  telegram_bot_id: '9007199254740993',
  telegram_user_id: '9007199254740995',
  tx_id: 'ab'.repeat(32),
};
const record: CommerceRecharge = {
  ...target,
  amount: null,
  block_number: null,
  block_timestamp: null,
  bot_name: '测试商店',
  created_at: '2026-12-10T10:00:00Z',
  credited_at: null,
  currency: '',
  display_status: '待审核',
  event_index: null,
  expected_amount: null,
  expires_at: null,
  is_automatic: false,
  notification: null,
  requested_amount: null,
  reviewed_at: null,
  status: 'pending',
};
const receipt: ReviewReceipt = {
  amount: '9007199254.740991',
  block_number: '9007199254740997',
  block_timestamp: '2026-12-10T11:00:00Z',
  contract_address: '',
  currency: 'TRX',
  event_index: 0,
  from_address: 'T' + 'a'.repeat(33),
  snapshot: 'receipt-snapshot',
  to_address: target.receiving_address,
};
const preview: ReviewOptions = {
  ...target,
  historical_lookup: false,
  receipts: [receipt],
  snapshot: 'claim-snapshot',
};
const reviewPath = `/commerce/recharges/${target.order_number}/review/`;
const reviewed = {
  ...record,
  display_status: '已入账',
  reviewed_at: '2026-12-10T12:00:00Z',
  status: 'credited',
};
const updated = vi.fn();
const body = () => document.body.textContent;
let unmount: () => void;

function mount() {
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp({
    render: () => h(RechargeDetail, { target: record, onUpdated: updated }),
  });
  app.mount(host);
  unmount = () => app.unmount();
}

async function check(type: 'checkbox' | 'radio') {
  const node = await vi.waitFor(() => {
    const result = document.querySelector<HTMLInputElement>(
      `input[type="${type}"]`,
    );
    if (!result || result.disabled) throw new Error('选项不可用');
    return result;
  });
  node.click();
  await nextTick();
}

beforeEach(() => {
  can.mockReturnValue(true);
  request.mockResolvedValueOnce({ data: record });
});

afterEach(() => {
  unmount();
  document.body.replaceChildren();
  request.mockReset();
  can.mockReset();
  updated.mockReset();
});

it('没有审核权限时只读，不请求凭证', async () => {
  can.mockImplementation((name: string) => name === 'commerce.recharges');
  mount();
  await vi.waitFor(() => expect(body()).toContain(target.tx_id));
  expect(button('审核到账申请')).toBeUndefined();
  expect(request).toHaveBeenCalledTimes(1);
});

it('核对指定凭证并二次确认后仅提交一次，成功后重读订单和刷新列表', async () => {
  let finish!: (value: { data: typeof reviewed }) => void;
  request
    .mockResolvedValueOnce({ data: preview })
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    )
    .mockResolvedValueOnce({ data: reviewed });
  mount();
  await click('审核到账申请');
  await vi.waitFor(() => expect(body()).toContain(receipt.amount));
  expect(body()).toContain(receipt.from_address);
  expect(body()).toContain(receipt.block_number);
  expect(body()).toContain('2026-12-10 19:00:00 +08:00');
  expect(request.mock.lastCall?.[0]).toMatchObject({
    url: reviewPath,
    params: { bot: target.bot },
  });
  expect(button('核对入账')?.disabled).toBe(true);
  await check('radio');
  await click('核对入账');
  expect(body()).toContain('我已核验链上实际到账及申请人归属');
  expect(body()).toContain(`${receipt.amount} TRX`);
  expect(button('确认入账')?.disabled).toBe(true);
  expect(button('关闭')?.disabled).toBe(true);
  expect(button('刷新进度')?.disabled).toBe(true);
  await check('checkbox');
  const submit = button('确认入账')!;
  submit.click();
  submit.click();
  await nextTick();
  expect(request).toHaveBeenCalledTimes(3);
  expect(request.mock.lastCall?.[0].method).toBe('POST');
  expect(request.mock.lastCall?.[0].url).toBe(reviewPath);
  expect(request.mock.lastCall?.[0].data).toEqual({
    bot: target.bot,
    decision: 'confirm',
    event_index: 0,
    snapshot: receipt.snapshot,
    verified: true,
  });
  finish({ data: reviewed });
  await vi.waitFor(() => expect(body()).toContain('已入账'));
  expect(updated).toHaveBeenCalledTimes(1);
  expect(button('审核到账申请')).toBeUndefined();
  expect(request).toHaveBeenCalledTimes(4);
});

it('无凭证时只允许拒绝，返回核对后不能沿用之前的确认', async () => {
  const rejected = {
    ...reviewed,
    display_status: '已拒绝',
    status: 'rejected',
  };
  request
    .mockResolvedValueOnce({ data: { ...preview, receipts: [] } })
    .mockResolvedValueOnce({ data: rejected })
    .mockResolvedValueOnce({ data: rejected });
  mount();
  await click('审核到账申请');
  await click('拒绝申请');
  expect(body()).toContain('余额不变');
  await check('checkbox');
  await click('返回核对');
  expect(button('核对入账')?.disabled).toBe(true);
  await click('拒绝申请');
  expect(button('确认拒绝')?.disabled).toBe(true);
  await check('checkbox');
  await click('确认拒绝');
  await vi.waitFor(() => expect(body()).toContain('已拒绝'));
  expect(request.mock.calls[2]?.[0].data).toEqual({
    bot: target.bot,
    decision: 'reject',
    snapshot: preview.snapshot,
    verified: true,
  });
});

it('历史索引先查后选，换索引后清除旧选择，拒绝错误归属回包', async () => {
  const legacy = { ...preview, historical_lookup: true };
  request
    .mockResolvedValueOnce({ data: { ...legacy, receipts: [] } })
    .mockResolvedValueOnce({ data: legacy })
    .mockResolvedValueOnce({
      data: { ...legacy, telegram_user_id: '11', receipts: [] },
    });
  mount();
  await click('审核到账申请');
  await vi.waitFor(() => expect(button('查找凭证')).toBeDefined());
  await input('历史合约索引', '2147483648');
  expect(button('查找凭证')?.disabled).toBe(true);
  await input('历史合约索引', '0');
  await click('查找凭证');
  await check('radio');
  expect(request.mock.lastCall?.[0].params).toEqual({
    bot: target.bot,
    event_index: 0,
  });
  expect(button('核对入账')?.disabled).toBe(false);
  await input('历史合约索引', '5');
  expect(button('核对入账')?.disabled).toBe(true);
  await click('查找凭证');
  await vi.waitFor(() => expect(body()).toContain('凭证与当前申请不一致'));
  expect(button('拒绝申请')).toBeUndefined();
  expect(request.mock.calls.every(([config]) => !config.method)).toBe(true);
});

it('提交超时后禁止重用旧表单，重新读取时显示服务器最终状态', async () => {
  request
    .mockResolvedValueOnce({ data: preview })
    .mockRejectedValueOnce(new Error('超时'))
    .mockResolvedValueOnce({ data: reviewed });
  mount();
  await click('审核到账申请');
  await check('radio');
  await click('核对入账');
  await check('checkbox');
  await click('确认入账');
  await vi.waitFor(() => expect(body()).toContain('未能确认审核结果'));
  expect(button('审核到账申请')).toBeUndefined();
  expect(button('确认入账')).toBeUndefined();
  await click('刷新进度');
  await vi.waitFor(() => expect(body()).toContain('已入账'));
  expect(
    request.mock.calls.filter(([config]) => config.method === 'POST'),
  ).toHaveLength(1);
});
