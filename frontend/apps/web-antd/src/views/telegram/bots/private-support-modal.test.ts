import { createApp, h, nextTick, shallowRef } from 'vue';
import { afterEach, describe, expect, it, vi } from 'vitest';

import PrivateSupportModal from './private-support-modal.vue';

const ADMIN_ID_FIELD = 'textarea:not([aria-hidden="true"])';
const LOADED_BOT_ID = '9007199254740993';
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
  it('受信任的本地会话直接读取和保存名单，无需登录或退出', async () => {
    const sessionPath = '/api/private-support/session/';
    const settingsPath = '/api/private-support/bots/19/settings/';
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          authenticated: false,
          csrf_token: 'local',
          local_access: true,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          admin_chat_ids: ['42'],
          telegram_bot_id: LOADED_BOT_ID,
        }),
      )
      .mockResolvedValueOnce(jsonResponse({ detail: '请求校验已过期。' }, 403))
      .mockResolvedValueOnce(
        jsonResponse({
          authenticated: false,
          csrf_token: 'renewed',
          local_access: true,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          admin_chat_ids: ['43'],
          telegram_bot_id: LOADED_BOT_ID,
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountDialog().open({ id: 19, name: '测试机器人' });

    await vi.waitFor(() =>
      expect(
        document.querySelector<HTMLTextAreaElement>(ADMIN_ID_FIELD)?.value,
      ).toBe('42'),
    );
    expect(document.querySelector('input[autocomplete="username"]')).toBeNull();
    expect(document.querySelector('input[type="password"]')).toBeNull();
    expect(document.body.textContent).not.toContain('退出登录');

    await inputValue(ADMIN_ID_FIELD, '43');
    button('保存客服设置').click();
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain('请求校验已过期。');
      expect(button('保存客服设置').disabled).toBe(false);
    });
    expect(document.querySelector('input[type="password"]')).toBeNull();
    expect(
      document.querySelector<HTMLTextAreaElement>(ADMIN_ID_FIELD)?.value,
    ).toBe('43');
    button('保存客服设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('客服设置已保存'),
    );

    expect(
      fetcher.mock.calls.map(([path, request]) => [path, request?.method]),
    ).toEqual([
      [sessionPath, 'GET'],
      [settingsPath, 'GET'],
      [settingsPath, 'PUT'],
      [sessionPath, 'GET'],
      [settingsPath, 'PUT'],
    ]);
    expect(
      new Headers(fetcher.mock.calls[2]?.[1]?.headers).get('X-CSRFToken'),
    ).toBe('local');
    expect(
      new Headers(fetcher.mock.calls[4]?.[1]?.headers).get('X-CSRFToken'),
    ).toBe('renewed');
  });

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
      .mockResolvedValueOnce(
        jsonResponse({
          admin_chat_ids: ['42'],
          telegram_bot_id: LOADED_BOT_ID,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          admin_chat_ids: ['9223372036854775807'],
          telegram_bot_id: LOADED_BOT_ID,
        }),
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
      body: '{"admin_chat_ids":["9223372036854775807"],"telegram_bot_id":"9007199254740993"}',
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
      .mockResolvedValueOnce(
        jsonResponse({
          admin_chat_ids: ['42'],
          telegram_bot_id: LOADED_BOT_ID,
        }),
      )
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

  it('机器人身份变更时立即丢弃旧名单，重新读取并等待再次保存', async () => {
    const currentBotId = '9007199254740995';
    const freshSettings = {
      admin_chat_ids: ['77'],
      telegram_bot_id: currentBotId,
    };
    let respondToReload: (response: Response) => void = () => {};
    const reload = new Promise<Response>((resolve) => {
      respondToReload = resolve;
    });
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({ authenticated: true, csrf_token: 'active' }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          admin_chat_ids: ['42'],
          telegram_bot_id: LOADED_BOT_ID,
        }),
      )
      .mockResolvedValueOnce(jsonResponse({ detail: '身份已变更。' }, 409))
      .mockReturnValueOnce(reload)
      .mockResolvedValueOnce(jsonResponse(freshSettings));
    vi.stubGlobal('fetch', fetcher);
    mountDialog().open({ id: 19, name: '测试机器人' });

    await vi.waitFor(() =>
      expect(document.querySelector(ADMIN_ID_FIELD)).toBeTruthy(),
    );
    await inputValue(ADMIN_ID_FIELD, '43');
    button('保存客服设置').click();

    await vi.waitFor(() => {
      expect(fetcher).toHaveBeenCalledTimes(4);
      expect(document.querySelector(ADMIN_ID_FIELD)).toBeNull();
    });
    const [settingsPath, reread] = fetcher.mock.calls[3] ?? [];
    expect(settingsPath).toBe('/api/private-support/bots/19/settings/');
    expect(reread?.method).toBe('GET');
    expect(document.body.textContent).toContain(
      '机器人 Telegram 身份已变更，已清除原输入。',
    );
    expect(document.body.textContent).not.toContain(LOADED_BOT_ID);

    respondToReload(jsonResponse(freshSettings));
    await vi.waitFor(() =>
      expect(
        document.querySelector<HTMLTextAreaElement>(ADMIN_ID_FIELD)?.value,
      ).toBe('77'),
    );
    expect(document.body.textContent).toContain(currentBotId);
    expect(fetcher).toHaveBeenCalledTimes(4);

    button('保存客服设置').click();
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(5));
    expect(fetcher.mock.calls[4]?.[1]?.body).toBe(
      JSON.stringify(freshSettings),
    );
  });
});
