import type { DrfPaginatedResponse, PaginatedQuery } from './pagination';

import { requestBotApi } from './bot-api-error';

export const STAFF_ROLES = ['Bot 只读', 'Bot 运营', 'Bot 商城审核'] as const;
export type StaffRole = (typeof STAFF_ROLES)[number];

export interface StaffMember {
  date_joined: string;
  email: string;
  first_name?: string;
  id: number;
  is_active: boolean;
  is_superuser: boolean;
  last_login: null | string;
  name: string;
  roles: StaffRole[];
  username: string;
}

export interface StaffPayload {
  email?: string;
  is_active?: boolean;
  name?: string;
  password?: string;
  roles?: StaffRole[];
  username: string;
}

interface StaffListResponse extends DrfPaginatedResponse<StaffMember> {
  has_active_superuser?: boolean;
}

export function getStaffApi(params: PaginatedQuery) {
  return requestBotApi<StaffListResponse>('/staff/', {
    params,
  });
}

export function createStaffApi(data: StaffPayload) {
  return requestBotApi<StaffMember>('/staff/', { data, method: 'POST' });
}

export function updateStaffApi(id: number, data: Partial<StaffPayload>) {
  return requestBotApi<StaffMember>(`/staff/${id}/`, { data, method: 'PATCH' });
}

export function deactivateStaffApi(id: number) {
  return requestBotApi<void>(`/staff/${id}/`, { method: 'DELETE' });
}
