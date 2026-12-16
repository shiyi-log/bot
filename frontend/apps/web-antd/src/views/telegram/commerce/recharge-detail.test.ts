import type { CommerceRecharge } from '#/api/commerce-recharges';

import { createApp, h, KeepAlive, nextTick, shallowRef } from 'vue';

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { button, click } from './commerce-test-helpers';
import RechargeDetail from './recharge-detail.vue';

const request = vi.hoisted(() => vi.fn());
const can = vi.hoisted(() => vi.fn());
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({ useAuthStore: () => ({ can }) }));

const pending: CommerceRecharge = {
  amount: null,
  block_number: null,
  block_timestamp: null,
  bot: 1,
  bot_name: '订单测试',
  created_at: '2026-12-13T16:00:00Z',
  credited_at: null,
  currency: 'TRX',
  display_status: '待到账',
  event_index: null,
  expected_amount: '10.000001',
  expires_at: '2026-12-13T16:30:00Z',
  is_automatic: true,
  notification: null,
  order_number: 'RC1234',
  receiving_address: 'T' + 'a'.repeat(33),
  requested_amount: '10',
  reviewed_at: null,
  status: 'pending',
  telegram_bot_id: '9007199254740995',
  telegram_user_id: '9007199254740996',
  tx_id: null,
};
const legacy = {
  ...pending,
  display_status: '待审核',
  expected_amount: null,
  expires_at: null,
  is_automatic: false,
  requested_amount: null,
  tx_id: 'b'.repeat(64),
};
const creditedAt = '2026-12-13T16:02:10Z';
const credited: CommerceRecharge = {
  ...pending,
  amount: pending.expected_amount,
  credited_at: creditedAt,
  display_status: '已入账',
  ledger: { amount: '10.000001', created_at: creditedAt, currency: 'TRX' },
  notification: {
    attempts: 0,
    balance: '100.000001',
    last_error: '',
    next_attempt_at: creditedAt,
    sent_at: null,
    status: 'pending',
  },
  status: 'credited',
};

const updated = vi.fn();
const body = () => document.body.textContent;
const amount = () =>
  document.querySelector('[aria-label="充值金额"]')?.textContent?.trim();
const copyButton = (label: string) =>
  document.querySelector<HTMLButtonElement>(`button[aria-label="${label}"]`);
let unmount: () => void;

async function mountDetail(target = pending) {
  const active = shallowRef(true);
  const open = shallowRef(true);
  const app = createApp(() =>
    open.value
      ? h(KeepAlive, null, () =>
          active.value
            ? h(RechargeDetail, {
                target,
                onClose: () => (open.value = false),
                onUpdated: updated,
              })
            : null,
        )
      : null,
  );
  app.mount(document.createElement('div'));
  unmount = () => app.unmount();
  await vi.advanceTimersByTimeAsync(0);
  return active;
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  can.mockImplementation((code: string) => code === 'commerce.recharges');
});

afterEach(() => {
  unmount();
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.useRealTimers();
  request.mockReset();
  updated.mockReset();
});

it('待到账显示精确应到账金额，刷新后优先显示实际入账金额并保留原金额', async () => {
  const order: CommerceRecharge = {
    ...pending,
    currency: 'USDT',
    expected_amount: '9007199254.740994',
    requested_amount: '9007199254.74',
  };
  request.mockResolvedValueOnce({ data: order }).mockResolvedValueOnce({
    data: {
      ...order,
      amount: '9007199254.740996',
      credited_at: creditedAt,
      display_status: '已入账',
      status: 'credited',
    },
  });
  await mountDetail(order);
  expect(amount()).toBe('9007199254.740994 USDT');
  expect(body()).toContain('待到账');
  expect(copyButton('复制交易哈希')).toBeNull();
  expect(document.querySelector('a[href*="/transaction/"]')).toBeNull();

  await vi.advanceTimersByTimeAsync(10_000);
  expect(amount()).toBe('9007199254.740996 USDT');
  expect(body()).toMatch(/已入账(?!金额)/);
  expect(body()).not.toContain('待到账');
  expect(body()).toContain('9007199254.74 USDT');
  expect(body()).toContain('9007199254.740994 USDT');
});

