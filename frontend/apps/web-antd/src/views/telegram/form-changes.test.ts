import type { Component } from 'vue';

import type { BotSettings } from '#/api/bot-settings';

import { createApp, nextTick } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { afterEach, expect, it, vi } from 'vitest';

import Settings from './settings/index.vue';
import TronAddresses from './tron-addresses/index.vue';

const tronApi = vi.hoisted(() => ({
  createTronAddressApi: vi.fn(),
  getTronAddressesApi: vi.fn(),
  getTronAlertsApi: vi.fn(),
  updateTronAddressApi: vi.fn(),
}));
const settingsApi = vi.hoisted(() => ({
  getBotSettingsApi: vi.fn(),
  updateBotSettingsApi: vi.fn(),
}));
vi.mock('#/api/request', () => ({ requestClient: {} }));
vi.mock('#/api/tron', () => tronApi);
vi.mock('#/api/bot-settings', () => settingsApi);
vi.mock('#/store', () => ({
  useAuthStore: () => ({ can: () => true, moduleEnabled: () => true }),
}));
vi.mock('./settings/runtime-connections.vue', () => ({ default: () => null }));

let unmount: (() => void) | undefined;

afterEach(() => {
  unmount?.();
  unmount = undefined;
  document.body.replaceChildren();
  vi.resetAllMocks();
});

async function mountPage(component: Component, path = '/') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        component,
        name: component === Settings ? 'TelegramBotSettings' : 'TronAddresses',
        path: '/',
      },
    ],
  });
  await router.push(path);
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(component).use(router);
  app.mount(host);
  unmount = () => app.unmount();
  return router;
}

function button(text: string) {
  const found = [...document.querySelectorAll('button')].find(
    (item) => item.textContent?.replaceAll(/\s+/gu, '') === text,
  );
  if (!found) throw new Error(`找不到按钮 ${text}`);
  return found;
}

function input(label: string) {
  const field = [...document.querySelectorAll('label')].find(
    (item) => item.textContent?.trim() === label,
  );
  const element = field
    ?.closest('.ant-form-item')
    ?.querySelector<HTMLInputElement | HTMLTextAreaElement>('input, textarea');
  if (!element) throw new Error(`找不到输入框 ${label}`);
  return element;
}

async function type(label: string, value: string) {
  const element = input(label);
  element.value = value;
  element.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();
}

it('编辑地址备注时不恢复其他人停用的监控，新增地址仍提交完整字段', async () => {
  const record = {
    address: 'TExample',
    enabled: true,
    id: 7,
    label: '旧备注',
    status: 'pending',
  };
  tronApi.getTronAddressesApi.mockImplementation(async () => ({
    count: 1,
    results: [record],
  }));
  tronApi.getTronAlertsApi.mockResolvedValue({ count: 0, results: [] });
  await mountPage(TronAddresses);
  await vi.waitFor(() => expect(button('编辑')).toBeDefined());
  button('编辑').click();
  await vi.waitFor(() => expect(input('备注').value).toBe('旧备注'));
  record.enabled = false;
  await type('备注', ' 新备注 ');
  button('保存').click();
  await vi.waitFor(() =>
    expect(tronApi.updateTronAddressApi).toHaveBeenCalledExactlyOnceWith(7, {
      label: '新备注',
    }),
  );

  await vi.waitFor(() =>
    expect(document.querySelector('tbody')?.textContent).toContain('已停用'),
  );
  button('新增地址').click();
  await vi.waitFor(() => expect(input('TRON 地址').disabled).toBe(false));
  await type('TRON 地址', ' TAnother ');
  button('保存').click();
  await vi.waitFor(() =>
    expect(tronApi.createTronAddressApi).toHaveBeenCalledExactlyOnceWith({
      address: 'TAnother',
      enabled: true,
      label: '',
    }),
  );
});

