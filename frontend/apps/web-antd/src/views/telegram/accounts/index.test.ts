import type { TelegramAccountLoginRuntimeStatus } from '#/api/telegram-accounts';

import { createApp, nextTick, shallowRef } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';

import { afterEach, assert, beforeEach, expect, it, vi } from 'vitest';

import { button, click, input } from '../commerce/commerce-test-helpers';
import AccountPage from './index.vue';

const request = vi.hoisted(() => vi.fn());
const updateDisabled = vi.hoisted(() => vi.fn());
const manage = shallowRef(true);
const local = shallowRef(false);
const resumeRevision = shallowRef(0);
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    disabledModules: ['lightsail', 'telegram_account_network'],
    can: (key: string) => key !== 'modules.manage' || manage.value,
    moduleEnabled: () => true,
    get session() {
      return local.value
        ? { authenticated: false, local_access: true, user: null }
        : { authenticated: true, local_access: false, user: { id: '1' } };
    },
    setDisabledModules: updateDisabled,
    get resumeRevision() {
      return resumeRevision.value;
    },
  }),
}));

const key = 'telegram_account_network';
const status = vi.fn();
const permission = vi.fn();
const save = vi.fn();
const accounts = [
  { id: 1, label: '测试会话', status: 'logged_in' },
  { id: 2, label: '测试续登', status: 'code_sent' },
];
let unmount: () => void;

function report(canManage: boolean) {
  return {
    data: {
      active_recharges: 0,
      broadcast_ready: false,
      can_manage: canManage,
      networks: [],
      pending_messages: 0,
      recharge_ready: false,
      workers: [],
    },
  };
}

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
    routes: [
      { path: '/', alias: '/admin/settings', component: AccountPage },
      { path: LOGIN_PATH, component: { render: () => null } },
    ],
  });
  await router.push('/');
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(AccountPage).use(router);
  app.mount(host);
  unmount = () => app.unmount();
  await vi.waitFor(() => expect(button('继续登录')).toBeDefined());
  return router;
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
  local.value = false;
  resumeRevision.value = 0;
  status.mockResolvedValue(runtime(false, 0));
  permission.mockResolvedValue(report(true));
  request.mockImplementation((config) => {
    switch (config.url) {
      case '/network-controls/': {
        return permission();
      }
      case '/telegram-accounts/': {
        return { data: { count: accounts.length, results: accounts } };
      }
      case '/telegram-accounts/runtime-status/': {
        return status();
      }
      case `/modules/${key}/`: {
        return save(config);
      }
      default: {
        throw new Error(`意外请求 ${config.url}`);
      }
    }
  });
});

afterEach(() => {
  unmount();
  document.body.replaceChildren();
  vi.resetAllMocks();
});

it('本机免登录只读且能跳转登录，已授权的账号操作保持可用', async () => {
  local.value = true;
  status.mockResolvedValue(runtime(true, 4));
  const router = await mount();
  expectActionsDisabled(false);
  expect(networkSwitch().disabled).toBe(true);
  expect(document.body.textContent).toContain(
    '修改网络许可需要具名员工超级管理员',
  );
  expect(
    document.querySelector('.account-network a')?.getAttribute('href'),
  ).toBe(
    router.resolve({
      path: LOGIN_PATH,
      query: { redirect: '/admin/telegram-accounts' },
    }).href,
  );
  networkSwitch().click();
  expect(permission).not.toHaveBeenCalled();
  expect(save).not.toHaveBeenCalled();
});

it('网络接口拒绝写入时，仅锁定开关，刷新后可恢复权限', async () => {
  permission.mockResolvedValueOnce(report(false));
  status.mockResolvedValue(runtime(true, 4));
  await mount();
  expectActionsDisabled(false);
  expect(networkSwitch().disabled).toBe(true);
  expect(document.body.textContent).toContain(
    '修改网络许可需要具名员工超级管理员',
  );
  networkSwitch().click();
  await click('刷新');
  await vi.waitFor(() => expect(networkSwitch().disabled).toBe(false));
  expect(save).not.toHaveBeenCalled();
  expect(permission).toHaveBeenCalledTimes(2);
});