it('复制完整订单号、收款地址和交易哈希，交易链接指向对应的 TRONSCAN 记录', async () => {
  const writeText = vi
    .spyOn(navigator.clipboard, 'writeText')
    .mockResolvedValue(undefined);
  const order = {
    ...credited,
    order_number: 'RC0123456789ABCDEF0123',
    tx_id: '0123456789abcdef'.repeat(4),
  };
  request.mockResolvedValueOnce({ data: order });
  await mountDetail(order);
  const link = document.querySelector<HTMLAnchorElement>(
    `a[href="https://tronscan.org/#/transaction/${order.tx_id}"]`,
  );
  expect(link?.target).toBe('_blank');
  expect(link?.relList.contains('noopener')).toBe(true);
  expect(link?.relList.contains('noreferrer')).toBe(true);
  for (const [label, value] of [
    ['复制充值订单号', order.order_number],
    ['复制收款地址', order.receiving_address],
    ['复制交易哈希', order.tx_id],
  ] as const) {
    expect(body()).toContain(value);
    const copy = copyButton(label);
    expect(copy?.disabled, label).toBe(false);
    copy!.click();
    await nextTick();
    expect(writeText).toHaveBeenLastCalledWith(value);
  }
  expect(writeText).toHaveBeenCalledTimes(3);
  expect(request).toHaveBeenCalledTimes(1);
});

it('从待到账自动跟进到通知送达，展示入账流水后停止轮询', async () => {
  request
    .mockResolvedValueOnce({ data: pending })
    .mockResolvedValueOnce({ data: credited })
    .mockResolvedValueOnce({
      data: {
        ...credited,
        notification: { ...credited.notification, status: 'sending' },
      },
    })
    .mockResolvedValueOnce({
      data: {
        ...credited,
        notification: { ...credited.notification, status: 'sent' },
      },
    });
  await mountDetail();
  expect(body()).toContain('待到账');
  expect(body()).toContain('2026-12-14 00:00:00 +08:00');
  await vi.advanceTimersByTimeAsync(10_000);
  expect(body()).toContain('余额流水');
  expect(body()).toContain('待发送');
  await vi.advanceTimersByTimeAsync(10_000);
  expect(body()).toContain('发送中');
  await vi.advanceTimersByTimeAsync(10_000);
  expect(body()).toContain('已发送');
  await vi.advanceTimersByTimeAsync(60_000);
  expect(request).toHaveBeenCalledTimes(4);
  expect(updated).toHaveBeenCalledTimes(3);
});

it('查询失败后停止，手动刷新成功才恢复，隐藏页面暂停', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get');
  request
    .mockResolvedValueOnce({ data: pending })
    .mockRejectedValueOnce(new Error('请求失败'))
    .mockResolvedValue({ data: pending });
  await mountDetail();
  await vi.advanceTimersByTimeAsync(60_000);
  expect(body()).toContain('充值详情加载失败');
  expect(request).toHaveBeenCalledTimes(2);
  await click('刷新进度');
  await vi.advanceTimersByTimeAsync(10_000);
  expect(request).toHaveBeenCalledTimes(4);
  visibility.mockReturnValue('hidden');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.advanceTimersByTimeAsync(30_000);
  expect(request).toHaveBeenCalledTimes(4);
  visibility.mockReturnValue('visible');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.advanceTimersByTimeAsync(10_000);
  expect(request).toHaveBeenCalledTimes(5);
  expect(updated).not.toHaveBeenCalled();
});

it('连续手动刷新只读一次，下一次轮询从本次结果返回时算起', async () => {
  request.mockResolvedValue({ data: pending });
  await mountDetail();
  await vi.advanceTimersByTimeAsync(9000);
  const refresh = button('刷新进度')!;
  refresh.click();
  refresh.click();
  await vi.advanceTimersByTimeAsync(9999);
  expect(request).toHaveBeenCalledTimes(2);
  await vi.advanceTimersByTimeAsync(1);
  expect(request).toHaveBeenCalledTimes(3);
  expect(updated).not.toHaveBeenCalled();
});

it('过期后停止自动刷新，手动查询可显示晚确认的充值和缺失的流水', async () => {
  request
    .mockResolvedValueOnce({ data: pending })
    .mockResolvedValueOnce({
      data: { ...pending, display_status: '已过期', status: 'expired' },
    })
    .mockResolvedValueOnce({
      data: { ...credited, ledger: null, notification: null },
    });
  await mountDetail();
  await vi.advanceTimersByTimeAsync(60_000);
  expect(body()).toContain('已过期');
  expect(request).toHaveBeenCalledTimes(2);
  await click('刷新进度');
  await vi.advanceTimersByTimeAsync(60_000);
  expect(body()).toContain('未找到匹配的流水');
  expect(request).toHaveBeenCalledTimes(3);
});