it('资源变动区分采样和参考交易，兼容无交易的旧数据并可同时展开前后明细', async () => {
  const sample = {
    address_label: ' ',
    alert_type: 'resource_changed',
    created_at: '2026-12-13T10:30:09',
    current_value: {
      energy_limit: 34_292_609,
      energy_used: 3,
      free_net_limit: 600,
    },
    previous_value: {
      energy_limit: 34_292_609,
      energy_used: 0,
      free_net_limit: 600,
    },
  };
  const hash = 'ab'.repeat(32);
  tronApi.getTronAddressesApi.mockResolvedValue({ count: 0, results: [] });
  tronApi.getTronAlertsApi.mockResolvedValue({
    count: 2,
    results: [
      {
        ...sample,
        address_label: '归集地址',
        id: 2,
        previous_sampled_at: '2026-12-13T10:29:02',
        sample_transaction: {
          block_number: 12_345,
          block_timestamp: '2026-12-13T10:15:04',
          tx_id: hash,
        },
        sampled_at: '2026-12-13T10:30:02',
      },
      { ...sample, id: 1 },
    ],
  });
  await mountPage(TronAddresses, '/?tab=alerts');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('归集地址'),
  );
  const rows = document.querySelectorAll(
    '.ant-tabs-tabpane-active tbody tr[data-row-key]',
  );
  const text = rows[0]?.textContent;
  for (const value of [
    '上次采样',
    '10:29:02',
    '本次采样',
    '10:30:02',
    '10:30:09',
    '最近确认交易（仅供参考）',
    '12345',
    '10:15:04',
    hash,
    '能量上限：34,292,609',
    '已用能量：0',
    '已用能量：3',
  ]) {
    expect(text).toContain(value);
  }
  expect(text).not.toContain('energy_');
  expect(rows[1]?.textContent).toContain('未设置备注');
  expect(rows[1]?.textContent).toContain('未关联单笔交易');
  expect(rows[1]?.textContent).not.toContain(hash);
  button('展开明细').click();
  await nextTick();
  expect(rows[0]?.textContent?.match(/免费带宽上限：600/gu)).toHaveLength(2);
  button('收起明细').click();
  await nextTick();
  expect(rows[0]?.textContent).not.toContain('免费带宽上限');
});

it('变动提醒展示 TRC10 转账并原样保留代币编号和大额数量', async () => {
  tronApi.getTronAddressesApi.mockResolvedValue({ count: 0, results: [] });
  tronApi.getTronAlertsApi.mockResolvedValue({
    count: 1,
    results: [
      {
        alert_type: 'trc10_transfer',
        block_number: 87_530,
        block_timestamp: '2026-12-13T10:16:00',
        current_value: { amount_raw: '9007199254740993', token_id: '1000088' },
        id: 8,
        previous_value: {},
        tx_id: 'chain-tx',
      },
    ],
  });
  await mountPage(TronAddresses);
  const tab = [...document.querySelectorAll<HTMLElement>('[role="tab"]')].find(
    (item) => item.textContent?.trim() === '变动提醒',
  );
  expect(tab).toBeDefined();
  tab?.click();
  await vi.waitFor(() => {
    const body = document.querySelector('.ant-tabs-tabpane-active tbody');
    expect(body?.textContent).toContain('TRC10 转账');
    expect(body?.textContent).toContain('87530');
    expect(body?.textContent).toContain('10:16:00');
    expect(body?.textContent).toContain('chain-tx');
    expect(body?.textContent).not.toContain('仅供参考');
    expect(body?.textContent).toContain('代币编号');
    expect(body?.textContent).toContain('1000088');
    expect(body?.textContent).toContain('9007199254740993');
  });
});

