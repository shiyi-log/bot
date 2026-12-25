import { BotApiError, requestBotApi } from './bot-api-error';

export interface BarkRuntimeStatus {
  account_network_enabled: boolean;
  listener_running: boolean;
  network_enabled: boolean;
  worker_running: boolean;
}

export async function getBarkRuntimeStatusApi(signal: AbortSignal) {
  const {
    account_network_enabled,
    listener_running,
    network_enabled,
    worker_running,
  } = await requestBotApi<BarkRuntimeStatus>('/bark/runtime-status/', {
    signal,
  });
  const status = {
    account_network_enabled,
    listener_running,
    network_enabled,
    worker_running,
  };
  if (Object.values(status).some((value) => typeof value !== 'boolean')) {
    throw new Error('个人 Bark 运行状态不完整。');
  }
  return status;
}

export interface BarkDevice {
  bot: number;
  bound: boolean;
  can_edit: boolean;
  enabled: boolean;
  masked_key: null | string;
  private_enabled: boolean;
  revision: string;
  user: number;
}

interface DeviceUpdate {
  device_key: string;
  revision: string;
}

async function requestDevice(
  id: number,
  bot: number,
  update?: DeviceUpdate,
  signal?: AbortSignal,
): Promise<BarkDevice> {
  try {
    const response = await requestBotApi<BarkDevice>(
      `/users/${id}/bark-device/`,
      {
        method: update ? 'PATCH' : 'GET',
        params: { bot },
        ...(update
          ? {
              data: {
                revision: update.revision,
                device_key: update.device_key,
              },
            }
          : { signal }),
      },
    );
    const { bound, can_edit, enabled, masked_key, private_enabled, revision } =
      response;
    if (
      response.user !== id ||
      response.bot !== bot ||
      typeof revision !== 'string' ||
      !revision ||
      typeof bound !== 'boolean' ||
      typeof enabled !== 'boolean' ||
      typeof private_enabled !== 'boolean' ||
      typeof can_edit !== 'boolean' ||
      (masked_key !== null &&
        (!bound ||
          typeof masked_key !== 'string' ||
          !/^•{8}[\w-]{4}$/u.test(masked_key)))
    ) {
      throw new Error('设备响应无效');
    }
    // 仅保留明确许可的状态字段，避免服务端误返回的原文进入组件状态。
    return {
      bot,
      bound,
      can_edit,
      enabled,
      masked_key,
      private_enabled,
      revision,
      user: id,
    };
  } catch (error) {
    // 设备输入属于敏感信息，禁止透传服务端校验文案和请求体。
    throw new BotApiError(
      error instanceof BotApiError ? error.status : undefined,
      '无法确认 Bark 设备状态。',
    );
  }
}

export function getBarkDeviceApi(id: number, bot: number, signal: AbortSignal) {
  return requestDevice(id, bot, undefined, signal);
}

export function updateBarkDeviceApi(
  id: number,
  bot: number,
  data: DeviceUpdate,
) {
  return requestDevice(id, bot, data);
}
