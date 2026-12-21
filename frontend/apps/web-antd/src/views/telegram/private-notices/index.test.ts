import type { PrivateNoticeOverview } from '#/api/private-notices';

import { createApp, nextTick } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { afterEach, expect, it, vi } from 'vitest';

import { createAccessMenus } from '#/router/access';
import { accessRoutes, routes } from '#/router/routes';

import PrivateNotices from './index.vue';

const request = vi.hoisted(() => vi.fn());
const auth = vi.hoisted(() => ({
  can: vi.fn<(capability: string) => boolean>(() => true),
  moduleEnabled: vi.fn<(key: string) => boolean>(() => true),
}));
vi.mock('#/store', () => ({ useAuthStore: () => auth }));
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/locales', () => ({ $t: (key: string) => key }));

const overview: PrivateNoticeOverview = {
  bark_network_enabled: true,
  bark_worker_enabled: true,
  channels: [
    { channel: 'bark', enabled: 8, failed_24h: 2, pending: 1, sent_24h: 32 },
    { channel: 'pushplus', enabled: 0, failed_24h: 0, pending: 0, sent_24h: 0 },
    { channel: 'email', enabled: 6, failed_24h: 0, pending: 3, sent_24h: 10 },
    { channel: 'webhook', enabled: 3, failed_24h: 0, pending: 0, sent_24h: 9 },
  ],
  connections: 17,
  last_delivery_at: '2026-12-14T14:44:08+08:00',
  network_enabled: true,
  subscribers: 11,
};

let unmount: (() => void) | undefined;
function mountPage() {
  const host = document.createElement('div');
  document.body.append(host);
  const router = createRouter({ history: createMemoryHistory(), routes });
  const app = createApp(PrivateNotices).use(router);
  app.mount(host);
  unmount = () => app.unmount();
  return host;
}

afterEach(() => {
  unmount?.();
  unmount = undefined;
  document.body.replaceChildren();
  request.mockReset();
  auth.can.mockReset();
  auth.moduleEnabled.mockReset();
});

it('只给运行设置管理员显示私聊通知，刷新直达地址沿用同一权限', () => {
  const router = createRouter({ history: createMemoryHistory(), routes });
  const path = '/admin/private-notices';
  function menusFor(capabilities: string[]) {
    return createAccessMenus(accessRoutes, router, capabilities)
      .find((item) => item.path === '/admin')
      ?.children?.map((item) => item.path);
  }
  expect(menusFor(['bots.read', 'directory.read'])).not.toContain(path);
  expect(menusFor(['settings.manage'])).toContain(path);
  expect(menusFor(['settings.manage'])).toContain('/admin/bark');
  expect(router.resolve(path)).toMatchObject({
    meta: { authority: ['settings.manage'], title: '私聊通知' },
    name: 'TelegramPrivateNotices',
  });
  expect(router.resolve('/admin/bark')).toMatchObject({
    meta: {
      authority: ['settings.manage'],
      moduleKey: 'bark',
      title: 'Bark 通知',
    },
    name: 'TelegramBark',
  });
});

it.each(['can', 'moduleEnabled'] as const)(
  '目录权限不足或模块关闭时隐藏用户管理入口（%s）',
  async (check) => {
    auth[check].mockReturnValue(false);
    request.mockResolvedValueOnce({ data: overview });
    const host = mountPage();
    await vi.waitFor(() => expect(host.textContent).toContain('PushPlus'));
    expect(host.querySelector('a[href="/admin/telegram-users"]')).toBeNull();
    expect(host.textContent).not.toContain('通知参数');
    expect(host.textContent).not.toContain('设置推送内容');
  },
);

it('缺少通知参数管理权限时隐藏用户管理入口', async () => {
  auth.can.mockImplementation(
    (capability: string) => capability !== 'settings.manage',
  );
  request.mockResolvedValueOnce({ data: overview });
  const host = mountPage();
  await vi.waitFor(() => expect(host.textContent).toContain('PushPlus'));
  expect(host.querySelector('a[href="/admin/telegram-users"]')).toBeNull();
  expect(host.querySelector('a[href="/admin/bark"]')).toBeNull();
});