it('USDT 提案仅作预警，冻结事件单独展示执行交易并保留提案证据', async () => {
  const submission = 'bc'.repeat(32);
  const execution = 'ad'.repeat(32);
  const common = {
    address_value: 'TTarget',
    block_number: 87_530,
    block_timestamp: '2026-12-13T10:16:00',
    current_value: {
      contract_address: 'TUsdt',
      multisig_address: 'TMultisig',
      proposal_id: '9007199254740993',
      submission_tx_id: submission,
      target_address: 'TTarget',
    },
    previous_value: {},
  };
  tronApi.getTronAddressesApi.mockResolvedValue({ count: 0, results: [] });
  tronApi.getTronAlertsApi.mockResolvedValue({
    count: 3,
    results: [
      {
        ...common,
        id: 1,
        alert_type: 'usdt_freeze_proposed',
        tx_id: submission,
      },
      { ...common, id: 2, alert_type: 'usdt_frozen', tx_id: execution },
      {
        ...common,
        id: 3,
        alert_type: 'usdt_frozen',
        tx_id: 'invalid-id',
        current_value: {
          ...common.current_value,
          proposal_id: null,
          submission_tx_id: null,
        },
      },
    ],
  });
  await mountPage(TronAddresses, '/?tab=alerts');
  const rows = await vi.waitFor(() => {
    const found = document.querySelectorAll(
      '.ant-tabs-tabpane-active tbody tr[data-row-key]',
    );
    expect(found).toHaveLength(3);
    return found;
  });
  const proposal = rows[0]?.textContent;
  expect(proposal).toContain('USDT 冻结提案（预警）');
  expect(proposal).toContain('不保证执行');
  expect(proposal).toContain('提案提交交易 ID');
  expect(proposal).not.toContain('已冻结');
  expect(proposal?.split(submission)).toHaveLength(2);
  const frozen = rows[1]?.textContent;
  for (const value of [
    'USDT 已冻结',
    'AddedBlackList',
    '冻结执行交易 ID',
    'USDT 合约地址：TUsdt',
    '管理员多签地址：TMultisig',
    '目标地址：TTarget',
    '提案编号：9007199254740993',
    `提案提交交易 ID：${submission}`,
  ]) {
    expect(frozen).toContain(value);
  }
  for (const [index, tx] of [submission, execution].entries()) {
    const row = rows[index];
    expect(row?.querySelector('a')?.getAttribute('href')).toBe(
      `https://tronscan.org/#/transaction/${tx}`,
    );
    expect(row?.textContent).not.toMatch(/TRX|仅供参考|地址已冻结/u);
  }
  expect(rows[2]?.textContent).toContain('提案编号：未记录');
  expect(rows[2]?.textContent).not.toContain('提案提交交易 ID');
  expect(rows[2]?.textContent).toContain('invalid-id');
  expect(rows[2]?.querySelector('a')).toBeNull();
});

it('从 URL 恢复提案筛选，改选已冻结后忽略迟到的提案响应，重置只清除筛选', async () => {
  let resolveProposal!: (value: unknown) => void;
  const proposal = new Promise((resolve) => {
    resolveProposal = resolve;
  });
  tronApi.getTronAddressesApi.mockResolvedValue({ count: 0, results: [] });
  tronApi.getTronAlertsApi
    .mockReturnValueOnce(proposal)
    .mockResolvedValueOnce({ count: 0, results: [] })
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValue({ count: 0, results: [] });
  const router = await mountPage(
    TronAddresses,
    '/?tab=alerts&alert_type=usdt_freeze_proposed',
  );
  expect(tronApi.getTronAlertsApi).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({ alert_type: 'usdt_freeze_proposed', page: 1 }),
  );
  const pane = document.querySelector('.ant-tabs-tabpane-active');
  expect(pane?.textContent).toContain('USDT 冻结提案（预警）');
  pane
    ?.querySelector('.ant-select-selector')
    ?.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
  const option = await vi.waitFor(() => {
    const found = [
      ...document.querySelectorAll<HTMLElement>('.ant-select-item-option'),
    ].find((el) => el.textContent?.includes('USDT 已冻结'));
    if (!found) throw new Error('找不到 USDT 已冻结选项');
    return found;
  });
  option.click();
  await vi.waitFor(() => {
    expect(router.currentRoute.value.query.alert_type).toBe('usdt_frozen');
    expect(pane?.textContent).toContain('未找到符合条件的提醒');
  });
  expect(tronApi.getTronAlertsApi).toHaveBeenLastCalledWith(
    expect.objectContaining({ alert_type: 'usdt_frozen', page: 1 }),
  );
  resolveProposal({
    count: 1,
    results: [{ id: 1, alert_type: 'usdt_freeze_proposed' }],
  });
  await proposal;
  await nextTick();
  expect(pane?.textContent).toContain('未找到符合条件的提醒');
  button('重置').click();
  await vi.waitFor(() =>
    expect(pane?.textContent).toContain('提醒加载失败，请刷新重试'),
  );
  expect(router.currentRoute.value.query).toEqual({ tab: 'alerts' });
  expect(tronApi.getTronAlertsApi).toHaveBeenCalledTimes(3);
  await router.replace('/?tab=alerts&alert_type=constructor');
  await vi.waitFor(() => expect(pane?.textContent).toContain('暂无变动提醒'));
  expect(tronApi.getTronAlertsApi).toHaveBeenLastCalledWith(
    expect.objectContaining({ alert_type: undefined, page: 1 }),
  );
});

