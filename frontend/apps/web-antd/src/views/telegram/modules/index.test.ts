import type { ModuleState } from '#/api/modules';

import { createApp, nextTick } from 'vue';
import { createMemoryHistory, createRouter, RouterView } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';
import { useAccessStore } from '@vben/stores';

import { createPinia, setActivePinia } from 'pinia';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { createAccessMenus } from '#/router/access';
import { createRouterGuard } from '#/router/guard';
import { accessRoutes, routes } from '#/router/routes';
import { useAuthStore } from '#/store';

import ModulePage from './index.vue';

const request = vi.hoisted(() => vi.fn());
vi.mock(import('@vben/utils'), async (importOriginal) => ({
  ...(await importOriginal()),
  startProgress: vi.fn().mockResolvedValue(undefined),
  stopProgress: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('#/api/request', () => ({
  requestClient: { instance: { request }, addResponseInterceptor: vi.fn() },
}));
vi.mock('#/locales', () => ({ $t: (key: string) => key }));
vi.mock('#/layouts/basic.vue', () => ({ default: RouterView }));
vi.mock('#/layouts/auth.vue', () => ({ default: RouterView }));
vi.mock('#/views/_core/authentication/login.vue', () => ({
  default: RouterView,
}));
vi.mock('#/views/_core/fallback/forbidden.vue', () => ({
  default: { render: () => '无权访问' },
}));
vi.mock('#/views/telegram/lightsail/index.vue', () => ({
  default: { render: () => '光帆控制台' },
}));

const session = {
  authenticated: true,
  capabilities: ['dashboard.read', 'modules.manage', 'lightsail.manage'],
  csrf_token: 'csrf-test',
  disabled_modules: ['lightsail'],
  local_access: false,
  user: { id: '1', name: '测试管理', username: 'test' },
};
const tron: ModuleState = {
  description: '暂停扫块',
  effective: true,
  enabled: true,
  group: '监控',
  key: 'tron',
  label: 'TRON 地址监控',
  requires: [],
  version: 7,
};
const recharge = {
  ...tron,
  key: 'recharge',
  label: '充值管理',
  requires: ['tron'],
};
const lightsail = {
  ...tron,
  key: 'lightsail',
  label: 'AWS 光帆',
  effective: false,
  enabled: false,
};
const response = (modules: ModuleState[]) => ({ data: { modules } });
let dispose: (() => void) | undefined;

beforeEach(() => {
  setActivePinia(createPinia());
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => Response.json(session)),
  );
});
afterEach(() => {
  dispose?.();
  dispose = undefined;
  document.body.replaceChildren();
  vi.unstubAllGlobals();
  request.mockReset();
});

function newRouter() {
  const router = createRouter({ history: createMemoryHistory(), routes });
  createRouterGuard(router);
  return router;
}

async function mountPage() {
  const router = newRouter();
  await router.push('/admin/modules');
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(ModulePage).use(router);
  app.mount(host);
  dispose = () => app.unmount();
  await vi.waitFor(() =>
    expect(request).toHaveBeenCalledWith(
      expect.objectContaining({ url: '/modules/' }),
    ),
  );
  await nextTick();
  return { host, router };
}

function switchFor(label: string) {
  const result = document.querySelector<HTMLButtonElement>(
    `button[aria-label="${label}"]`,
  );
  if (!result) throw new Error(`未找到${label}开关`);
  return result;
}

it('菜单、直达和刷新共用模块限制，关闭总览后仍有可达首页', async () => {
  const router = newRouter();
  await router.push('/admin/lightsail');
  expect(router.currentRoute.value.name).toBe('BackofficeForbidden');
  const auth = useAuthStore();
  auth.setDisabledModules(['dashboard', 'lightsail']);
  await router.push('/admin/overview');
  expect(router.currentRoute.value.name).toBe('ModuleManagement');
  expect(useAccessStore().accessMenus.map((m) => m.path)).toEqual([
    '/admin/modules',
  ]);
  const commerceMenu = (capabilities: string[], disabled: string[]) =>
    createAccessMenus(accessRoutes, router, capabilities, disabled).flatMap(
      (m) => m.children?.map((c) => c.path) ?? [],
    );
  expect(commerceMenu(['commerce.recharges'], ['recharge'])).toEqual([]);
  expect(
    commerceMenu(['commerce.recharges', 'commerce.orders.read'], ['recharge']),
  ).toEqual(['/admin/commerce/center', '/admin/commerce/orders']);
  expect(commerceMenu(['commerce.orders.read'], ['commerce'])).toEqual([]);
  expect(
    createAccessMenus(
      accessRoutes,
      router,
      ['settings.manage'],
      ['settings'],
    )[0]?.children?.map((c) => c.path),
  ).toEqual(['/admin/private-notices', '/admin/bark']);
});

it('启用光帆仅发送一次带版本的写入并同步菜单和路由', async () => {
  request.mockResolvedValueOnce(response([lightsail]));
  let finish!: () => void;
  request.mockImplementationOnce(
    () =>
      new Promise((resolve) => {
        finish = () =>
          resolve(
            response([
              { ...lightsail, enabled: true, effective: true, version: 8 },
            ]),
          );
      }),
  );
  const { router } = await mountPage();
  const button = switchFor(lightsail.label);
  button.click();
  button.click();
  expect(request).toHaveBeenCalledTimes(2);
  expect(request).toHaveBeenLastCalledWith(
    expect.objectContaining({
      url: '/modules/lightsail/',
      method: 'PATCH',
      data: { enabled: true, version: 7 },
    }),
  );
  finish();
  await vi.waitFor(() =>
    expect(
      useAccessStore().accessMenus.some((m) => m.path === '/admin/lightsail'),
    ).toBe(true),
  );
  await router.push('/admin/lightsail');
  expect(router.currentRoute.value.name).toBe('Lightsail');
});

it('关闭扫块前提示受影响模块，保存后显示依赖停用，保留子模块开关', async () => {
  request
    .mockResolvedValueOnce(response([tron, recharge]))
    .mockResolvedValueOnce(
      response([
        { ...tron, enabled: false, effective: false },
        { ...recharge, effective: false },
      ]),
    );
  const { host } = await mountPage();
  expect(host.textContent).toContain('业务模块');
  expect(host.textContent).not.toContain('个已生效');
  expect(
    host.querySelector('a[href="/admin/settings?tab=network"]'),
  ).toBeNull();
  switchFor(tron.label).click();
  await vi.waitFor(() =>
    expect(document.querySelector('.ant-modal')?.textContent).toContain(
      '同时暂停充值管理',
    ),
  );
  expect(document.querySelector('.ant-modal')?.textContent).toContain('漏单');
  expect(request).toHaveBeenCalledTimes(1);
  document
    .querySelector<HTMLButtonElement>('.ant-modal-footer button:last-child')!
    .click();
  await vi.waitFor(() => expect(host.textContent).toContain('等待依赖'));
  expect(switchFor(recharge.label).getAttribute('aria-checked')).toBe('true');
  expect(useAuthStore().moduleEnabled('recharge')).toBe(false);
  expect(document.body.textContent).not.toContain('undefined');
});

it('空列表支持刷新，版本冲突时阻止直接重试并保留原开关', async () => {
  request
    .mockResolvedValueOnce(response([]))
    .mockResolvedValueOnce(response([lightsail]))
    .mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 409, data: {} },
    });
  const { host } = await mountPage();
  await vi.waitFor(() =>
    expect(host.textContent).toContain('暂无可管理的模块'),
  );
  host
    .querySelector<HTMLButtonElement>('.management-toolbar button.ant-btn')!
    .click();
  await vi.waitFor(() => expect(host.textContent).toContain(lightsail.label));
  switchFor(lightsail.label).click();
  await vi.waitFor(() =>
    expect(host.textContent).toContain('已被其他管理员修改'),
  );
  expect(switchFor(lightsail.label).getAttribute('aria-checked')).toBe('false');
  expect(switchFor(lightsail.label).disabled).toBe(true);
});

