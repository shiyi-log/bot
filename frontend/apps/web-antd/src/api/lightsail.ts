import { BotApiError, requestBotApi } from './bot-api-error';

export interface LightsailAccount {
  access_key_hint: string;
  enabled: boolean;
  id: number;
  name: string;
  region: string;
  updated_at: string;
  version: number;
}

export interface LightsailDirectory {
  accounts: LightsailAccount[];
  network_enabled: boolean;
  regions: string[];
}

export interface LightsailScope {
  account: LightsailAccount;
  region: string;
}

export interface LightsailInstance {
  blueprint_id: string;
  bundle_id: string;
  created_at: string;
  identity: string;
  name: string;
  private_ip: string;
  public_ip: string;
  state: string;
  zone: string;
}

export interface LightsailCatalog {
  blueprints: {
    id: string;
    min_power: number;
    name: string;
    platform: string;
    version: string;
  }[];
  bundles: {
    cpu: number;
    disk_gb: number;
    id: string;
    platforms: string[];
    power: number;
    price: number;
    ram_gb: number;
    transfer_gb: number;
  }[];
  zones: string[];
}

export interface LightsailCreate {
  blueprint_id: string;
  bundle_id: string;
  confirm: true;
  name: string;
  price: number;
  request_id: string;
  zone: string;
}

export interface LightsailOperation {
  operation_id: string;
  status: string;
}

export type LightsailAction = 'delete' | 'reboot' | 'start' | 'stop';

type AccountFields = Pick<LightsailAccount, 'enabled' | 'name' | 'region'>;
type Credentials = { access_key_id: string; secret_access_key: string };

const path = '/lightsail/accounts/';
const accountFields = [
  'name',
  'region',
  'enabled',
  'access_key_id',
  'secret_access_key',
  'version',
  'non_field_errors',
];
const operationFields = [
  'name',
  'zone',
  'blueprint_id',
  'bundle_id',
  'price',
  'confirm_name',
  'region',
  'version',
  'request_id',
  'non_field_errors',
];

export function getLightsailDirectory(signal?: AbortSignal) {
  return requestBotApi<LightsailDirectory>(path, { signal });
}

export function addLightsailAccount(data: AccountFields & Credentials) {
  return requestBotApi<LightsailAccount>(
    path,
    { data, method: 'POST' },
    accountFields,
  );
}

export function editLightsailAccount(
  { id, version }: LightsailAccount,
  changes: (Credentials | { access_key_id?: never; secret_access_key?: never }) &
    Partial<AccountFields>,
) {
  return requestBotApi<LightsailAccount>(
    `${path}${id}/`,
    {
      data: { ...changes, version },
      method: 'PATCH',
    },
    accountFields,
  );
}

export function removeLightsailAccount({ id, version }: LightsailAccount) {
  return requestBotApi<undefined>(`${path}${id}/`, {
    method: 'DELETE',
    params: { version },
  });
}

function target({ account, region }: LightsailScope) {
  return { region, version: account.version };
}

export function getLightsailInstances(
  scope: LightsailScope,
  signal?: AbortSignal,
) {
  return requestBotApi<{ instances: LightsailInstance[] }>(
    `${path}${scope.account.id}/instances/`,
    { params: target(scope), signal, timeout: 45_000 },
  );
}

export function getLightsailCatalog(
  scope: LightsailScope,
  signal?: AbortSignal,
) {
  return requestBotApi<LightsailCatalog>(
    `${path}${scope.account.id}/catalog/`,
    { params: target(scope), signal, timeout: 45_000 },
  );
}

export function createLightsailInstance(
  scope: LightsailScope,
  payload: LightsailCreate,
) {
  return requestBotApi<LightsailOperation>(
    `${path}${scope.account.id}/instances/`,
    { data: { ...target(scope), ...payload }, method: 'POST', timeout: 60_000 },
    operationFields,
  );
}

export function actOnLightsailInstance(
  scope: LightsailScope,
  { identity, name }: LightsailInstance,
  action: LightsailAction,
  confirmName: string,
) {
  return requestBotApi<LightsailOperation>(
    `${path}${scope.account.id}/actions/`,
    {
      data: {
        ...target(scope),
        action,
        confirm: true,
        ...(action === 'delete' ? { confirm_name: confirmName } : {}),
        identity,
        name,
        request_id: lightsailRequestId(),
      },
      method: 'POST',
      timeout: 45_000,
    },
    operationFields,
  );
}

export function isUncertainWrite(error: unknown) {
  return (
    !(error instanceof BotApiError) || !error.status || error.status >= 500
  );
}

export function lightsailRequestId() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  // 非安全上下文仍可获得加密随机数，按 UUID v4 固定版本位和变体位。
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = ((bytes[6] ?? 0) & 0x0F) | 0x40;
  bytes[8] = ((bytes[8] ?? 0) & 0x3F) | 0x80;
  return Array.from(
    bytes,
    (byte, index) =>
      ([4, 6, 8, 10].includes(index) ? '-' : '') +
      byte.toString(16).padStart(2, '0'),
  ).join('');
}
