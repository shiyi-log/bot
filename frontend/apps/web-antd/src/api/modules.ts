import { requestBotApi } from './bot-api-error';

export interface ModuleState {
  description: string;
  effective: boolean;
  enabled: boolean;
  group: string;
  key: string;
  label: string;
  requires: string[];
  version: number;
}

interface ModuleList {
  modules: ModuleState[];
}

export function getModulesApi() {
  return requestBotApi<ModuleList>('/modules/');
}

export function setModuleApi({
  enabled,
  key,
  version,
}: Pick<ModuleState, 'enabled' | 'key' | 'version'>) {
  return requestBotApi<ModuleList>(`/modules/${encodeURIComponent(key)}/`, {
    data: { enabled: !enabled, version },
    method: 'PATCH',
  });
}
