import type { AxiosRequestConfig } from '@vben/request';

import { isAxiosError } from '@vben/request';

import { baseRequestClient } from './request';

const JOB_STATUSES = [
  'queued',
  'preparing',
  'switching',
  'succeeded',
  'failed',
] as const;

export type DeploymentAction = 'rollback' | 'upgrade';

export type DeploymentOperation = {
  action: DeploymentAction;
  source_version: string;
  target_version: string;
};

export type DeploymentJob = DeploymentOperation & {
  id: string;
  message: string;
  status: (typeof JOB_STATUSES)[number];
};

export type DeploymentStatus = {
  current_version: null | string;
  job: DeploymentJob | null;
};

export type DeploymentOverview = DeploymentStatus & {
  authenticated: boolean;
  csrf_token: string;
  rollback_error: null | string;
  rollback_versions: string[];
  upgrade_error: null | string;
  upgrade_version: null | string;
};

export class DeploymentApiError extends Error {
  constructor(
    public readonly status: number | undefined,
    public readonly detail: string,
  ) {
    super(detail);
    this.name = 'DeploymentApiError';
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isVersion(value: unknown): value is string {
  return typeof value === 'string' && /^\d+\.\d+\.\d+$/.test(value);
}

function isNullableText(value: unknown): value is null | string {
  return value === null || typeof value === 'string';
}

function isJobStatus(value: unknown): value is DeploymentJob['status'] {
  return JOB_STATUSES.some((status) => status === value);
}

function isJob(value: unknown): value is DeploymentJob {
  return (
    isRecord(value) &&
    (value.action === 'rollback' || value.action === 'upgrade') &&
    typeof value.id === 'string' &&
    value.id.length > 0 &&
    typeof value.message === 'string' &&
    isJobStatus(value.status) &&
    isVersion(value.source_version) &&
    isVersion(value.target_version)
  );
}

function isStatus(value: unknown): value is DeploymentStatus {
  return (
    isRecord(value) &&
    (value.current_version === null || isVersion(value.current_version)) &&
    (value.job === null || isJob(value.job))
  );
}

function hasCsrfToken(value: unknown): value is { csrf_token: string } {
  return (
    isRecord(value) &&
    typeof value.csrf_token === 'string' &&
    value.csrf_token.length > 0
  );
}

function isOverview(value: unknown): value is DeploymentOverview {
  return (
    isRecord(value) &&
    typeof value.authenticated === 'boolean' &&
    (value.upgrade_version === null || isVersion(value.upgrade_version)) &&
    Array.isArray(value.rollback_versions) &&
    value.rollback_versions.every(isVersion) &&
    isNullableText(value.upgrade_error) &&
    isNullableText(value.rollback_error) &&
    isStatus(value) &&
    hasCsrfToken(value)
  );
}

function readResponse<T>(
  data: unknown,
  validate: (value: unknown) => value is T,
): T {
  if (!validate(data)) {
    throw new DeploymentApiError(undefined, '版本管理服务返回的数据格式无效。');
  }
  return data;
}

async function deploymentRequest(
  url: string,
  config: AxiosRequestConfig<unknown>,
): Promise<unknown> {
  try {
    // Operator sessions and their CSRF tokens stay on this origin.
    const response = await baseRequestClient.instance.request<unknown>({
      timeout: 10_000,
      ...config,
      baseURL: '/api',
      url,
    });
    return response.data;
  } catch (cause) {
    const response = isAxiosError<unknown>(cause) ? cause.response : undefined;
    const detail = isRecord(response?.data) ? response.data.detail : undefined;
    throw new DeploymentApiError(
      response?.status,
      typeof detail === 'string' ? detail.trim() : '',
    );
  }
}

export async function fetchDeploymentOverview(
  signal?: AbortSignal,
): Promise<DeploymentOverview> {
  return readResponse(
    await deploymentRequest('/deployment/', { signal, timeout: 40_000 }),
    isOverview,
  );
}

export async function loginDeployment(
  credentials: { password: string; username: string },
  csrfToken: string,
  signal?: AbortSignal,
): Promise<string> {
  const session = readResponse(
    await deploymentRequest('/deployment/session/', {
      data: credentials,
      headers: { 'X-CSRFToken': csrfToken },
      method: 'POST',
      signal,
    }),
    hasCsrfToken,
  );
  return session.csrf_token;
}

export async function logoutDeployment(
  csrfToken: string,
  signal?: AbortSignal,
): Promise<void> {
  await deploymentRequest('/deployment/session/', {
    headers: { 'X-CSRFToken': csrfToken },
    method: 'DELETE',
    signal,
  });
}

export async function fetchDeploymentStatus(
  signal?: AbortSignal,
): Promise<DeploymentStatus> {
  return readResponse(
    await deploymentRequest('/deployment/jobs/', { signal, timeout: 5_000 }),
    isStatus,
  );
}

export async function startDeploymentJob(
  operation: DeploymentOperation,
  csrfToken: string,
  signal?: AbortSignal,
): Promise<DeploymentJob> {
  const response = await deploymentRequest('/deployment/jobs/', {
    data: { ...operation, confirm: true },
    headers: { 'X-CSRFToken': csrfToken },
    method: 'POST',
    signal,
  });
  return readResponse(isRecord(response) ? response.job : undefined, isJob);
}
