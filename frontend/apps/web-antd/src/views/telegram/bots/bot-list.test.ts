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
vi.mock('#/store', () => ({ useAuthStore: () => ({ can: () => true }) }));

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
