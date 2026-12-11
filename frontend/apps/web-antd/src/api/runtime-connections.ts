export interface RuntimeConnectionStatus {
  configured: boolean;
  editable: boolean;
  source: 'default' | 'environment' | 'settings';
}

export interface RuntimeConnections {
  csrf_token: string;
  database: RuntimeConnectionStatus;
  redis: RuntimeConnectionStatus;
  restart_required: boolean;
}

export interface RuntimeConnectionsUpdate {
  database_url?: string;
  tron_redis_url?: string;
}

export type RuntimeConnectionField = keyof RuntimeConnectionsUpdate;

export class RuntimeConnectionsApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string | undefined,
    readonly invalidFields: RuntimeConnectionField[],
  ) {
    super('连接设置请求失败。');
    this.name = 'RuntimeConnectionsApiError';
  }
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function readConnection(value: unknown): RuntimeConnectionStatus {
  if (
    !isObject(value) ||
    typeof value.configured !== 'boolean' ||
    typeof value.editable !== 'boolean' ||
    (value.source !== 'default' &&
      value.source !== 'environment' &&
      value.source !== 'settings')
  ) {
    throw new Error('连接状态响应无效。');
  }
  return {
    configured: value.configured,
    editable: value.editable,
    source: value.source,
  };
}

async function connectionRequest(
  signal: AbortSignal,
  mutation?: { csrfToken: string; payload: RuntimeConnectionsUpdate },
): Promise<RuntimeConnections> {
  const headers = new Headers({ Accept: 'application/json' });
  if (mutation) {
    headers.set('Content-Type', 'application/json');
    headers.set('X-CSRFToken', mutation.csrfToken);
  }
  const response = await fetch('/api/runtime-connections/', {
    body: mutation ? JSON.stringify(mutation.payload) : undefined,
    cache: 'no-store',
    credentials: 'same-origin',
    headers,
    method: mutation ? 'PATCH' : 'GET',
    mode: 'same-origin',
    redirect: 'error',
    signal,
  });
  const value: unknown = await response.json().catch(() => undefined);
  if (!response.ok) {
    const code = isObject(value) ? value.code : undefined;
    const errors = isObject(value) ? value.field_errors : undefined;
    const fields: RuntimeConnectionField[] = ['database_url', 'tron_redis_url'];
    throw new RuntimeConnectionsApiError(
      response.status,
      typeof code === 'string' ? code : undefined,
      isObject(errors) ? fields.filter((field) => field in errors) : [],
    );
  }

  if (!isObject(value) || typeof value.restart_required !== 'boolean') {
    throw new Error('连接状态响应无效。');
  }
  const token = value.csrf_token ?? mutation?.csrfToken;
  if (typeof token !== 'string' || !token) {
    throw new Error('连接设置会话响应无效。');
  }
  // 仅保留已知的配置状态，保存的连接串永远不会读回表单。
  return {
    csrf_token: token,
    database: readConnection(value.database),
    redis: readConnection(value.redis),
    restart_required: value.restart_required,
  };
}

export function getRuntimeConnections(signal: AbortSignal) {
  return connectionRequest(signal);
}

export function saveRuntimeConnections(
  payload: RuntimeConnectionsUpdate,
  csrfToken: string,
  signal: AbortSignal,
) {
  return connectionRequest(signal, { csrfToken, payload });
}