it('网络修改权限迟到或失败不阻断已允许的手动操作，不显示内部错误', async () => {
  let fail!: () => void;
  permission.mockImplementationOnce(
    () =>
      new Promise((_, reject) => {
        fail = () => reject(new Error('内部异常'));
      }),
  );
  status.mockResolvedValue(runtime(true, 2));
  await mount();
  expect(document.body.textContent).toContain('正在核对网络许可修改权限');
  expect(networkSwitch().disabled).toBe(true);
  expectActionsDisabled(false);
  fail();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('无法确认网络许可修改权限'),
  );
  expect(document.body.textContent).not.toContain('内部异常');
  expectActionsDisabled(false);
  expect(networkSwitch().disabled).toBe(true);
  networkSwitch().click();
  expect(save).not.toHaveBeenCalled();
});

it('保存期间联网写权限被收回，拒绝后回读许可且不自动重放', async () => {
  await mount();
  permission.mockResolvedValue(report(false));
  save.mockRejectedValueOnce({
    isAxiosError: true,
    response: { status: 403, data: { detail: '权限已收回' } },
  });
  networkSwitch().click();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain(
      '修改网络许可需要具名员工超级管理员',
    ),
  );
  expect(networkSwitch().disabled).toBe(true);
  expect(networkSwitch().getAttribute('aria-checked')).toBe('false');
  expectActionsDisabled(true);
  expect(updateDisabled).not.toHaveBeenCalled();
  expect(save).toHaveBeenCalledOnce();
  expect(permission).toHaveBeenCalledTimes(2);
  expect(status).toHaveBeenCalledTimes(2);
  expect(document.querySelector('.ant-message-success')).toBeNull();
});

it('另一个窗口关闭账号登录后，复查期间及复查后均禁用登录和检查', async () => {
  status.mockResolvedValueOnce(runtime(true, 3));
  await mount();
  expectActionsDisabled(false);
  let finish!: () => void;
  status.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = () => resolve(runtime(false, 4));
      }),
  );
  resumeRevision.value++;
  await nextTick();
  expectActionsDisabled(true);
  finish();
  await vi.waitFor(() => expect(document.body.textContent).toContain('版本 4'));
  expect(networkSwitch().getAttribute('aria-checked')).toBe('false');
  expectActionsDisabled(true);
  expect(status).toHaveBeenCalledTimes(2);
  expect(save).not.toHaveBeenCalled();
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
    data: {
      modules: [
        {
          key: 'accounts',
          label: '账号',
          description: '',
          group: 'Telegram',
          requires: [],
          effective: true,
          enabled: true,
          version: 0,
        },
        {
          key,
          label: '手动登录',
          description: '',
          group: 'Telegram',
          requires: ['accounts'],
          effective: true,
          enabled: true,
          version: 1,
        },
      ],
    },
  });
  await vi.waitFor(() => expectActionsDisabled(false));
  expect(networkSwitch().getAttribute('aria-checked')).toBe('true');
  expect(updateDisabled).toHaveBeenCalledWith(['lightsail']);
  expect(document.body.textContent).toContain('版本 1');
  expect(document.body.textContent).toContain('已满足手动登录与会话检查条件');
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
  expect(document.body.textContent).toContain('登录与会话检查未就绪');
  expect(document.body.textContent).toContain('API 凭据未就绪');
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

it.each([
  ['许可关闭仍标为就绪', { ...runtime(false, 7).data, ready: true }],
  ['凭据未配置仍标为就绪', { ...runtime(true, 7, false).data, ready: true }],
  ['版本为负数', runtime(true, -1).data],
  ['缺失版本', { ...runtime(true, 7).data, network_version: undefined }],
] as const)('登录状态%s时不允许网络操作，保留本地管理', async (_, data) => {
  status.mockResolvedValueOnce({ data });
  await mount();
  expectActionsDisabled(true);
  expect(document.body.textContent).toContain('未能读取开关状态');
  expect(document.querySelector('[role="switch"]')).toBeNull();
  expect(button('删除')?.disabled).toBe(false);
  expect(save).not.toHaveBeenCalled();
});

it('保存期间撤销权限后回读状态，不采纳迟到回执', async () => {
  let finish!: () => void;
  save.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = () =>
          resolve({
            data: {
              modules: [
                {
                  key,
                  label: '手动登录',
                  group: 'Telegram',
                  description: '',
                  requires: [],
                  effective: true,
                  enabled: true,
                  version: 1,
                },
              ],
            },
          });
      }),
  );
  await mount();
  networkSwitch().click();
  manage.value = false;
  finish();
  await vi.waitFor(() => expect(networkSwitch().disabled).toBe(true));
  expectActionsDisabled(true);
  expect(updateDisabled).not.toHaveBeenCalled();
  expect(status).toHaveBeenCalledTimes(2);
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
