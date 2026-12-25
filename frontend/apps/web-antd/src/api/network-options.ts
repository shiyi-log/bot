import { BotApiError, requestBotApi } from './bot-api-error';

interface OptionStatus {
  configured: boolean;
  invalid: boolean;
  source: 'database' | 'environment';
  version: number;
}

export interface PendingOption extends OptionStatus {
  allowed_hosts: string;
  api_key_configured: boolean;
  key: 'pending';
  url_configured: boolean;
}

export interface SmtpOption extends OptionStatus {
  host: string;
  key: 'smtp';
  password_configured: boolean;
  port: number;
  sender_configured: boolean;
  user_configured: boolean;
}

interface TargetOption extends OptionStatus {
  count: number;
  key: 'email' | 'webhook';
}

export type NetworkOption = PendingOption | SmtpOption | TargetOption;
export type NetworkOptionKey = NetworkOption['key'];

export type NetworkOptionChanges =
  | { allowed_hosts?: string; api_key?: string; url?: string }
  | { clear: true }
  | {
      host?: string;
      password?: string;
      port?: number;
      sender?: string;
      user?: string;
    }
  | { targets: Record<string, string> };

function invalid(): never {
  throw new BotApiError(undefined, '网络配置响应无效，请重新读取。');
}

// 只保留公开状态，忽略服务端意外返回的目标、绑定码和密钥原文。
function readOption(data: NetworkOption): NetworkOption {
  const { configured, invalid: unreadable, key, source, version } = data;
  if (
    typeof configured !== 'boolean' ||
    typeof unreadable !== 'boolean' ||
    !['database', 'environment'].includes(source) ||
    !Number.isSafeInteger(version) ||
    version < 0
  )
    return invalid();
  const status = { configured, invalid: unreadable, source, version };
  switch (key) {
    case 'pending': {
      const { allowed_hosts, api_key_configured, url_configured } = data;
      if (
        typeof allowed_hosts !== 'string' ||
        typeof api_key_configured !== 'boolean' ||
        typeof url_configured !== 'boolean'
      )
        return invalid();
      return {
        ...status,
        key,
        allowed_hosts,
        api_key_configured,
        url_configured,
      };
    }
    case 'smtp': {
      const {
        host,
        password_configured,
        port,
        sender_configured,
        user_configured,
      } = data;
      if (
        typeof host !== 'string' ||
        !Number.isInteger(port) ||
        port < 1 ||
        port > 65_535 ||
        [password_configured, sender_configured, user_configured].some(
          (value) => typeof value !== 'boolean',
        )
      )
        return invalid();
      return {
        ...status,
        key,
        host,
        password_configured,
        port,
        sender_configured,
        user_configured,
      };
    }
    case 'email':
    case 'webhook': {
      if (!Number.isSafeInteger(data.count) || data.count < 0) return invalid();
      return { ...status, key, count: data.count };
    }
    default: {
      return invalid();
    }
  }
}

export async function getNetworkOptionsApi(signal: AbortSignal) {
  const response = await requestBotApi<{ options: NetworkOption[] }>(
    '/network-options/',
    { signal, timeout: 10_000 },
  );
  const options = response.options.map(readOption);
  if (
    options.length !== 4 ||
    new Set(options.map((row) => row.key)).size !== 4
  ) {
    return invalid();
  }
  return options;
}

export async function updateNetworkOptionApi(
  { key, version }: NetworkOption,
  changes: NetworkOptionChanges,
) {
  try {
    const response = await requestBotApi<NetworkOption>(
      `/network-options/${key}/`,
      { data: { version, ...changes }, method: 'PATCH', timeout: 15_000 },
    );
    const next = readOption(response);
    const configured = !('clear' in changes);
    if (
      next.key !== key ||
      next.version !== version + 1 ||
      next.source !== 'database' ||
      next.invalid ||
      next.configured !== configured
    )
      return invalid();
    return next;
  } catch (error) {
    // 敏感字段可能出现在校验响应中。组件仅依据状态码提供操作指引。
    throw new BotApiError(
      error instanceof BotApiError ? error.status : undefined,
      '无法确认网络配置保存结果。',
    );
  }
}
