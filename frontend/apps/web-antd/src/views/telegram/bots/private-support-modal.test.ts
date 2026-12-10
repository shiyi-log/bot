import { createApp, h, nextTick, shallowRef } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';

import PrivateSupportModal from './private-support-modal.vue';

const ADMIN_ID_FIELD = 'textarea:not([aria-hidden="true"])';
let unmount: (() => void) | undefined;

afterEach(() => {
  unmount?.();
  unmount = undefined;
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

function mountDialog() {
  const component = shallowRef<InstanceType<typeof PrivateSupportModal>>();
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp({
    render: () => h(PrivateSupportModal, { ref: component }),
  });
  app.mount(host);
  unmount = () => app.unmount();
  if (!component.value) throw new Error('客服设置对话框未挂载');
  return component.value;
}

function jsonResponse(data: Record<string, unknown>, status = 200) {
  return new Response(JSON.stringify(data), {
    headers: { 'Content-Type': 'application/json' },
    status,
  });
}

function inputValue(selector: string, value: string) {
  const input = document.querySelector<HTMLInputElement | HTMLTextAreaElement>(
    selector,
  );
  if (!input) throw new Error(`找不到输入框 ${selector}`);
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  return nextTick();
}

function button(name: string) {
  const control = [
    ...document.querySelectorAll<HTMLButtonElement>('button'),
  ].find((item) => item.textContent?.replace(/\s+/gu, '') === name);
  if (!control) throw new Error(`找不到按钮 ${name}`);
  return control;
}

describe('机器人私聊客服设置', () => {
  it('登录后用新 CSRF 令牌保存当前机器人的大整数 ID，再退出会话', async () => {
    const botSettings = '/api/private-support/bots/19/settings/';
    const session = '/api/private-support/session/';
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({ authenticated: false, csrf_token: 'pre-login' }),
      )
      .mockResolvedValueOnce(
        jsonResponse({ authenticated: true, csrf_token: 'post-login' }),
      )
      .mockResolvedValueOnce(jsonResponse({ admin_chat_ids: ['42'] }))
      .mockResolvedValueOnce(
        jsonResponse({ admin_chat_ids: ['9223372036854775807'] }),
      )
      .mockResolvedValueOnce(
        jsonResponse({ authenticated: false, csrf_token: 'post-logout' }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountDialog().open({ id: 19, name: '测试机器人' });

    await vi.waitFor(() =>
      expect(document.querySelector('input[type="password"]')).toBeTruthy(),
    );
    expect(fetcher.mock.calls.map(([path]) => path)).toEqual([session]);
    await inputValue('input[autocomplete="username"]', 'admin');
    await inputValue('input[type="password"]', 'synthetic-password');
    button('登录').click();

    await vi.waitFor(() =>
      expect(
        document.querySelector<HTMLTextAreaElement>(ADMIN_ID_FIELD)?.value,
      ).toBe('42'),
    );
    expect(fetcher.mock.calls.map(([path]) => path)).toEqual([
      session,
      session,
      botSettings,
    ]);
    const login = fetcher.mock.calls[1]?.[1];
    expect(login).toMatchObject({ credentials: 'same-origin', method: 'POST' });
    expect(new Headers(login?.headers).get('X-CSRFToken')).toBe('pre-login');
    expect(login?.body).toBe(
      '{"username":"admin","password":"synthetic-password"}',
    );

    await inputValue(ADMIN_ID_FIELD, '9223372036854775807');
    button('保存客服设置').click();
    await vi.waitFor(() => {
      expect(fetcher).toHaveBeenCalledTimes(4);
      expect(button('退出登录').disabled).toBe(false);
    });
    const save = fetcher.mock.calls[3]?.[1];
    expect(fetcher.mock.calls[3]?.[0]).toBe(botSettings);
    expect(save).toMatchObject({
      body: '{"admin_chat_ids":["9223372036854775807"]}',
      credentials: 'same-origin',
      method: 'PUT',
    });
    const saveHeaders = new Headers(save?.headers);
    expect(saveHeaders.get('X-CSRFToken')).toBe('post-login');
    expect(saveHeaders.has('Authorization')).toBe(false);

    button('退出登录').click();
    await vi.waitFor(() =>
      expect(document.querySelector('input[type="password"]')).toBeTruthy(),
    );
    const logout = fetcher.mock.calls[4]?.[1];
    expect(logout).toMatchObject({
      credentials: 'same-origin',
      method: 'DELETE',
    });
    expect(new Headers(logout?.headers).get('X-CSRFToken')).toBe('post-login');
    expect(document.querySelector(ADMIN_ID_FIELD)).toBeNull();
  });

  it('保存时若会话已结束，清除名单并要求重新登录', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({ authenticated: true, csrf_token: 'active' }),
      )
      .mockResolvedValueOnce(jsonResponse({ admin_chat_ids: ['42'] }))
      .mockResolvedValueOnce(jsonResponse({ detail: '请登录。' }, 401))
      .mockResolvedValueOnce(
        jsonResponse({ authenticated: false, csrf_token: 'expired' }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountDialog().open({ id: 19, name: '测试机器人' });

    await vi.waitFor(() =>
      expect(document.querySelector(ADMIN_ID_FIELD)).toBeTruthy(),
    );
    await inputValue(ADMIN_ID_FIELD, '43');
    button('保存客服设置').click();

    await vi.waitFor(() =>
      expect(document.querySelector('input[type="password"]')).toBeTruthy(),
    );
    expect(document.querySelector(ADMIN_ID_FIELD)).toBeNull();
    expect(document.body.textContent).toContain(
      '客服设置会话已结束，请重新登录。',
    );
    expect(fetcher.mock.calls.map(([, request]) => request?.method)).toEqual([
      'GET',
      'GET',
      'PUT',
      'GET',
    ]);
  });
});
