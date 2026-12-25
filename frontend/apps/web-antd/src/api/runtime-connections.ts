export interface RuntimeConnectionOptions {
  port: number;
  username_configured: boolean;
  password_configured: boolean;
  db?: number;
  tls?: boolean;
}

export interface RuntimeConnectionStatus {
  configured: boolean;
  editable: boolean;
  source: 'default' | 'environment' | 'settings';
  status: RuntimeConnectionHealth;
  checked_at: null | string;
  options?: RuntimeConnectionOptions;
  engine?: 'mysql' | 'sqlite' | 'unknown';
  lifecycle?: RuntimeConnectionLifecycle;
}

interface RuntimeConnectionLifecycle {
  saved_version: null | string;
  effective_version: string;
  effective_at: string;
  next_start_version: string;
  pending_restart: boolean;
  fallback_used: boolean;
  fallback_source: 'environment' | 'settings' | null;
  check_reason:
    | 'database_check_failed'
    | 'redis_check_failed'
    | 'redis_not_configured'
    | null;
}

export type RuntimeConnectionHealth =
  | 'connected'
  | 'disconnected'
  | 'not_configured'
  | 'unknown';

export interface RuntimeConnections {
  csrf_token: string;
  database: RuntimeConnectionStatus;
  managed: boolean;
  redis: RuntimeConnectionStatus;
  restart_required: boolean;
  revision?: string;
  save_result?: {
    before_revision: string;
    state: 'saved' | 'unchanged';
    verified: boolean;
  };
}

interface ConnectionChanges {
  host?: string;
  port?: number;
  username?: string;
  password?: string;
}

export interface RuntimeConnectionsUpdate {
  database?: ConnectionChanges & { name?: string };
  redis?: ConnectionChanges & { db?: number; tls?: boolean };
  database_url?: string;
  tron_redis_url?: string;
}

type ConnectionMutation =
  | RuntimeConnectionsUpdate
  | {
      restore_startup: ('database' | 'redis')[];
    };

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

function readOptions(value: unknown, redis: boolean): RuntimeConnectionOptions {
  if (
    !isObject(value) ||
    typeof value.port !== 'number' ||
    !Number.isInteger(value.port) ||
    value.port < 1 ||
    value.port > 65_535 ||
    typeof value.username_configured !== 'boolean' ||
    typeof value.password_configured !== 'boolean'
  )
    throw new Error('连接配置响应无效。');
  const options: RuntimeConnectionOptions = {
    port: value.port,
    username_configured: value.username_configured,
    password_configured: value.password_configured,
  };
  if (redis) {
    if (
      typeof value.db !== 'number' ||
      !Number.isInteger(value.db) ||
      value.db < 0 ||
      value.db > 2_147_483_647 ||
      typeof value.tls !== 'boolean'
    )
      throw new Error('Redis 配置响应无效。');
    options.db = value.db;
    options.tls = value.tls;
  }
  return options;
}

function readConnection(
  value: unknown,
  redis = false,
): RuntimeConnectionStatus {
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
  const status = value.status;
  const checkedAt = value.checked_at;
  const engine = value.engine;
  return {
    configured: value.configured,
    editable: value.editable,
    source: value.source,
    status:
      status === 'connected' ||
      status === 'disconnected' ||
      status === 'not_configured'
        ? status
        : 'unknown',
    checked_at:
      typeof checkedAt === 'string' && Number.isFinite(Date.parse(checkedAt))
        ? checkedAt
        : null,
    options:
      value.editable && value.options !== undefined
        ? readOptions(value.options, redis)
        : undefined,
    ...(redis ||
    (engine !== 'sqlite' && engine !== 'mysql' && engine !== 'unknown')
      ? {}
      : { engine }),
  };
}

function isVersion(value: unknown): value is string {
  return typeof value === 'string' && /^[a-f0-9]{32}$/u.test(value);
}

function readLifecycle(
  value: unknown,
  key: 'database' | 'redis',
  connection: RuntimeConnectionStatus,
): RuntimeConnectionLifecycle {
  if (!isObject(value)) throw new Error('连接版本响应无效。');
  const {
    saved_version,
    effective_version,
    effective_at,
    next_start_version,
    pending_restart,
    fallback_used,
    fallback_source,
    check_reason,
  } = value;
  if (
    (saved_version !== null && !isVersion(saved_version)) ||
    !isVersion(effective_version) ||
    !isVersion(next_start_version) ||
    typeof effective_at !== 'string' ||
    !Number.isFinite(Date.parse(effective_at)) ||
    pending_restart !== (effective_version !== next_start_version) ||
    (fallback_source !== null &&
      fallback_source !== 'environment' &&
      fallback_source !== 'settings') ||
    fallback_used !== (fallback_source !== null) ||
    (fallback_used && (key !== 'redis' || !connection.configured)) ||
    (check_reason !== null &&
      check_reason !== 'database_check_failed' &&
      check_reason !== 'redis_check_failed' &&
      check_reason !== 'redis_not_configured') ||
    (connection.status === 'connected' && check_reason !== null) ||
    (connection.status === 'disconnected' &&
      check_reason !== key + '_check_failed') ||
    (connection.status === 'not_configured' &&
      (key !== 'redis' || check_reason !== 'redis_not_configured')) ||
    connection.status === 'unknown' ||
    !connection.checked_at
  ) {
    throw new Error('连接生命周期响应无效。');
  }
  return {
    saved_version,
    effective_version,
    effective_at,
    next_start_version,
    pending_restart,
    fallback_used,
    fallback_source,
    check_reason,
  };
}

