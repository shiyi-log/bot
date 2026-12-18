import { requestBotApi } from './bot-api-error';

interface FreezeGroup {
  bot_name: string;
  chat_id: string;
  id: number;
  title: string;
}

export interface FreezeBroadcast extends FreezeGroup {
  address: string;
  address_id: number;
  group_id: number;
}

export type CreateFreezeBroadcast = Pick<
  FreezeBroadcast,
  'address' | 'address_id' | 'chat_id' | 'group_id'
> & { version: string };

export interface FreezeSources {
  pending_enabled: boolean;
  sentinel_account: null | number;
  version: string;
}

export interface FreezeSettings extends FreezeSources {
  accounts: { id: number; name: string }[];
  broadcast_available: boolean;
  broadcasts: FreezeBroadcast[];
  groups: FreezeGroup[];
  pending_available: boolean;
  sentinel_available: boolean;
}

const path = '/tron/freeze-settings/';
const broadcastPath = `${path}broadcasts/`;

export function getFreezeSettingsApi(signal: AbortSignal) {
  return requestBotApi<FreezeSettings>(path, { signal });
}

export function saveFreezeSourcesApi(data: FreezeSources) {
  return requestBotApi<FreezeSettings>(path, { data, method: 'PATCH' }, [
    'pending_enabled',
    'sentinel_account',
    'version',
  ]);
}

export function createFreezeBroadcastApi(data: CreateFreezeBroadcast) {
  return requestBotApi<FreezeSettings>(
    broadcastPath,
    { data, method: 'POST' },
    ['address_id', 'address', 'group_id', 'chat_id', 'version'],
  );
}

export function deleteFreezeBroadcastApi(id: number) {
  return requestBotApi<FreezeSettings>(`${broadcastPath}${id}/`, {
    method: 'DELETE',
  });
}
