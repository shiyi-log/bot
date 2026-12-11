import { createApp, nextTick } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';

import RuntimeConnections from './runtime-connections.vue';

const connectionPath = '/api/runtime-connections/';
const mysqlLabel = 'MySQL 连接地址';
const redisLabel = 'TRON Redis 连接地址';
const unset = { configured: false, editable: true, source: 'default' };
const stored = { configured: true, editable: true, source: 'settings' };
let unmount: (() => void) | undefined;

afterEach(() => {
  unmount?.();
  unmount = undefined;
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

function mountSettings() {
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(RuntimeConnections);
  app.mount(host);
  unmount = () => app.unmount();
}

function jsonResponse(value: Record<string, unknown>, status = 200) {
  return new Response(JSON.stringify(value), {
    headers: { 'Content-Type': 'application/json' },
    status,
  });
}

function input(label: string) {
  const element = document.querySelector<HTMLInputElement>(
    `input[aria-label="${label}"]`,
  );
  if (!element) throw new Error(`找不到输入框 ${label}`);
  return element;
}

function button(label: string) {
  const element = [
    ...document.querySelectorAll<HTMLButtonElement>('button'),
  ].find((item) => item.textContent?.trim() === label);
  if (!element) throw new Error(`找不到按钮 ${label}`);
  return element;
}

async function type(label: string, value: string) {
  const element = input(label);
  element.value = value;
  element.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();
}

describe('运行设置的数据库连接', () => {
  it('仅提交已填写的连接地址，并在保存后清空输入框', async () => {
    const database = {
      configured: true,
      editable: false,
      source: 'environment',
    };
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'before-save',
          database,
          redis: unset,
          restart_required: false,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'after-save',
          database,
          redis: stored,
          restart_required: true,
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();

    await vi.waitFor(() => expect(input(mysqlLabel).disabled).toBe(true));
    expect(input(mysqlLabel).value).toBe('');
    expect(input(redisLabel).type).toBe('password');
    expect(button('保存连接设置').disabled).toBe(true);

    await type(redisLabel, 'redis://:synthetic-pass@redis.example.test:6379/3');
    button('保存连接设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('重启服务后生效'),
    );

    expect(input(redisLabel).value).toBe('');
    const [path, request] = fetcher.mock.calls[1] ?? [];
    expect(path).toBe(connectionPath);
    expect(request).toMatchObject({
      cache: 'no-store',
      credentials: 'same-origin',
      method: 'PATCH',
      mode: 'same-origin',
      redirect: 'error',
    });
    expect(new Headers(request?.headers).get('X-CSRFToken')).toBe(
      'before-save',
    );
    expect(request?.body).toBe(
      JSON.stringify({
        tron_redis_url: 'redis://:synthetic-pass@redis.example.test:6379/3',
      }),
    );
  });

  it('选择清除后提交空值，其他连接项继续保留', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'clear-token',
          database: stored,
          redis: stored,
          restart_required: false,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'clear-token',
          database: unset,
          redis: stored,
          restart_required: true,
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();

    await vi.waitFor(() => expect(input(mysqlLabel).value).toBe(''));
    expect(button('保存连接设置').disabled).toBe(true);
    const clear = [...document.querySelectorAll('label')]
      .find((label) => label.textContent?.trim() === `清除${mysqlLabel}`)
      ?.querySelector<HTMLInputElement>('input[type="checkbox"]');
    if (!clear) throw new Error('找不到清除地址的选项');
    clear.click();
    await nextTick();
    expect(input(mysqlLabel).disabled).toBe(true);
    button('保存连接设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('重启服务后生效'),
    );
    expect(document.body.textContent).toContain('使用默认 SQLite 数据库');
    expect(fetcher.mock.calls[1]?.[1]?.body).toBe(
      JSON.stringify({ database_url: '' }),
    );
  });

  it('要求管理员登录时沿用同源 Django 会话', async () => {
    const sessionPath = '/api/private-support/session/';
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({ code: 'runtime_connections_forbidden' }, 403),
      )
      .mockResolvedValueOnce(
        jsonResponse({ authenticated: false, csrf_token: 'before-login' }),
      )
      .mockResolvedValueOnce(
        jsonResponse({ authenticated: true, csrf_token: 'after-login' }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'active',
          database: unset,
          redis: unset,
          restart_required: false,
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();

    await vi.waitFor(() => expect(input('管理员账号')).toBeDefined());
    await type('管理员账号', 'test-admin');
    await type('管理员密码', 'synthetic-password');
    button('管理员登录').click();
    await vi.waitFor(() => expect(input(mysqlLabel).disabled).toBe(false));

    expect(
      fetcher.mock.calls.map(([path, request]) => [path, request?.method]),
    ).toEqual([
      [connectionPath, 'GET'],
      [sessionPath, 'GET'],
      [sessionPath, 'POST'],
      [connectionPath, 'GET'],
    ]);
    expect(
      new Headers(fetcher.mock.calls[2]?.[1]?.headers).get('X-CSRFToken'),
    ).toBe('before-login');
    expect(document.body.textContent).not.toContain('管理员密码');
  });

  it('托管部署展示服务端配置状态并省略登录和编辑表单', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({ code: 'runtime_connections_unavailable' }, 403),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();

    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('当前部署通过服务端配置'),
    );
    expect(document.querySelector('input')).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
});
