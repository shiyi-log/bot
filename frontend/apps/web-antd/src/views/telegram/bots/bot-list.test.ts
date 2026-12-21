import type { RechargeAddress } from '#/api/commerce-recharges';
import type { TelegramBot } from '#/api/telegram-bots';

import { createApp, nextTick } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { afterEach, expect, it, vi } from 'vitest';

import { BotApiError } from '#/api/bot-api-error';

import BotList from './index.vue';

const api = vi.hoisted(() => ({
  cloneTelegramBotApi: vi.fn(),
  createTelegramBotApi: vi.fn(),
  deleteTelegramBotApi: vi.fn(),
  getTelegramBotsApi: vi.fn(),
  updateTelegramBotApi: vi.fn(),
}));
const recharge = vi.hoisted(() => ({
  getRechargeAddressApi: vi.fn(),
  saveRechargeAddressApi: vi.fn(),
}));
const auth = vi.hoisted(() => ({
  can: vi.fn((_key: string) => true),
  moduleEnabled: vi.fn((_key: string) => true),
}));
vi.mock('#/api/request', () => ({ requestClient: {} }));
vi.mock('#/api/telegram-bots', () => api);
vi.mock('#/api/commerce-recharges', () => recharge);
vi.mock('#/store', () => ({ useAuthStore: () => auth }));

const path = '/admin/telegram-bots';
const bot: TelegramBot = {
  id: 3,
  name: '测试机器人',
  button_count: 5,
  clone_count: 0,
  clone_enabled: true,
  cloned_from: null,
  created_at: '',
  credential_configured: true,
  credential_source: 'stored',
  enabled: true,
  inline_buttons_visible: true,
  reply_keyboard_visible: true,
  telegram_id: '9007199254740993',
  token_env_var: null,
  updated_at: '',
  username: 'example_bot',
  welcome_enabled: true,
  welcome_message: '欢迎',
};

const fetcher = vi.fn<typeof fetch>();
let unmount: (() => void) | undefined;

async function mountList(results = [bot]) {
  vi.stubGlobal('fetch', fetcher);
  api.getTelegramBotsApi.mockResolvedValue({
    count: results.length,
    next: null,
    previous: null,
    results,
  });
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ component: BotList, path }],
  });
  await router.push(path);
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(BotList).use(router);
  app.mount(host);
  unmount = () => app.unmount();
  return { host, router };
}

