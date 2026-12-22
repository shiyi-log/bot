import type { TelegramAccountLoginRuntimeStatus } from '#/api/telegram-accounts';

import { createApp, nextTick, shallowRef } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { afterEach, assert, beforeEach, expect, it, vi } from 'vitest';

import { button, click, input } from '../commerce/commerce-test-helpers';
import AccountPage from './index.vue';

const request = vi.hoisted(() => vi.fn());
const manage = shallowRef(true);
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: (key: string) => key !== 'modules.manage' || manage.value,
    moduleEnabled: () => true,
    setDisabledModules: vi.fn(),
  }),
}));

const key = 'telegram_account_network';
const status = vi.fn();
const save = vi.fn();
const accounts = [
  { id: 1, label: '测试会话', status: 'logged_in' },
  { id: 2, label: '测试续登', status: 'code_sent' },
];
let unmount: () => void;

function runtime(enabled: boolean, version: number, configured = true) {
  const data: TelegramAccountLoginRuntimeStatus = {
    credentials_configured: configured,
    network_enabled: enabled,
    network_version: version,
    ready: enabled && configured,
  };
  return { data };
}

async function mount() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', alias: '/admin/settings', component: AccountPage }],
  });
  await router.push('/');
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(AccountPage).use(router);
  app.mount(host);
  unmount = () => app.unmount();
  await vi.waitFor(() => expect(button('继续登录')).toBeDefined());
}

function networkSwitch() {
  const element = document.querySelector<HTMLButtonElement>(
    '[role="switch"][aria-label="账号登录与会话检查"]',
  );
  assert(element);
  return element;
}

function expectActionsDisabled(disabled: boolean) {
  for (const label of ['登录账号', '继续登录', '重新登录', '状态检查']) {
    expect(button(label)?.disabled, label).toBe(disabled);
  }
}

beforeEach(() => {
  manage.value = true;
  status.mockResolvedValue(runtime(false, 0));
  request.mockImplementation((config) => {
    switch (config.url) {
      case '/telegram-accounts/':
        return { data: { count: accounts.length, results: accounts } };
      case '/telegram-accounts/runtime-status/':
        return status();
      case `/modules/${key}/`:
        return save(config);
      default:
        throw new Error(`意外请求 ${config.url}`);
    }
  });
});

afterEach(() => {
  unmount();
  document.body.replaceChildren();
  vi.resetAllMocks();
});

it('开关关闭仍能搜索，连续点击只保存一次，复核生效后允许登录和会话检查', async () => {
  await mount();
  expectActionsDisabled(true);
  expect(
    document.querySelector('a[href="/admin/settings?tab=network"]'),
  ).not.toBeNull();
  expect(document.body.textContent).toContain('不启动后台监听');
  await input('搜索 Telegram 账号', '测试');
  await click('搜索');
  expect(request).toHaveBeenCalledWith(
    expect.objectContaining({
      url: '/telegram-accounts/',
      params: expect.objectContaining({ search: '测试' }),
    }),
  );
  let resolve!: (value: unknown) => void;
  save.mockReturnValueOnce(
    new Promise((done) => {
      resolve = done;
    }),
  );
  networkSwitch().click();
  networkSwitch().click();
  await nextTick();
  expect(save).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({
      method: 'PATCH',
      data: { enabled: true, version: 0 },
    }),
  );
  expectActionsDisabled(true);
  status.mockResolvedValue(runtime(true, 1));
  resolve({
    data: { modules: [{ key, effective: true, enabled: true, version: 1 }] },
  });
  await vi.waitFor(() => expectActionsDisabled(false));
  expect(networkSwitch().getAttribute('aria-checked')).toBe('true');
  expect(status).toHaveBeenCalledTimes(2);
  expect(request).not.toHaveBeenCalledWith(
    expect.objectContaining({ method: 'POST' }),
  );
});

it('保存冲突重新读取开关，不覆盖其他管理员的修改，凭据补齐后可刷新恢复', async () => {
  status.mockResolvedValueOnce(runtime(false, 4));
  await mount();
  save.mockRejectedValueOnce({
    isAxiosError: true,
    response: { status: 409, data: { detail: '开关已被修改' } },
  });
  status.mockResolvedValue(runtime(true, 5, false));
  networkSwitch().click();
  await vi.waitFor(() =>
    expect(networkSwitch().getAttribute('aria-checked')).toBe('true'),
  );
  expectActionsDisabled(true);
  expect(document.body.textContent).toContain('API ID');
  expect(
    document.querySelector('a[href="/admin/settings"]')?.textContent,
  ).toContain('打开运行设置');
  status.mockResolvedValue(runtime(true, 5));
  await click('刷新');
  await vi.waitFor(() => expectActionsDisabled(false));
  expect(save).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({ data: { enabled: true, version: 4 } }),
  );
});

it('没有模块管理权限只能使用已开通的功能，状态读取失败时停止网络操作', async () => {
  manage.value = false;
  status.mockResolvedValueOnce(runtime(true, 2));
  await mount();
  expectActionsDisabled(false);
  expect(networkSwitch().disabled).toBe(true);
  networkSwitch().click();
  expect(save).not.toHaveBeenCalled();
  status.mockRejectedValueOnce(new Error('内部异常'));
  await click('刷新');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('未能读取开关状态'),
  );
  expectActionsDisabled(true);
  expect(button('删除')?.disabled).toBe(false);
  expect(document.body.textContent).not.toContain('内部异常');
  status.mockResolvedValue(runtime(true, 2));
  await click('刷新');
  await vi.waitFor(() => expectActionsDisabled(false));
});

it('会话检查期间开关被关闭，重新读取状态且不重试检查', async () => {
  status.mockResolvedValueOnce(runtime(true, 3));
  await mount();
  request.mockRejectedValueOnce({
    isAxiosError: true,
    response: { status: 503, data: { detail: '账号登录与会话检查已关闭' } },
  });
  status.mockResolvedValue(runtime(false, 4));
  await click('状态检查');
  await vi.waitFor(() =>
    expect(networkSwitch().getAttribute('aria-checked')).toBe('false'),
  );
  expectActionsDisabled(true);
  expect(request.mock.calls.filter(([call]) => call.method === 'POST')).toEqual(
    [[expect.objectContaining({ url: '/telegram-accounts/1/check/' })]],
  );
});
