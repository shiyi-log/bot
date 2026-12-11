export type PrivateSupportSession = {
  authenticated: boolean;
  csrf_token: string;
  local_access: boolean;
};

export type PrivateSupportSettings = {
  admin_chat_ids: string[];
  telegram_bot_id: null | string;
};

type PrivateSupportMutation = {
  body?: Record<string, unknown>;
  csrfToken: string;
  method: 'DELETE' | 'POST' | 'PUT';
};

const API_ROOT = '/api/private-support';
const MAX_TELEGRAM_ID = '9223372036854775807';

export class PrivateSupportApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = 'PrivateSupportApiError';
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function isTelegramId(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    /^[1-9][0-9]{0,18}$/u.test(value) &&
    (value.length < MAX_TELEGRAM_ID.length || value <= MAX_TELEGRAM_ID)
  );
}

export function parseSupportAdminChatIds(value: string): string[] {
  const ids = value
    .split(/\r?\n/u)
    .map((line) => line.trim())
    .filter(Boolean);
  if (!ids.every(isTelegramId)) {
    throw new Error('每行请输入一个有效的正整数 Telegram 用户 ID。');
  }
  return [...new Set(ids)];
}

async function privateSupportRequest(
  path: string,
  signal: AbortSignal,
  mutation?: PrivateSupportMutation,
): Promise<unknown> {
  const headers = new Headers({ Accept: 'application/json' });
  if (mutation) {
    headers.set('X-CSRFToken', mutation.csrfToken);
    if (mutation.body) {
      headers.set('Content-Type', 'application/json');
    }
  }

  const response = await fetch(`${API_ROOT}${path}`, {
    body: mutation?.body ? JSON.stringify(mutation.body) : undefined,
    cache: 'no-store',
    credentials: 'same-origin',
    headers,
    method: mutation?.method ?? 'GET',
    mode: 'same-origin',
    redirect: 'error',
    signal,
  });
  const data: unknown = await response.json().catch(() => undefined);
  if (!response.ok) {
    const detail =
      isObject(data) && typeof data.detail === 'string' ? data.detail : '';
    throw new PrivateSupportApiError(response.status, detail);
  }
  return data;
}

function readSession(data: unknown): PrivateSupportSession {
  if (
    !isObject(data) ||
    typeof data.authenticated !== 'boolean' ||
    typeof data.csrf_token !== 'string' ||
    !data.csrf_token ||
    (data.local_access !== undefined && typeof data.local_access !== 'boolean')
  ) {
    throw new Error('客服设置会话响应无效。');
  }
  return {
    authenticated: data.authenticated,
    csrf_token: data.csrf_token,
    local_access: data.local_access ?? false,
  };
}

function readSettings(data: unknown): PrivateSupportSettings {
  if (
    !isObject(data) ||
    !Array.isArray(data.admin_chat_ids) ||
    !data.admin_chat_ids.every(isTelegramId) ||
    (data.telegram_bot_id !== null && !isTelegramId(data.telegram_bot_id))
  ) {
    throw new Error('客服设置响应无效。');
  }
  return {
    admin_chat_ids: data.admin_chat_ids,
    telegram_bot_id: data.telegram_bot_id,
  };
}

export async function getPrivateSupportSession(signal: AbortSignal) {
  return readSession(await privateSupportRequest('/session/', signal));
}

export async function loginPrivateSupport(
  credentials: { password: string; username: string },
  csrfToken: string,
  signal: AbortSignal,
) {
  return readSession(
    await privateSupportRequest('/session/', signal, {
      body: credentials,
      csrfToken,
      method: 'POST',
    }),
  );
}

export async function logoutPrivateSupport(
  csrfToken: string,
  signal: AbortSignal,
) {
  return readSession(
    await privateSupportRequest('/session/', signal, {
      csrfToken,
      method: 'DELETE',
    }),
  );
}

export async function getPrivateSupportSettings(
  botId: number,
  signal: AbortSignal,
) {
  return readSettings(
    await privateSupportRequest(`/bots/${botId}/settings/`, signal),
  );
}

export async function savePrivateSupportSettings(
  botId: number,
  settings: PrivateSupportSettings,
  csrfToken: string,
  signal: AbortSignal,
) {
  return readSettings(
    await privateSupportRequest(`/bots/${botId}/settings/`, signal, {
      body: settings,
      csrfToken,
      method: 'PUT',
    }),
  );
}