const legacySettings = {
  telegram_api_hash_configured: true,
  telegram_api_hash_preview: '***',
  telegram_api_id: '123',
  tron_api_key_configured: false,
  tron_api_key_preview: '',
  tron_api_key_previews: [],
  tron_api_key_source: null,
  tron_api_url: 'https://example.test/',
  tron_monitor_enabled: true,
  tron_poll_interval: 30,
  updated_at: null,
};
const settings: BotSettings = {
  ...legacySettings,
  tron_default_bandwidth_threshold: '30',
  tron_default_energy_threshold: '9007199254740993',
};

function saveButton(section: 'telegram' | 'tron') {
  const field = section === 'telegram' ? 'Telegram API ID' : 'TRON API 地址';
  const save = input(field)
    .closest('form')
    ?.querySelector<HTMLButtonElement>('button[type="submit"]');
  if (!save) throw new Error(`找不到 ${section} 的保存按钮`);
  return save;
}

it('TRON 环境变量只提示密钥来源，保存设置和追加密钥均不提交变量名', async () => {
  const fromEnvironment = {
    ...settings,
    tron_api_key_configured: true,
    tron_api_key_env_var: 'CUSTOM_TRON_KEY',
    tron_api_key_previews: ['env***key'],
    tron_api_key_source: 'environment',
  };
  const updated = { ...fromEnvironment, tron_api_url: 'https://node.test' };
  settingsApi.getBotSettingsApi.mockResolvedValue(fromEnvironment);
  settingsApi.updateBotSettingsApi
    .mockResolvedValueOnce(updated)
    .mockResolvedValueOnce({
      ...updated,
      tron_api_key_previews: ['syn***key'],
      tron_api_key_source: 'stored',
    });
  await mountPage(Settings);
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('来自环境变量的 TRON API Key'),
  );
  expect(document.body.textContent).toContain('env***key');
  expect(document.body.textContent).not.toContain('API Key 环境变量');
  expect(
    [...document.querySelectorAll('input')].map((field) => field.value),
  ).not.toContain('CUSTOM_TRON_KEY');
  await type('TRON API 地址', updated.tron_api_url);
  saveButton('tron').click();
  await vi.waitFor(() => expect(saveButton('tron').disabled).toBe(true));
  await type('新增 TRON API Key', 'synthetic-key');
  saveButton('tron').click();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('已保存的 TRON API Key'),
  );
  expect(document.body.textContent).toContain('syn***key');
  expect(document.body.textContent).not.toContain('env***key');
  expect(settingsApi.updateBotSettingsApi.mock.calls).toEqual([
    [{ tron_api_url: updated.tron_api_url }],
    [{ tron_api_key_append: 'synthetic-key' }],
  ]);
});

it('默认资源阈值保留整数精度，每次只提交改动项并按回包更新', async () => {
  const saved = {
    ...settings,
    tron_default_bandwidth_threshold: '20',
    tron_default_energy_threshold: '9223372036854775807',
  };
  settingsApi.getBotSettingsApi.mockResolvedValue(settings);
  settingsApi.updateBotSettingsApi
    .mockResolvedValueOnce(saved)
    .mockResolvedValueOnce({ ...saved, tron_default_bandwidth_threshold: '0' });
  await mountPage(Settings);
  await vi.waitFor(() =>
    expect(input('默认能量阈值').value).toBe('9007199254740993'),
  );
  expect(input('默认带宽阈值').value).toBe('30');
  await type('默认能量阈值', '9223372036854775807');
  saveButton('tron').click();
  await vi.waitFor(() => expect(input('默认带宽阈值').value).toBe('20'));
  expect(saveButton('tron').disabled).toBe(true);
  await type('默认带宽阈值', '0');
  saveButton('tron').click();
  await vi.waitFor(() => expect(saveButton('tron').disabled).toBe(true));
  expect(input('默认带宽阈值').value).toBe('0');
  expect(settingsApi.updateBotSettingsApi.mock.calls).toEqual([
    [{ tron_default_energy_threshold: '9223372036854775807' }],
    [{ tron_default_bandwidth_threshold: '0' }],
  ]);
});