it('本地调试可以主动登录员工管理员，未切换身份前无法打开光帆', async () => {
  const router = newRouter();
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      Response.json({
        ...session,
        authenticated: false,
        user: null,
        local_access: true,
        disabled_modules: [],
        capabilities: ['modules.manage'],
      }),
    ),
  );
  await router.push('/admin/lightsail');
  expect(router.currentRoute.value.name).toBe('BackofficeForbidden');
  await router.push({
    path: LOGIN_PATH,
    query: { redirect: '/admin/lightsail' },
  });
  expect(router.currentRoute.value.name).toBe('Login');
});

it('过期会话响应仍可撤销角色，不能用过期模块状态覆盖较新的保存结果', async () => {
  const auth = useAuthStore();
  await auth.refreshSession();
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      Response.json({ ...session, capabilities: ['dashboard.read'] }),
    ),
  );
  const refreshing = auth.refreshSession();
  auth.setDisabledModules(['telegram']);
  await refreshing;
  expect(auth.moduleEnabled('telegram')).toBe(false);
  expect(auth.can('lightsail.manage')).toBe(false);
  expect(auth.can('modules.manage')).toBe(false);
});

it('账号页只在运行设置开启且已授权时显示配置链接', async () => {
  const { default: Accounts } = await import('../accounts/index.vue');
  const auth = useAuthStore();
  const router = newRouter();
  vi.stubGlobal(
    'fetch',
    vi.fn(async () =>
      Response.json({
        ...session,
        capabilities: ['accounts.manage', 'settings.manage'],
      }),
    ),
  );
  await router.push('/admin/telegram-accounts');
  request.mockResolvedValue({ data: { count: 0, results: [] } });
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(Accounts).use(router);
  app.mount(host);
  dispose = () => app.unmount();
  expect(host.querySelector('.account-settings-link')).not.toBeNull();
  auth.setDisabledModules(['settings']);
  await nextTick();
  expect(host.querySelector('.account-settings-link')).toBeNull();
  auth.setDisabledModules([]);
  await nextTick();
  expect(host.querySelector('.account-settings-link')).not.toBeNull();
});
