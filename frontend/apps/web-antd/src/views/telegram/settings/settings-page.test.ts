import type { VNode } from 'vue';

import { createApp, h, KeepAlive, nextTick, reactive } from 'vue';
import { createMemoryHistory, createRouter, RouterView } from 'vue-router';

import { afterEach, expect, it, vi } from 'vitest';

import Settings from './index.vue';

const { connections, general, request } = vi.hoisted(() => ({
  connections: vi.fn(),
  general: vi.fn(),
  request: vi.fn(),
}));
const auth = reactive({
  can: vi.fn((_key: string) => true),
  moduleEnabled: vi.fn((_key: string) => true),
  refreshSession: vi.fn().mockResolvedValue(undefined),
  session: {
    authenticated: true,
    can_manage_network_options: true,
    local_access: false,
    user: { id: 'operator' },
  },
  settingsAllowed: true,
});
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/api/bot-settings', () => ({ getBotSettingsApi: general }));
vi.mock('#/router/guard', () => ({
  recheckAccess: () => auth.refreshSession(),
}));
vi.mock('#/store', () => ({ useAuthStore: () => auth }));
vi.mock('./runtime-connections.vue', () => ({
  default: { mounted: connections, render: () => h('div') },
}));
vi.mock('./NetworkOptions.vue', () => ({ default: () => '附属网络配置' }));

let unmount: (() => void) | undefined;
async function mount() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        component: Settings,
        name: 'TelegramBotSettings',
        path: '/admin/settings',
      },
      { component: { render: () => '其他页面' }, path: '/other' },
      { component: { render: () => '模块管理' }, path: '/admin/modules' },
      { component: { render: () => '管理员登录' }, path: '/auth/login' },
    ],
  });
  await router.push('/admin/settings?tab=network&context=keep');
  const app = createApp(() =>
    h(RouterView, null, {
      default: ({ Component }: { Component: VNode }) =>
        h(KeepAlive, null, () => Component),
    }),
  ).use(router);
  const host = document.createElement('div');
  document.body.append(host);
  app.mount(host);
  unmount = () => app.unmount();
  await vi.waitFor(() => expect(general).toHaveBeenCalled());
  await nextTick();
  return router;
}
afterEach(() => {
  unmount?.();
  unmount = undefined;
  auth.session.local_access = false;
  auth.session.can_manage_network_options = true;
  auth.session.user.id = 'operator';
  auth.settingsAllowed = true;
  auth.can.mockReset();
  auth.moduleEnabled.mockReset();
  vi.restoreAllMocks();
  vi.useRealTimers();
  request.mockReset();
  general.mockReset();
  connections.mockReset();
  auth.refreshSession.mockClear();
  document.body.replaceChildren();
});

function baseSettings() {
  return {
    telegram_api_id: '123',
    tron_api_key_previews: [],
    tron_api_url: 'https://example.com',
  };
}

it('旧书签直接显示运行设置，页面不提供联网开关，也不调用已移除的接口', async () => {
  general.mockResolvedValue(baseSettings());
  const router = await mount();
  const text = () => document.body.textContent;
  await vi.waitFor(() => expect(text()).toContain('Telegram API'));
  expect(text()).toContain('附属网络配置');
  expect(text()).not.toContain('网络调用');
  expect(document.querySelector('[aria-label="运行设置分类"]')).toBeNull();
  expect(connections).toHaveBeenCalledOnce();
  auth.session.can_manage_network_options = false;
  await nextTick();
  expect(text()).not.toContain('附属网络配置');
  await router.push('/other');
  await router.push('/admin/settings');
  expect(general).toHaveBeenCalledOnce();
  expect(request).not.toHaveBeenCalled();
});

it('旧会话未授予参数管理权限时不展示编辑器，基础设置失败可重试', async () => {
  auth.session.can_manage_network_options = false;
  general
    .mockRejectedValueOnce(new Error('hidden'))
    .mockResolvedValueOnce(baseSettings());
  await mount();
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('无法加载运行设置'),
  );
  const retry = [...document.querySelectorAll('button')].find(
    (button) => button.textContent?.replaceAll(/\s+/gu, '') === '重试',
  );
  expect(retry).toBeDefined();
  retry?.click();
  await vi.waitFor(() => expect(general).toHaveBeenCalledTimes(2));
  expect(document.body.textContent).not.toContain('附属网络配置');
  expect(document.body.textContent).not.toContain('hidden');
});
