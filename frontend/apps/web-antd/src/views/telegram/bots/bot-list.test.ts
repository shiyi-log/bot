import { createApp } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';
import { expect, it, vi } from 'vitest';

import { BotApiError } from '#/api/bot-api-error';

import BotList from './index.vue';

const api = vi.hoisted(() => ({
  cloneTelegramBotApi: vi.fn(),
  createTelegramBotApi: vi.fn(),
  deleteTelegramBotApi: vi.fn(),
  getTelegramBotsApi: vi.fn(),
  updateTelegramBotApi: vi.fn(),
}));
vi.mock('#/api/request', () => ({ requestClient: {} }));
vi.mock('#/api/telegram-bots', () => api);
const moduleEnabled = vi.hoisted(() => vi.fn((_key: string) => true));
vi.mock('#/store', () => ({
  useAuthStore: () => ({ can: () => true, moduleEnabled }),
}));

it('停用相关模块后仍可管理机器人，关闭按钮、克隆和客服入口', async () => {
  moduleEnabled.mockImplementation(
    (key) =>
      !['buttons', 'support', 'clone', 'welcome', 'recharge'].includes(key),
  );
  api.getTelegramBotsApi.mockResolvedValueOnce({
    count: 1,
    next: null,
    previous: null,
    results: [
      {
        id: 3,
        name: '测试机器人',
        button_count: 5,
        clone_enabled: true,
        welcome_enabled: true,
      },
    ],
  });
  const path = '/admin/telegram-bots';
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ component: BotList, path }],
  });
  await router.push(path);

  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(BotList).use(router);
  app.mount(host);
  try {
    await vi.waitFor(() => {
      const row = host.querySelector('tbody');
      expect(row?.textContent).toContain('测试机器人');
      expect(row?.textContent).toContain('模块停用');
      const actions = [...row!.querySelectorAll('button')].map((item) =>
        item.textContent?.trim(),
      );
      expect(actions).toContain('编辑');
      expect(actions).not.toContain('克隆');
      expect(actions).not.toContain('按钮');
      expect(actions).not.toContain('5');
      expect(actions).not.toContain('客服设置');
      expect(actions).not.toContain('充值设置');
    });
  } finally {
    app.unmount();
    host.remove();
    moduleEnabled.mockReset();
  }
});

it('首次加载失败时显示页内错误，通过刷新恢复列表', async () => {
  api.getTelegramBotsApi
    .mockRejectedValueOnce(new BotApiError(503, '服务暂时不可用。'))
    .mockResolvedValue({ count: 0, next: null, previous: null, results: [] });
  const path = '/admin/telegram-bots';
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ component: BotList, path }],
  });
  await router.push(path);

  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(BotList).use(router);
  app.mount(host);

  try {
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

    const refresh = [...host.querySelectorAll('button')].find(
      (button) => button.textContent?.trim() === '刷新',
    );
    if (!refresh) throw new Error('找不到刷新按钮');
    refresh.click();
    await vi.waitFor(() => {
      expect(host.querySelector('[role="alert"]')).toBeNull();
      expect(host.querySelector('table')).not.toBeNull();
    });
  } finally {
    app.unmount();
    host.remove();
  }
});
