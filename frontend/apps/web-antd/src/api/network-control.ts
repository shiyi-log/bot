import { requestBotApi } from './bot-api-error';

export interface NetworkRow {
  detail: string;
  enabled: boolean;
  key: string;
  label: string;
  last_error_at: null | string;
  last_success_at: null | string;
  source: 'database' | 'environment';
  state: 'error' | 'off' | 'partial' | 'ready' | 'running' | 'waiting';
  version: number;
  workers: string[];
}

export interface WorkerRow {
  detail: string;
  heartbeat_at: null | string;
  key: string;
  label: string;
  state: 'error' | 'running' | 'stale' | 'stopped' | 'unknown' | 'waiting';
}

export interface NetworkControls {
  active_recharges: number;
  broadcast_ready: boolean;
  can_manage: boolean;
  networks: NetworkRow[];
  pending_messages: number;
  recharge_ready: boolean;
  workers: WorkerRow[];
}

export interface NetworkChange {
  confirm_pending?: number;
  confirm_recharges?: number;
  enabled: boolean;
  version: number;
}

function isCount(value: number) {
  return Number.isSafeInteger(value) && value >= 0;
}

function hasIdentity(row: NetworkRow | WorkerRow) {
  return (
    typeof row.key === 'string' &&
    /^[a-z][a-z0-9_]*$/u.test(row.key) &&
    typeof row.label === 'string' &&
    typeof row.detail === 'string' &&
    typeof row.state === 'string'
  );
}

function checked(data: NetworkControls) {
  // 缺少影响范围或版本时不可把它当作 0 提交。
  if (
    typeof data?.can_manage !== 'boolean' ||
    typeof data.broadcast_ready !== 'boolean' ||
    typeof data.recharge_ready !== 'boolean' ||
    !isCount(data.pending_messages) ||
    !isCount(data.active_recharges) ||
    !Array.isArray(data.workers) ||
    !data.workers.every(hasIdentity) ||
    !Array.isArray(data.networks) ||
    !data.networks.every(
      (row: NetworkRow) =>
        hasIdentity(row) &&
        ['database', 'environment'].includes(row.source) &&
        typeof row.enabled === 'boolean' &&
        Array.isArray(row.workers) &&
        row.workers.every((key) => typeof key === 'string') &&
        isCount(row.version),
    ) ||
    new Set(data.networks.map((row: NetworkRow) => row.key)).size !==
      data.networks.length
  ) {
    throw new Error('网络状态响应不完整');
  }
  return data;
}

export function getNetworkControlsApi(signal?: AbortSignal) {
  return requestBotApi<NetworkControls>('/network-controls/', {
    signal,
    timeout: 10_000,
  }).then(checked);
}

export function setNetworkControlApi(key: string, data: NetworkChange) {
  return requestBotApi<NetworkControls>(
    `/network-controls/${encodeURIComponent(key)}/`,
    { data, method: 'PATCH', timeout: 15_000 },
    ['enabled', 'version', 'confirm_pending', 'confirm_recharges'],
  ).then(checked);
}