it.each(['directory', 'bark', 'accounts'])(
  '停用 %s 时只隐藏对应入口',
  async (disabled) => {
    auth.moduleEnabled.mockImplementation((key) => key !== disabled);
    request.mockResolvedValueOnce({ data: overview });
    const host = mountPage();
    await vi.waitFor(() => expect(host.textContent).toContain('PushPlus'));
    expect(Boolean(host.querySelector('a[href="/admin/telegram-users"]'))).toBe(
      disabled !== 'directory',
    );
    expect(Boolean(host.querySelector('a[href="/admin/bark"]'))).toBe(
      disabled !== 'bark',
    );
    expect(host.textContent).not.toContain('设置推送内容');
    expect(host.textContent).not.toContain('Bark 私聊推送内容');
  },
);

it('按渠道显示聚合结果，加载期间忽略重复刷新', async () => {
  let resolve!: (result: { data: PrivateNoticeOverview }) => void;
  request.mockReturnValueOnce(
    new Promise((done) => {
      resolve = done;
    }),
  );
  const host = mountPage();
  await nextTick();
  expect(host.querySelector('a')?.getAttribute('href')).toBe(
    '/admin/telegram-users',
  );
  expect(host.querySelector('a')?.textContent).toContain('设置推送内容');
  expect(host.textContent).toContain('Bark 私聊推送内容');
  expect(host.textContent).toContain('须由本人在 /bark 中确认');
  expect(host.textContent).toContain('正在读取投递统计');
  const refresh = host.querySelector('button');
  expect(refresh).toBeTruthy();
  refresh?.click();
  expect(request).toHaveBeenCalledOnce();
  expect(request).toHaveBeenCalledWith({
    pageHandlesError: true,
    responseReturn: 'raw',
    url: '/private-notices/overview/',
  });
  resolve({ data: overview });
  await vi.waitFor(() => expect(host.textContent).toContain('PushPlus'));
  expect(
    [...host.querySelectorAll('dd')]
      .map((field) => field.textContent?.trim())
      .slice(0, 3),
  ).toEqual(['17', '11', '已开启']);
  expect(host.querySelector('time')?.dateTime).toBe(overview.last_delivery_at);
  expect(
    [...host.querySelectorAll('tbody tr[data-row-key="bark"] td')].map((cell) =>
      cell.textContent?.trim(),
    ),
  ).toEqual(['Bark', '8', '1', '32', '2']);
  expect(host.textContent).toContain('邮件');
  expect(host.textContent).toContain('Webhook');
});

it('统计读取失败时可恢复，空记录与网络停用均有明确提示', async () => {
  request
    .mockRejectedValueOnce(new Error('不应展示原始错误'))
    .mockResolvedValueOnce({
      data: {
        bark_network_enabled: false,
        bark_worker_enabled: false,
        channels: [],
        connections: 0,
        last_delivery_at: null,
        network_enabled: false,
        subscribers: 0,
      },
    });
  const host = mountPage();
  await vi.waitFor(() =>
    expect(host.textContent).toContain('无法加载私聊通知统计'),
  );
  expect(host.textContent).not.toContain('不应展示原始错误');
  expect(host.textContent).not.toContain('暂无渠道统计');
  host.querySelector('button')?.click();
  await vi.waitFor(() => expect(host.textContent).toContain('暂无渠道统计'));
  expect(host.textContent).toContain('暂无成功记录');
  expect(host.textContent).toContain('已关闭');
  expect(host.textContent).toContain('/notify');
  expect(host.textContent).toContain('/notifications');
  expect(host.textContent).not.toContain('无法加载私聊通知统计');
  expect(request).toHaveBeenCalledTimes(2);
});
