import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  getPrivateSupportSession,
  getPrivateSupportSettings,
  parseSupportAdminChatIds,
  savePrivateSupportSettings,
} from './private-support';

afterEach(() => vi.unstubAllGlobals());

describe('私聊客服设置请求', () => {
  it('保留显式本地授权，兼容旧会话响应并拒绝非布尔授权值', async () => {
    const credentials = { authenticated: false, csrf_token: 'csrf' };
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response(JSON.stringify(credentials)))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ...credentials, local_access: true })),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ...credentials, local_access: 'true' })),
      );
    vi.stubGlobal('fetch', fetcher);
    const { signal } = new AbortController();

    await expect(getPrivateSupportSession(signal)).resolves.toEqual({
      ...credentials,
      local_access: false,
    });
    await expect(getPrivateSupportSession(signal)).resolves.toEqual({
      ...credentials,
      local_access: true,
    });
    await expect(getPrivateSupportSession(signal)).rejects.toThrow(
      '会话响应无效',
    );
  });

  it('保留 Telegram 用户 ID 的完整精度，并允许清空名单', () => {
    expect(parseSupportAdminChatIds(' 1 \r\n9223372036854775807\n')).toEqual([
      '1',
      '9223372036854775807',
    ]);
    expect(parseSupportAdminChatIds(' \n')).toEqual([]);
  });

  it.each([
    '0',
    '-100',
    '01',
    '1e5',
    '1.0',
    '1 2',
    '１２',
    '9223372036854775808',
  ])('拒绝非规范 ID %s', (id) => {
    expect(() => parseSupportAdminChatIds(id)).toThrow('有效的正整数');
  });

  it('去重并保留管理员输入顺序', () => {
    expect(
      parseSupportAdminChatIds('9007199254740993\n1\n 9007199254740993'),
    ).toEqual(['9007199254740993', '1']);
  });

  it('拒绝以 JSON 数字表示的管理员 ID', async () => {
    vi.stubGlobal(
      'fetch',
      vi
        .fn()
        .mockResolvedValue(
          new Response('{"admin_chat_ids":[42],"telegram_bot_id":"100"}'),
        ),
    );
    await expect(
      getPrivateSupportSettings(1, new AbortController().signal),
    ).rejects.toThrow('响应无效');
  });

  it.each([
    '{"admin_chat_ids":[]}',
    '{"admin_chat_ids":[],"telegram_bot_id":100}',
  ])('拒绝缺失或未以字符串表示的机器人 ID', async (data) => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(data)));
    await expect(
      getPrivateSupportSettings(1, new AbortController().signal),
    ).rejects.toThrow('响应无效');
  });

  it('没有可用身份时保存清空请求仍携带 null', async () => {
    const settings = { admin_chat_ids: [], telegram_bot_id: null };
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(new Response(JSON.stringify(settings)));
    vi.stubGlobal('fetch', fetcher);
    await expect(
      savePrivateSupportSettings(
        1,
        settings,
        'csrf',
        new AbortController().signal,
      ),
    ).resolves.toEqual(settings);
    expect(fetcher.mock.calls[0]?.[1]?.body).toBe(
      '{"admin_chat_ids":[],"telegram_bot_id":null}',
    );
  });

  it('保留非 JSON 响应的会话拒绝状态', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response('<html></html>', { status: 403 })),
    );
    await expect(
      getPrivateSupportSettings(1, new AbortController().signal),
    ).rejects.toMatchObject({ status: 403 });
  });
});
