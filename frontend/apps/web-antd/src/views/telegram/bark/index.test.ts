import type { TelegramBot } from '#/api/telegram-bots';
import type { PrivateNoticeOverview } from '#/api/private-notices';

import { createApp } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { afterEach, expect, it, vi } from 'vitest';

import BarkPage from './index.vue';

const request = vi.hoisted(() => vi.fn());

vi.mock('#/api/request', () => ({
  requestClient: { instance: { request } },
}));
vi.mock('#/locales', () => ({ $t: (key: string) => key }));

const bot: TelegramBot = {
  button_count: 0,
  clone_count: 0,
  clone_enabled: true,
  cloned_from: null,
  created_at: '',
  credential_configured: true,
  credential_source: 'stored',
  enabled: true,
  id: 1,
  inline_buttons_visible: true,
  name: '测试机器人',
  reply_keyboard_visible: true,
  telegram_id: '123',
  telegram_name: '测试机器人',
  token_env_var: null,
  updated_at: '',
  username: 'test_bot',
  welcome_enabled: true,
  welcome_message: '',
};

const overview: PrivateNoticeOverview = {
  bark_network_enabled: false,
  bark_worker_enabled: true,
  channels: [
    { channel: 'bark', enabled: 2, failed_24h: 1, pending: 1, sent_24h: 4 },
  ],
  connections: 2,
  last_delivery_at: null,
  network_enabled: false,
  subscribers: 1,
};

let unmount: (() => void) | undefined;

function mountPage() {
  const host = document.createElement('div');
  document.body.append(host);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/', component: BarkPage }],
  });
  const app = createApp(BarkPage).use(router);
  app.mount(host);
  unmount = () => app.unmount();
  return host;
}

afterEach(() => {
  unmount?.();
  unmount = undefined;
  document.body.replaceChildren();
  request.mockReset();
  vi.unstubAllGlobals();
});

it('显示 Bark 私聊入口、Bot 链接和脱敏投递状态', async () => {
  request.mockImplementation((config) => {
    if (config.url === '/private-notices/overview/') {
      return { data: overview };
    }
    if (config.url === '/bots/') {
      return { data: { count: 1, next: null, previous: null, results: [bot] } };
    }
    throw new Error('unexpected URL ' + config.url);
  });
  const host = mountPage();
  await vi.waitFor(() => expect(host.textContent).toContain('测试机器人'));
  expect(host.textContent).toContain('设备设置入口');
  expect(host.textContent).toContain('发送 /bark');
  expect(host.querySelector('a[href="https://t.me/test_bot"]')).not.toBeNull();
  expect(host.textContent).toContain('2');
  expect(host.textContent).toContain('不会在后台展示或保存为可读文本');
  expect(host.querySelector('input')).toBeNull();
});

it('复制 Bark 命令并隐藏原始接口错误', async () => {
  request.mockRejectedValue(new Error('private failure'));
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal('navigator', { clipboard: { writeText } });
  const host = mountPage();
  await vi.waitFor(() =>
    expect(host.textContent).toContain('无法读取 Bark 状态'),
  );
  expect(host.textContent).not.toContain('private failure');
  expect(host.textContent).not.toContain('近 24 小时成功');
  const copy = [...host.querySelectorAll('button')].find((item) =>
    item.textContent?.includes('复制命令'),
  );
  copy?.click();
  await vi.waitFor(() => expect(writeText).toHaveBeenCalledWith('/bark'));
});

it('读取多页启用 Bot，避免超过一页后静默截断', async () => {
  const firstPage = Array.from({ length: 100 }, (_, index) => ({
    ...bot,
    id: index + 1,
    name: `测试机器人 ${index + 1}`,
    username: `test_bot_${index + 1}`,
  }));
  const secondBot = { ...bot, id: 101, name: '第二测试机器人', username: 'second_bot' };
  request.mockImplementation((config) => {
    if (config.url === '/private-notices/overview/') {
      return { data: overview };
    }
    if (config.url === '/bots/') {
      const page = config.params?.page;
      return {
        data: {
          count: 101,
          next: page === 1 ? '/api/bots/?page=2' : null,
          previous: null,
          results: page === 1 ? firstPage : [secondBot],
        },
      };
    }
    throw new Error('unexpected URL ' + config.url);
  });
  const host = mountPage();
  await vi.waitFor(() => expect(host.textContent).toContain('第二测试机器人'));
  expect(request.mock.calls.filter(([config]) => config.url === '/bots/')).toHaveLength(2);
});