it('历史申请不自动刷新，手动刷新拒绝同号但类型不同的回包', async () => {
  request
    .mockResolvedValueOnce({ data: legacy })
    .mockResolvedValueOnce({ data: credited });
  await mountDetail(legacy);
  await vi.advanceTimersByTimeAsync(60_000);
  expect(body()).toContain('待审核');
  expect(body()).toContain('历史申请');
  expect(amount() ?? '').not.toMatch(/\d/);
  expect(body()).not.toMatch(/应到账金额|已入账金额/);
  expect(button('审核到账申请')).toBeUndefined();
  expect(request).toHaveBeenCalledTimes(1);
  await click('刷新进度');
  await vi.advanceTimersByTimeAsync(60_000);
  expect(body()).toContain('与所选记录不一致');
  expect(request).toHaveBeenCalledTimes(2);
  expect(updated).not.toHaveBeenCalled();
});

it('确认审核时锁定详情，提交后立即更新列表，重读失败也不能重复提交', async () => {
  can.mockReturnValue(true);
  const rejected = { ...legacy, status: 'rejected', display_status: '已拒绝' };
  request
    .mockResolvedValueOnce({ data: legacy })
    .mockResolvedValueOnce({
      data: {
        ...legacy,
        historical_lookup: false,
        receipts: [],
        snapshot: 'a'.repeat(64),
      },
    })
    .mockResolvedValueOnce({ data: rejected })
    .mockRejectedValueOnce(new Error('读取超时'))
    .mockResolvedValueOnce({ data: legacy })
    .mockResolvedValueOnce({ data: rejected });
  await mountDetail(legacy);
  await click('审核到账申请');
  await click('拒绝申请');
  expect(button('关闭')?.disabled).toBe(true);
  expect(button('刷新进度')?.disabled).toBe(true);
  document.querySelector<HTMLInputElement>('input[type="checkbox"]')!.click();
  await nextTick();
  await click('确认拒绝');
  await vi.advanceTimersByTimeAsync(0);
  expect(updated).toHaveBeenCalledTimes(1);
  expect(body()).toContain('审核已提交');
  expect(button('审核到账申请')).toBeUndefined();
  await click('刷新进度');
  await vi.advanceTimersByTimeAsync(0);
  expect(body()).toContain('暂未读到处理结果');
  expect(button('审核到账申请')).toBeUndefined();
  await click('刷新进度');
  await vi.advanceTimersByTimeAsync(0);
  expect(body()).toContain('已拒绝');
  expect(updated).toHaveBeenCalledTimes(1);
  expect(
    request.mock.calls.filter(([config]) => config.method === 'POST'),
  ).toHaveLength(1);
});

it.each(['关闭', '失活'])(
  '%s时中止刷新，未完成的请求不重叠，迟到响应不触发列表更新',
  async (action) => {
    let finish!: (value: { data: CommerceRecharge }) => void;
    request.mockResolvedValueOnce({ data: pending }).mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    const active = await mountDetail();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(body()).toContain(pending.order_number);
    expect(request).toHaveBeenCalledTimes(2);
    if (action === '关闭') await click('关闭');
    else {
      active.value = false;
      await nextTick();
    }
    expect(request.mock.lastCall?.[0].signal.aborted).toBe(true);
    finish({ data: credited });
    await vi.advanceTimersByTimeAsync(30_000);
    expect(request).toHaveBeenCalledTimes(2);
    expect(updated).not.toHaveBeenCalled();
  },
);

it('编辑人工状态期间暂停充值轮询，取消不写入并恢复轮询', async () => {
  const order: CommerceRecharge = {
    ...pending,
    handling_status: 'unhandled',
    handling_version: 0,
  };
  can.mockImplementation((code: string) =>
    ['commerce.recharges', 'commerce.recharges.handle'].includes(code),
  );
  request.mockResolvedValue({ data: order });
  await mountDetail(order);
  await click('编辑状态');
  document
    .querySelectorAll<HTMLInputElement>('[aria-label="人工处理"] input')[1]!
    .click();
  await nextTick();
  expect(button('保存')?.disabled).toBe(false);
  expect(button('刷新进度')?.disabled).toBe(true);
  await vi.advanceTimersByTimeAsync(20_000);
  expect(request).toHaveBeenCalledTimes(1);
  await click('取消');
  expect(body()).toContain('未处理');
  await vi.advanceTimersByTimeAsync(10_000);
  expect(request).toHaveBeenCalledTimes(2);
  expect(
    request.mock.calls.every(([cfg]) => !cfg.method || cfg.method === 'GET'),
  ).toBe(true);
  expect(updated).not.toHaveBeenCalled();
});
