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
  required?: boolean;
  state: 'error' | 'running' | 'stale' | 'stopped' | 'unknown' | 'waiting';
}

export interface NetworkControls {
  active_recharges: number;
  // 接口返回布尔值。当就绪结果与同一次读取的许可或心跳矛盾时，客户端标为未知。
  broadcast_ready: boolean | null;
  can_manage: boolean;
  networks: NetworkRow[];
  pending_messages: number;
  recharge_ready: boolean | null;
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

export function observedWorker(data: NetworkControls, key: string) {
  const matches = data.workers.filter((worker) => worker.key === key);
  const worker = matches[0];
  if (
    !worker ||
    matches.length !== 1 ||
    (worker.required !== undefined && typeof worker.required !== 'boolean') ||
    (worker.required === false &&
      (worker.state !== 'stopped' || worker.heartbeat_at !== null)) ||
    !['error', 'running', 'stale', 'stopped', 'unknown', 'waiting'].includes(
      worker.state,
    ) ||
    (worker.state === 'running' &&
      (typeof worker.heartbeat_at !== 'string' ||
        !Number.isFinite(Date.parse(worker.heartbeat_at))))
  )
    return undefined;
  return worker;
}

// 轮询可独立运行。旧服务端未标明停用时，缺少投递心跳仍需复核。
export function telegramStatusConflict(data: NetworkControls, row: NetworkRow) {
  if (row.key !== 'telegram' || row.state !== 'running') return false;
  const delivery = observedWorker(data, 'process_private_messages');
  return (
    !row.enabled ||
    data.broadcast_ready === null ||
    observedWorker(data, 'run_bot')?.state !== 'running' ||
    (delivery?.state !== 'running' && delivery?.required !== false)
  );
}

function verifyReadiness(
  data: NetworkControls,
  ready: boolean,
  network: string,
  tasks: string[],
) {
  if (!ready) return false;
  const row = data.networks.find((item) => item.key === network);
  if (
    !row?.enabled ||
    !['error', 'partial', 'running', 'waiting'].includes(row.state)
  )
    return null;
  return tasks.every((key) => observedWorker(data, key)?.state === 'running')
    ? true
    : null;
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
    !data.workers.every((worker) => hasIdentity(worker)) ||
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
  return {
    ...data,
    broadcast_ready: verifyReadiness(data, data.broadcast_ready, 'telegram', [
      'process_private_messages',
    ]),
    recharge_ready: verifyReadiness(data, data.recharge_ready, 'tron', [
      'scan_tron_blocks',
      'recharge',
    ]),
  };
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
