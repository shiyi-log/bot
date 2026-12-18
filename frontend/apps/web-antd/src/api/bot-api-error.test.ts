import { beforeEach, describe, expect, it, vi } from 'vitest';

import { startTelegramLoginApi } from './telegram-accounts';
import {
  createButtonPresetApi,
  getButtonPresetsApi,
  getTelegramBotApi,
  updateTelegramBotButtonApi,
} from './telegram-bots';
import {
  getTelegramGroupApi,
  getUserNotificationSettingsApi,
  updateUserNotificationSettingsApi,
} from './telegram-directory';

const { request } = vi.hoisted(() => ({ request: vi.fn() }));

vi.mock('./request', () => ({ requestClient: { instance: { request } } }));

describe('Bot API errors', () => {
  beforeEach(() => vi.resetAllMocks());

  it('通知参数读写锁定同一机器人和用户，修改携带版本并保留冲突状态', async () => {
    const url = '/users/39/notification-settings/';
    const params = { bot: 101 };
    const { signal } = new AbortController();
    const data = { revision: 'v1', switches: { transfer: false } };
    request.mockResolvedValueOnce({ data });
    await expect(
      getUserNotificationSettingsApi(39, 101, signal),
    ).resolves.toEqual(data);
    expect(request).toHaveBeenCalledWith(
      expect.objectContaining({ url, params, signal }),
    );

    request.mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 409 },
    });
    await expect(
      updateUserNotificationSettingsApi(39, 101, data),
    ).rejects.toMatchObject({ status: 409 });
    expect(request).toHaveBeenLastCalledWith(
      expect.objectContaining({ url, params, data, method: 'PATCH' }),
    );
  });

  it('retains the DRF conflict status and message for account login', async () => {
    request.mockRejectedValue({
      config: { data: 'do not propagate submitted data' },
      isAxiosError: true,
      response: { data: { detail: '账号状态已更新。' }, status: 409 },
    });

    const phone = '+12025550100';
    await expect(startTelegramLoginApi({ phone })).rejects.toMatchObject({
      detail: '账号状态已更新。',
      name: 'BotApiError',
      status: 409,
    });
    expect(request).toHaveBeenCalledWith({
      data: { phone },
      method: 'POST',
      pageHandlesError: true,
      responseReturn: 'raw',
      timeout: 180_000,
      url: '/telegram-accounts/login/start/',
    });
  });

  it('按钮更新保留字段校验反馈和冲突状态，屏蔽无关字段', async () => {
    const update = () =>
      updateTelegramBotButtonApi(
        23,
        { text: '帮助' },
        {
          bot: 19,
          expected_updated_at: '2026-12-13T11:55:22.012345+08:00',
        },
      );
    request.mockRejectedValueOnce({
      isAxiosError: true,
      response: {
        data: { unrelated: ['无关字段'], text: ['键盘文字已存在。'] },
        status: 400,
      },
    });
    await expect(update()).rejects.toMatchObject({
      detail: '键盘文字已存在。',
      status: 400,
    });
    request.mockRejectedValueOnce({
      isAxiosError: true,
      response: { data: { callback_text: ['回调文案过长。'] }, status: 400 },
    });
    await expect(update()).rejects.toMatchObject({
      detail: '回调文案过长。',
      status: 400,
    });
    request.mockRejectedValueOnce({
      isAxiosError: true,
      response: { data: { parent: ['上级按钮不可用。'] }, status: 400 },
    });
    await expect(update()).rejects.toMatchObject({
      detail: '上级按钮不可用。',
      status: 400,
    });
    request.mockRejectedValueOnce({
      isAxiosError: true,
      response: { data: { preset: ['预设不属于当前机器人。'] }, status: 400 },
    });
    await expect(update()).rejects.toMatchObject({
      detail: '预设不属于当前机器人。',
      status: 400,
    });
    request.mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 409 },
    });
    await expect(update()).rejects.toMatchObject({ status: 409 });
  });

  it('预设按机器人分页查询，保存时保留同名校验反馈', async () => {
    const draft = { bot: 19, callback_text: '', text: '帮助中心', url: '' };
    const preset = { ...draft, id: 80 };
    const params = { bot: draft.bot, page: 1, page_size: 100 };
    const page = { count: 1, next: null, previous: null, results: [preset] };
    request.mockResolvedValueOnce({ data: preset });
    await expect(createButtonPresetApi(draft)).resolves.toEqual(preset);
    expect(request).toHaveBeenCalledWith(
      expect.objectContaining({
        data: draft,
        method: 'POST',
        url: '/button-presets/',
      }),
    );
    request.mockResolvedValueOnce({ data: page });
    await expect(getButtonPresetsApi(params)).resolves.toEqual(page);
    expect(request).toHaveBeenLastCalledWith(
      expect.objectContaining({ params, url: '/button-presets/' }),
    );
    request.mockRejectedValueOnce({
      isAxiosError: true,
      response: { data: { text: ['预设文字已被使用。'] }, status: 400 },
    });
    await expect(createButtonPresetApi(draft)).rejects.toMatchObject({
      detail: '预设文字已被使用。',
      status: 400,
    });
  });

  it('returns an exact bot outside the first page and reports a missing group', async () => {
    request.mockResolvedValueOnce({ data: { id: 101, name: '测试机器人' } });
    request.mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 404 },
    });

    await expect(getTelegramBotApi(101)).resolves.toEqual({
      id: 101,
      name: '测试机器人',
    });
    await expect(getTelegramGroupApi(102, 101)).rejects.toMatchObject({
      status: 404,
    });
    expect(request).toHaveBeenNthCalledWith(
      1,
      expect.objectContaining({ url: '/bots/101/' }),
    );
    expect(request).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({ url: '/groups/102/' }),
    );
  });
});
