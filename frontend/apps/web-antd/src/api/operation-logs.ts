import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';

export type OperationLog = {
  action: string;
  created_at: string;
  duration_ms: number;
  id: number;
  resource: string;
  status_code: number;
};

export type OperationLogSettings = {
  operation_log_enabled: boolean;
  tron_scan_log_enabled: boolean;
};

export function getOperationLogsApi(
  params: Pick<PaginatedQuery, 'page' | 'page_size'>,
) {
  return requestBotApi<DrfPaginatedResponse<OperationLog>>('/logs/', {
    params,
  });
}

export function getOperationLogSettingsApi() {
  return requestBotApi<OperationLogSettings>('/logs/settings/');
}

export function updateOperationLogSettingsApi(
  data: Partial<OperationLogSettings>,
) {
  return requestBotApi<OperationLogSettings>('/logs/settings/', {
    data,
    method: 'PATCH',
  });
}
