import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { requestClient } from './request';
import {
  deleteTelegramBotButtonApi,
  updateTelegramBotApi,
  updateTelegramBotButtonApi,
} from './telegram-bots';

const appConfig = vi.hoisted(() => ({ apiURL: '/api' as string | undefined }));
vi.mock('@vben/hooks', () => ({ useAppConfig: () => appConfig }));
vi.mock('@vben/preferences', () => ({
  preferences: { app: { locale: 'zh-CN' } },
}));

type SentRequest = {
  body: string;
  headers: Headers;
  method: string;
  url: URL;
  withCredentials: boolean;
};

const requests: SentRequest[] = [];

class RecordingRequest {
  onloadend: (() => void) | null = null;
  readonly responseText = '{"id":19,"enabled":true}';
  readonly status = 200;
  readonly statusText = 'OK';
  withCredentials = false;
  private readonly headers = new Headers();
  private method = '';
  private url = '';

  getAllResponseHeaders() {
    return 'Content-Type: application/json\r\n';
  }

  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }

  send(body: string) {
    requests.push({
      body,
      headers: this.headers,
      method: this.method,
      url: new URL(this.url, window.location.href),
      withCredentials: this.withCredentials,
    });
    queueMicrotask(() => this.onloadend?.());
  }

  setRequestHeader(name: string, value: string) {
    this.headers.set(name, value);
  }
}

beforeEach(async () => {
  requests.length = 0;
  await window.cookieStore.set('csrftoken', 'synthetic-csrf');
  await window.cookieStore.set('sessionid', 'synthetic-admin-session');
  vi.stubGlobal('XMLHttpRequest', RecordingRequest);
});

afterEach(async () => {
  appConfig.apiURL = '/api';
  requestClient.instance.defaults.baseURL = '/api';
  vi.unstubAllGlobals();
  await window.cookieStore.delete('csrftoken');
  await window.cookieStore.delete('sessionid');
});

describe('Vben 机器人请求的 Django CSRF', () => {
  it.each([
    [undefined, '/api'],
    ['', '/api'],
    ['  ', '/api'],
    ['/gateway/api', '/gateway/api'],
  ] as const)(
    '运行配置为 %j 时两个客户端都使用 %s',
    async (configured, expected) => {
      vi.resetModules();
      appConfig.apiURL = configured;
      const { baseRequestClient } = await import('./request');
      const bots = await import('./telegram-bots');
      await bots.updateTelegramBotApi(19, { enabled: true });
      await baseRequestClient.get('/bots/');

      expect(requests.map(({ url }) => url.href)).toEqual([
        `${window.location.origin}${expected}/bots/19/`,
        `${window.location.origin}${expected}/bots/`,
      ]);
      expect(requests[0]?.headers.get('X-CSRFToken')).toBe('synthetic-csrf');
    },
  );

  it('浏览器没有 Cookie Store 时从同源文档读取 CSRF', async () => {
    vi.stubGlobal('cookieStore', undefined);
    expect(window.cookieStore).toBeUndefined();
    await updateTelegramBotApi(19, { enabled: false });
    expect(requests[0]?.headers.get('X-CSRFToken')).toBe('synthetic-csrf');
  });

  it('已登录时启动和编辑机器人都向同源 Django API 发送 CSRF 头', async () => {
    await updateTelegramBotApi(19, { enabled: true });
    await updateTelegramBotApi(19, { name: '测试机器人' });

    expect(requests).toHaveLength(2);
    expect(requests.map(({ body }) => JSON.parse(body))).toEqual([
      { enabled: true },
      { name: '测试机器人' },
    ]);
    for (const request of requests) {
      expect(request.method).toBe('PATCH');
      expect(request.url.href).toBe(`${window.location.origin}/api/bots/19/`);
      expect(request.withCredentials).toBe(true);
      expect(request.headers.get('X-CSRFToken')).toBe('synthetic-csrf');
      expect(request.headers.has('Authorization')).toBe(false);
    }
  });

  it('编辑与删除携带原归属和微秒精度版本，移交目标只写入请求体', async () => {
    const params = {
      bot: 19,
      expected_updated_at: '2026-12-13T11:55:22.012345+08:00',
    };
    await updateTelegramBotButtonApi(23, { bot: 20 }, params);
    await deleteTelegramBotButtonApi(23, params);

    expect(requests.map(({ method }) => method)).toEqual(['PATCH', 'DELETE']);
    expect(JSON.parse(requests[0]?.body ?? 'null')).toEqual({ bot: 20 });
    for (const { headers, url } of requests) {
      expect(url.pathname).toBe('/api/bot-buttons/23/');
      expect(url.searchParams.get('bot')).toBe('19');
      expect(url.searchParams.get('expected_updated_at')).toBe(
        params.expected_updated_at,
      );
      expect(headers.get('X-CSRFToken')).toBe('synthetic-csrf');
    }
  });

  it('跨源 API 请求不携带本页 Django CSRF 令牌', async () => {
    requestClient.instance.defaults.baseURL = 'https://api.example.invalid/api';
    await updateTelegramBotApi(19, { enabled: true });

    expect(requests).toHaveLength(1);
    expect(requests[0]?.url.href).toBe(
      'https://api.example.invalid/api/bots/19/',
    );
    expect(requests[0]?.headers.has('X-CSRFToken')).toBe(false);
  });
});
