import { afterEach, expect, it, vi } from 'vitest';

import { getBarkDeviceApi, updateBarkDeviceApi } from '#/api/bark-device';

const request = vi.hoisted(() => vi.fn());
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));

const device = {
  bot: 101,
  bound: true,
  can_edit: true,
  enabled: true,
  masked_key: '••••••••dEm0',
  private_enabled: true,
  revision: 'v1',
  user: 39,
};
const url = '/users/39/bark-device/';
const params = { bot: device.bot };
const update = { device_key: 'synthetic-device-dEm0', revision: 'v1' };

afterEach(() => {
  request.mockReset();
});

it('按机器人与用户读取设备，保留取消信号且不透传明文字段', async () => {
  const { signal } = new AbortController();
  request.mockResolvedValueOnce({ data: { ...device, ...update } });
  await expect(getBarkDeviceApi(39, 101, signal)).resolves.toEqual(device);
  expect(request).toHaveBeenCalledWith(
    expect.objectContaining({ url, params, signal, pageHandlesError: true }),
  );
  expect(request.mock.calls[0]?.[0].method ?? 'GET').toBe('GET');
});

it('只读用户查看未绑定设备时返回空掩码', async () => {
  const unbound = {
    ...device,
    bound: false,
    can_edit: false,
    enabled: false,
    masked_key: null,
    private_enabled: false,
  };
  request.mockResolvedValueOnce({ data: unbound });
  await expect(
    getBarkDeviceApi(39, 101, new AbortController().signal),
  ).resolves.toEqual(unbound);
});

it('旧绑定无法生成掩码时保留绑定状态，不使用密钥原文替代', async () => {
  const legacy = { ...device, masked_key: null };
  request.mockResolvedValueOnce({ data: { ...legacy, ...update } });
  await expect(
    getBarkDeviceApi(39, 101, new AbortController().signal),
  ).resolves.toEqual(legacy);
});

it('换绑只提交新密钥和版本，并采用返回的暂停状态', async () => {
  const saved = {
    ...device,
    enabled: false,
    private_enabled: false,
    revision: 'v2',
  };
  request.mockResolvedValueOnce({ data: saved });
  const input = { ...update, bot: 999, user: 777, enabled: true };
  await expect(updateBarkDeviceApi(39, 101, input)).resolves.toEqual(saved);
  expect(request).toHaveBeenCalledWith(
    expect.objectContaining({ url, params, method: 'PATCH', data: update }),
  );
});

it.each([
  { bot: 102 },
  { user: 40 },
  { can_edit: 'false' },
  { bound: false, masked_key: device.masked_key },
  { masked_key: update.device_key },
  { masked_key: '••••dEm0' },
  { masked_key: '••••••••extra' },
])('拒绝与目标或脱敏契约不符的设备响应 %#', async (fields) => {
  request.mockResolvedValueOnce({ data: { ...device, ...fields } });
  await expect(
    getBarkDeviceApi(39, 101, new AbortController().signal),
  ).rejects.toBeInstanceOf(Error);
});

it('换绑冲突不重放写请求，错误保留状态码并剔除回显的密钥', async () => {
  request.mockRejectedValueOnce({
    config: { data: update },
    isAxiosError: true,
    response: { data: { detail: update.device_key }, status: 409 },
  });
  const error: unknown = await updateBarkDeviceApi(39, 101, update).catch(
    (error_: unknown) => error_,
  );
  expect(error).toMatchObject({ status: 409 });
  expect(String(error)).not.toContain(update.device_key);
  expect(JSON.stringify(error)).not.toContain(update.device_key);
  expect(request).toHaveBeenCalledOnce();
});