it('设置保存时后端未确认新阈值，显示提示且不误报成功', async () => {
  settingsApi.getBotSettingsApi.mockResolvedValue(settings);
  settingsApi.updateBotSettingsApi.mockResolvedValue(legacySettings);
  await mountPage(Settings);
  await vi.waitFor(() => expect(input('默认带宽阈值').value).toBe('30'));
  await type('默认带宽阈值', '500');
  saveButton('tron').click();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('后端未确认新的资源阈值'),
  );
  expect(document.body.textContent).not.toContain('设置已保存');
  expect(input('默认带宽阈值').disabled).toBe(true);
});

it.each(['', '01', '-1', '1.5', '1e3', '9223372036854775808'])(
  '拒绝非法的默认资源阈值「%s」，不提交设置',
  async (value) => {
    settingsApi.getBotSettingsApi.mockResolvedValue(settings);
    await mountPage(Settings);
    await vi.waitFor(() => expect(input('默认带宽阈值').value).toBe('30'));
    await type('默认带宽阈值', value);
    saveButton('tron').click();
    await vi.waitFor(() =>
      expect(
        input('默认带宽阈值').closest('.ant-form-item')?.textContent,
      ).toContain(value ? '请输入 0 至 9223372036854775807' : '请输入默认阈值'),
    );
    expect(settingsApi.updateBotSettingsApi).not.toHaveBeenCalled();
  },
);

it('运行设置按首次加载和每次保存的回包比较，追加密钥不覆盖监控配置', async () => {
  const saved = { ...settings, tron_monitor_enabled: false };
  settingsApi.getBotSettingsApi.mockResolvedValue(legacySettings);
  settingsApi.updateBotSettingsApi
    .mockResolvedValueOnce(saved)
    .mockResolvedValueOnce({ ...saved, tron_monitor_enabled: true });
  await mountPage(Settings);
  await vi.waitFor(() => expect(input('Telegram API ID').value).toBe('123'));
  expect(input('默认能量阈值').value).toBe('1');
  expect(input('默认带宽阈值').value).toBe('1');
  expect(input('默认能量阈值').disabled).toBe(true);
  expect(input('默认带宽阈值').disabled).toBe(true);
  expect(document.body.textContent).toContain('当前后端尚不支持默认资源阈值');
  expect(saveButton('tron').disabled).toBe(true);
  await type('Telegram API ID', '321');
  await type('Telegram API ID', '123');
  expect(saveButton('telegram').disabled).toBe(true);
  await type('新增 TRON API Key', ' synthetic-key ');
  saveButton('tron').click();
  await vi.waitFor(() =>
    expect(settingsApi.updateBotSettingsApi).toHaveBeenCalledExactlyOnceWith({
      tron_api_key_append: 'synthetic-key',
    }),
  );
  expect(input('新增 TRON API Key').value).toBe('');
  expect(saveButton('tron').disabled).toBe(true);
  const toggle = document.querySelector<HTMLButtonElement>(
    'button[aria-label="启用 TRON 地址监控"]',
  );
  expect(toggle?.getAttribute('aria-checked')).toBe('false');
  toggle?.click();
  await nextTick();
  saveButton('tron').click();
  await vi.waitFor(() =>
    expect(settingsApi.updateBotSettingsApi).toHaveBeenLastCalledWith({
      tron_monitor_enabled: true,
    }),
  );
});

it('设置保存失败保留输入，重试只写新凭据，主动清空时提交空值', async () => {
  settingsApi.getBotSettingsApi.mockResolvedValue(settings);
  settingsApi.updateBotSettingsApi
    .mockRejectedValueOnce(new Error('写入失败'))
    .mockResolvedValue(settings);
  await mountPage(Settings);
  await vi.waitFor(() => expect(input('Telegram API ID').value).toBe('123'));
  await type('Telegram API Hash', 'synthetic-hash');
  saveButton('telegram').click();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('设置保存失败'),
  );
  expect(input('Telegram API Hash').value).toBe('synthetic-hash');
  saveButton('telegram').click();
  await vi.waitFor(() => expect(input('Telegram API Hash').value).toBe(''));
  expect(settingsApi.updateBotSettingsApi.mock.calls).toEqual([
    [{ telegram_api_hash: 'synthetic-hash' }],
    [{ telegram_api_hash: 'synthetic-hash' }],
  ]);

  await type('Telegram API Hash', 'discarded');
  await type('Telegram API Hash', '');
  await type('Telegram API ID', '');
  saveButton('telegram').click();
  await vi.waitFor(() =>
    expect(settingsApi.updateBotSettingsApi).toHaveBeenLastCalledWith({
      telegram_api_hash: '',
      telegram_api_id: '',
    }),
  );
});