function readSaveResult(
  value: unknown,
  before: string,
  after: string,
): RuntimeConnections['save_result'] {
  if (
    !isObject(value) ||
    value.before_revision !== before ||
    value.state !== (before === after ? 'unchanged' : 'saved') ||
    value.verified !== true
  ) {
    throw new Error('未能核对保存前后版本。');
  }
  return {
    state: before === after ? 'unchanged' : 'saved',
    verified: true,
    before_revision: before,
  };
}

async function connectionRequest(
  signal: AbortSignal,
  mutation?: {
    csrfToken: string;
    payload: ConnectionMutation;
    previous: RuntimeConnections;
  },
): Promise<RuntimeConnections> {
  const headers = new Headers({ Accept: 'application/json' });
  if (mutation) {
    headers.set('Content-Type', 'application/json');
    headers.set('X-CSRFToken', mutation.csrfToken);
  }
  const path = '/api/runtime-connections/';
  const response = await fetch(mutation ? path : path + '?include_managed=1', {
    body: mutation
      ? JSON.stringify({
          ...mutation.payload,
          expected_revision: mutation.previous.revision,
        })
      : undefined,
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
    const fields: RuntimeConnectionField[] = [
      'database',
      'redis',
      'database_url',
      'tron_redis_url',
    ];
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
  // 旧后端可以不提供版本。读到过版本后，禁止将缺少版本或保存回执的响应视作成功。
  const result: RuntimeConnections = {
    csrf_token: token,
    database: readConnection(value.database),
    managed: value.managed === true,
    redis: readConnection(value.redis, true),
    restart_required: value.restart_required,
  };
  if (
    value.revision === undefined &&
    value.lifecycle === undefined &&
    value.save_result === undefined &&
    !mutation?.previous.revision
  )
    return result;
  if (!isVersion(value.revision) || !isObject(value.lifecycle)) {
    throw new Error('连接版本响应无效。');
  }
  result.revision = value.revision;
  for (const key of ['database', 'redis'] as const) {
    result[key].lifecycle = readLifecycle(
      value.lifecycle[key],
      key,
      result[key],
    );
  }
  if (
    result.restart_required !==
    Boolean(
      result.database.lifecycle?.pending_restart ||
      result.redis.lifecycle?.pending_restart,
    )
  )
    throw new Error('连接重启状态不一致。');
  if (mutation) {
    const { payload, previous } = mutation;
    if (!previous.revision || result.managed)
      throw new Error('连接保存状态已变化。');
    result.save_result = readSaveResult(
      value.save_result,
      previous.revision,
      result.revision,
    );
    let savedChanged = false;
    for (const key of ['database', 'redis'] as const) {
      const legacy = key === 'database' ? 'database_url' : 'tron_redis_url';
      const requested =
        'restore_startup' in payload
          ? payload.restore_startup.includes(key)
          : key in payload || legacy in payload;
      const before = previous[key].lifecycle;
      const after = result[key].lifecycle;
      if (
        !before ||
        !after ||
        before.effective_version !== after.effective_version ||
        (requested && (!previous[key].editable || !result[key].editable)) ||
        (!requested &&
          (before.saved_version !== after.saved_version ||
            before.next_start_version !== after.next_start_version)) ||
        (requested &&
          'restore_startup' in payload &&
          (!before.pending_restart || after.pending_restart))
      ) {
        throw new Error('连接保存目标无法核对。');
      }
      savedChanged ||= before.saved_version !== after.saved_version;
    }
    if (savedChanged !== (result.save_result?.state === 'saved')) {
      throw new Error('连接保存版本无法核对。');
    }
  }
  return result;
}

export function getRuntimeConnections(signal: AbortSignal) {
  return connectionRequest(signal);
}

export function saveRuntimeConnections(
  payload: ConnectionMutation,
  previous: RuntimeConnections,
  signal: AbortSignal,
) {
  return connectionRequest(signal, {
    csrfToken: previous.csrf_token,
    payload,
    previous,
  });
}