afterEach(() => {
  unmount?.();
  unmount = undefined;
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

function labels(scope: ParentNode) {
  return [...scope.querySelectorAll('button')].map((item) =>
    item.textContent?.replaceAll(/\s+/gu, ''),
  );
}

function button(label: string, scope: ParentNode = document) {
  const result = [...scope.querySelectorAll('button')].find(
    (item) => item.textContent?.replaceAll(/\s+/gu, '') === label,
  );
  if (!result) throw new Error(`找不到按钮 ${label}`);
  return result;
}

async function openEditor(host: HTMLElement, action = '编辑') {
  (await vi.waitFor(() => button(action, host))).click();
  return vi.waitFor(() => {
    const dialog = button('保存机器人').closest<HTMLElement>('[role="dialog"]');
    if (!dialog) throw new Error('未打开机器人表单');
    return dialog;
  });
}

it('全权限下行内只保留启停、编辑、克隆和删除，按钮数为纯文本', async () => {
  const { host } = await mountList([bot, { ...bot, id: 4, enabled: false }]);
  await vi.waitFor(() => {
    const rows = [...host.querySelectorAll('tbody tr[data-row-key]')];
    expect(rows).toHaveLength(2);
    for (const [index, row] of rows.entries()) {
      expect(labels(row)).toEqual([
        index === 0 ? '停止' : '启动',
        '编辑',
        '克隆',
        '删除',
      ]);
      const count = [...row.querySelectorAll('td')].find(
        (cell) => cell.textContent?.trim() === '5',
      );
      expect(count).toBeDefined();
      expect(count?.querySelector('button, a, [role="button"]')).toBeNull();
    }
  });
  expect(fetcher).not.toHaveBeenCalled();
  expect(recharge.getRechargeAddressApi).not.toHaveBeenCalled();
});

it('编辑时按需打开客服和充值设置，独立保存收款并保留机器人草稿', async () => {
  const address: RechargeAddress = {
    bot: bot.id,
    telegram_bot_id: String(bot.telegram_id),
    address: `T${'a'.repeat(33)}`,
    enabled: true,
  };
  recharge.getRechargeAddressApi.mockResolvedValue(address);
  recharge.saveRechargeAddressApi.mockResolvedValue({
    ...address,
    enabled: false,
  });
  fetcher
    .mockResolvedValueOnce(
      Response.json({
        authenticated: false,
        local_access: true,
        csrf_token: 'local',
      }),
    )
    .mockResolvedValueOnce(
      Response.json({
        admin_chat_ids: ['42'],
        telegram_bot_id: bot.telegram_id,
      }),
    );
  const { host, router } = await mountList();
  const editor = await openEditor(host);
  expect(labels(editor)).toEqual(
    expect.arrayContaining(['客服设置', '充值设置']),
  );
  expect(fetcher).not.toHaveBeenCalled();
  expect(recharge.getRechargeAddressApi).not.toHaveBeenCalled();
  const draft = editor.querySelector<HTMLInputElement>(
    'input[placeholder="例如：主服务机器人"]',
  );
  if (!draft) throw new Error('找不到机器人名称');
  draft.value = '未保存的名称';
  draft.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();

  button('客服设置', editor).click();
  const support = await vi.waitFor(() => {
    const dialog =
      button('保存客服设置').closest<HTMLElement>('[role="dialog"]');
    if (!dialog) throw new Error('未打开客服设置');
    expect(dialog).not.toBe(editor);
    expect(
      dialog.querySelector<HTMLTextAreaElement>(
        'textarea:not([aria-hidden="true"])',
      )?.value,
    ).toBe('42');
    return dialog;
  });
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([
    '/api/private-support/session/',
    '/api/private-support/bots/3/settings/',
  ]);
  expect(recharge.getRechargeAddressApi).not.toHaveBeenCalled();
  const close = support.querySelector<HTMLButtonElement>('.ant-modal-close');
  if (!close) throw new Error('找不到客服设置关闭按钮');
  close.click();
  await nextTick();
  expect(draft.value).toBe('未保存的名称');

  button('充值设置', editor).click();
  const payment = await vi.waitFor(() => {
    const input = document.querySelector<HTMLInputElement>(
      'input[aria-label="TRON 主网收款地址"]',
    );
    expect(input?.value).toBe(address.address);
    const dialog = input?.closest<HTMLElement>('[role="dialog"]');
    if (!dialog) throw new Error('未打开收款设置');
    expect(dialog).not.toBe(editor);
    return dialog;
  });
  expect(recharge.getRechargeAddressApi).toHaveBeenCalledExactlyOnceWith(
    bot.id,
    expect.any(AbortSignal),
  );
  expect(payment.textContent).toContain(String(bot.telegram_id));
  const enabled = payment.querySelector<HTMLButtonElement>(
    'button[aria-label="启用收款"]',
  );
  if (!enabled) throw new Error('找不到收款开关');
  enabled.click();
  await nextTick();
  button('核对设置', payment).click();
  await nextTick();
  expect(recharge.saveRechargeAddressApi).not.toHaveBeenCalled();
  button('确认保存', payment).click();
  await vi.waitFor(() =>
    expect(recharge.saveRechargeAddressApi).toHaveBeenCalledExactlyOnceWith(
      address,
      { address: address.address, enabled: false },
    ),
  );
  expect(router.currentRoute.value.fullPath).toBe(path);
  expect(api.updateTelegramBotApi).not.toHaveBeenCalled();
  expect(draft.value).toBe('未保存的名称');
  button('保存机器人', editor).click();
  await vi.waitFor(() =>
    expect(api.updateTelegramBotApi).toHaveBeenCalledExactlyOnceWith(bot.id, {
      name: '未保存的名称',
    }),
  );
});

it('新增机器人时没有客服和充值设置入口', async () => {
  const { host } = await mountList([]);
  const editor = await openEditor(host, '新增机器人');
  expect(labels(editor)).not.toContain('客服设置');
  expect(labels(editor)).not.toContain('充值设置');
  expect(fetcher).not.toHaveBeenCalled();
  expect(recharge.getRechargeAddressApi).not.toHaveBeenCalled();
});

it.each([
  ['can', 'support.manage', '充值设置', '客服设置'],
  ['can', 'commerce.orders', '客服设置', '充值设置'],
  ['moduleEnabled', 'support', '充值设置', '客服设置'],
  ['moduleEnabled', 'recharge', '客服设置', '充值设置'],
] as const)(
  '关闭 %s 下的 %s 后只保留 %s',
  async (check, key, visible, hidden) => {
    auth[check].mockImplementation((item) => item !== key);
    const { host } = await mountList();
    const editor = await openEditor(host);
    expect(labels(editor)).toContain(visible);
    expect(labels(editor)).not.toContain(hidden);
    expect(fetcher).not.toHaveBeenCalled();
    expect(recharge.getRechargeAddressApi).not.toHaveBeenCalled();
  },
);

it('未绑定 Telegram 身份时禁用充值设置且不读取收款地址', async () => {
  const { host } = await mountList([{ ...bot, telegram_id: null }]);
  const editor = await openEditor(host);
  const action = button('充值设置', editor);
  expect(action.disabled).toBe(true);
  action.click();
  await nextTick();
  expect(recharge.getRechargeAddressApi).not.toHaveBeenCalled();
  expect(
    document.querySelector('input[aria-label="TRON 主网收款地址"]'),
  ).toBeNull();
});

it('停用相关模块后仍可管理机器人，关闭按钮、克隆和客服入口', async () => {
  auth.moduleEnabled.mockImplementation(
    (key) =>
      !['buttons', 'support', 'clone', 'welcome', 'recharge'].includes(key),
  );
  const { host } = await mountList();
  const editor = await openEditor(host);
  const row = host.querySelector('tbody');
  if (!row) throw new Error('找不到机器人列表');
  expect(row.textContent).toContain('测试机器人');
  expect(row.textContent).toContain('模块停用');
  expect(labels(row)).toEqual(['停止', '编辑', '删除']);
  expect(labels(editor)).not.toContain('客服设置');
  expect(labels(editor)).not.toContain('充值设置');
});

it('首次加载失败时显示页内错误，通过刷新恢复列表', async () => {
  api.getTelegramBotsApi.mockRejectedValueOnce(
    new BotApiError(503, '服务暂时不可用。'),
  );
  const { host } = await mountList([]);
  await vi.waitFor(() => {
    const alert = host.querySelector('[role="alert"]');
    expect(alert?.textContent).toContain('加载机器人列表失败');
    expect(alert?.textContent).toContain('服务暂时不可用。');
    expect(host.querySelector('table')).toBeNull();
  });
  expect(api.getTelegramBotsApi).toHaveBeenLastCalledWith(
    expect.objectContaining({ page: 1 }),
    expect.objectContaining({ pageHandlesError: true }),
  );
  button('刷新', host).click();
  await vi.waitFor(() => {
    expect(host.querySelector('[role="alert"]')).toBeNull();
    expect(host.querySelector('table')).not.toBeNull();
  });
});