it('每张卡片独立校验和保存，其他卡片的未提交字段和凭据原样保留', async () => {
  settingsApi.getBotSettingsApi.mockResolvedValue(settings);
  settingsApi.updateBotSettingsApi
    .mockResolvedValueOnce({
      ...settings,
      telegram_api_id: '456',
      tron_default_bandwidth_threshold: '2',
    })
    .mockResolvedValueOnce({
      ...settings,
      tron_default_bandwidth_threshold: '5',
    });
  await mountPage(Settings);
  await vi.waitFor(() => expect(input('Telegram API ID').value).toBe('123'));
  expect(document.body.textContent).not.toContain('重新加载');
  expect(
    saveButton('telegram').closest('.settings-section')?.textContent,
  ).toContain('Telegram API');
  expect(
    saveButton('tron').closest('.settings-section')?.textContent,
  ).toContain('TRON 监控');
  await type('默认带宽阈值', '-1');
  await type('新增 TRON API Key', 'synthetic-tron');
  expect(saveButton('telegram').disabled).toBe(true);
  await type('Telegram API ID', '456');
  saveButton('telegram').click();
  await vi.waitFor(() => expect(saveButton('telegram').disabled).toBe(true));
  expect(input('默认带宽阈值').value).toBe('-1');
  expect(input('新增 TRON API Key').value).toBe('synthetic-tron');
  await type('默认带宽阈值', '5');
  await type('Telegram API Hash', 'synthetic-hash');
  await type('Telegram API ID', 'bad-id');
  saveButton('tron').click();
  await vi.waitFor(() => expect(input('新增 TRON API Key').value).toBe(''));
  expect(input('Telegram API Hash').value).toBe('synthetic-hash');
  expect(input('Telegram API ID').value).toBe('bad-id');
  expect(saveButton('telegram').disabled).toBe(false);
  expect(settingsApi.updateBotSettingsApi.mock.calls).toEqual([
    [{ telegram_api_id: '456' }],
    [
      {
        tron_api_key_append: 'synthetic-tron',
        tron_default_bandwidth_threshold: '5',
      },
    ],
  ]);
});

it('两张卡片同时保存、回包乱序时只应用本卡片的回包', async () => {
  settingsApi.getBotSettingsApi.mockResolvedValue(settings);
  let finishTelegram!: (settings: BotSettings) => void;
  const waiting = new Promise<BotSettings>((resolve) => {
    finishTelegram = resolve;
  });
  settingsApi.updateBotSettingsApi
    .mockReturnValueOnce(waiting)
    .mockResolvedValueOnce({
      ...settings,
      tron_default_bandwidth_threshold: '7',
    });
  await mountPage(Settings);
  await vi.waitFor(() => expect(input('Telegram API ID').value).toBe('123'));
  await type('Telegram API ID', '456');
  saveButton('telegram').click();
  await vi.waitFor(() =>
    expect(settingsApi.updateBotSettingsApi).toHaveBeenCalledTimes(1),
  );
  expect(input('默认带宽阈值').disabled).toBe(false);
  await type('默认带宽阈值', '7');
  saveButton('tron').click();
  await vi.waitFor(() => expect(saveButton('tron').disabled).toBe(true));
  finishTelegram({ ...settings, telegram_api_id: '456' });
  await vi.waitFor(() =>
    expect(document.querySelectorAll('[role="status"]')).toHaveLength(2),
  );
  expect(input('Telegram API ID').value).toBe('456');
  expect(input('默认带宽阈值').value).toBe('7');
  expect(saveButton('telegram').disabled).toBe(true);
  expect(saveButton('tron').disabled).toBe(true);
});

it('初次加载失败只显示重试，重试恢复后卡片中均无重新加载入口', async () => {
  settingsApi.getBotSettingsApi
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(settings);
  await mountPage(Settings);
  await vi.waitFor(() => expect(button('重试')).toBeDefined());
  button('重试').click();
  await vi.waitFor(() => expect(input('Telegram API ID').value).toBe('123'));
  expect(document.body.textContent).not.toContain('重新加载');
  expect(document.body.textContent).not.toContain('重试');
});
