import type {
  DeploymentJob,
  DeploymentOverview,
} from '../../../api/deployment';

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { effectScope } from 'vue';

import { DeploymentApiError } from '../../../api/deployment';
import { useDeployment } from './use-deployment';

const api = vi.hoisted(() => ({
  overview: vi.fn(),
  status: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
  start: vi.fn(),
}));

vi.mock('../../../api/deployment', () => ({
  DeploymentApiError: class DeploymentApiError extends Error {
    constructor(
      public status: number | undefined,
      public detail: string,
    ) {
      super(detail);
    }
  },
  fetchDeploymentOverview: api.overview,
  fetchDeploymentStatus: api.status,
  loginDeployment: api.login,
  logoutDeployment: api.logout,
  startDeploymentJob: api.start,
}));

const operation = {
  action: 'upgrade',
  source_version: '0.8.1',
  target_version: '0.8.2',
} as const;
const queuedJob: DeploymentJob = {
  ...operation,
  id: 'queued-job',
  message: '',
  status: 'queued',
};
const installed: DeploymentOverview = {
  authenticated: true,
  csrf_token: 'session-csrf',
  current_version: '0.8.1',
  job: null,
  rollback_error: null,
  rollback_versions: [],
  upgrade_error: null,
  upgrade_version: '0.8.2',
};

let scope = effectScope();

async function openReleasePage() {
  const deployment = scope.run(useDeployment);
  if (!deployment) {
    throw new Error('Deployment test must have an active Vue effect scope');
  }
  deployment.activate();
  await vi.advanceTimersByTimeAsync(0);
  return deployment;
}

beforeEach(() => {
  scope = effectScope();
  vi.resetAllMocks();
  vi.useFakeTimers();
});

afterEach(() => {
  scope.stop();
  vi.useRealTimers();
});

describe('deployment version workflow', () => {
  it('opens the version controls after in-page login and uses the new CSRF token to exit', async () => {
    const anonymous = {
      ...installed,
      authenticated: false,
      csrf_token: 'anonymous-csrf',
      current_version: null,
      upgrade_version: null,
    };
    api.overview
      .mockResolvedValueOnce(anonymous)
      .mockResolvedValueOnce(installed)
      .mockResolvedValueOnce(anonymous);
    api.login.mockResolvedValue('session-csrf');
    const deployment = await openReleasePage();
    expect(deployment.overview.value?.authenticated).toBe(false);
    const credentials = {
      password: 'fake-operator-password',
      username: 'operator',
    };
    await deployment.login(credentials);
    expect(api.login).toHaveBeenCalledExactlyOnceWith(
      credentials,
      'anonymous-csrf',
      expect.any(AbortSignal),
    );
    expect(deployment.overview.value?.current_version).toBe('0.8.1');
    await deployment.logout();
    expect(api.logout).toHaveBeenCalledExactlyOnceWith(
      'session-csrf',
      expect.any(AbortSignal),
    );
    expect(deployment.overview.value?.authenticated).toBe(false);
  });

  it('reconnects across a transient restart and refreshes version options after success', async () => {
    const finished: DeploymentJob = { ...queuedJob, status: 'succeeded' };
    const upgraded: DeploymentOverview = {
      ...installed,
      current_version: '0.8.2',
      job: finished,
      rollback_versions: ['0.8.1'],
      upgrade_version: null,
    };
    api.overview
      .mockResolvedValueOnce(installed)
      .mockResolvedValueOnce(upgraded);
    api.start.mockResolvedValue(queuedJob);
    api.status
      .mockRejectedValueOnce(new DeploymentApiError(503, ''))
      .mockResolvedValueOnce({ current_version: '0.8.2', job: finished });
    const deployment = await openReleasePage();

    await deployment.submit(operation);
    expect(deployment.isBusy.value).toBe(true);
    await deployment.submit(operation);
    expect(api.start).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(1500);
    expect(deployment.reconnecting.value).toBe(true);
    await vi.advanceTimersByTimeAsync(1500);
    expect(deployment.reconnecting.value).toBe(false);
    expect(deployment.isBusy.value).toBe(false);
    expect(deployment.overview.value?.rollback_versions).toEqual(['0.8.1']);
    expect(deployment.overview.value?.job?.status).toBe('succeeded');
  });

  it('checks a late accepted job after the POST timeout without sending again', async () => {
    api.overview.mockResolvedValue(installed);
    api.start.mockImplementation(
      () =>
        new Promise((_, reject) => {
          setTimeout(
            () => reject(new DeploymentApiError(undefined, '')),
            10_000,
          );
        }),
    );
    api.status
      .mockResolvedValueOnce({ current_version: '0.8.1', job: null })
      .mockResolvedValueOnce({ current_version: '0.8.1', job: queuedJob });
    const deployment = await openReleasePage();
    const submitting = deployment.submit(operation);
    await vi.advanceTimersByTimeAsync(10_000);
    await submitting;
    expect(deployment.verifyingSubmission.value).toBe(true);
    await vi.advanceTimersByTimeAsync(1500);
    expect(deployment.verifyingSubmission.value).toBe(true);
    expect(deployment.actionError.value).toBe('');
    await vi.advanceTimersByTimeAsync(1500);
    expect(api.start).toHaveBeenCalledOnce();
    expect(deployment.verifyingSubmission.value).toBe(false);
    expect(deployment.overview.value?.job?.id).toBe(queuedJob.id);

    scope.stop();
    expect(api.status.mock.lastCall?.[0]?.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(api.status).toHaveBeenCalledTimes(2);
  });

  it('reconciles an in-flight operation when the Vben tab is reactivated', async () => {
    api.overview.mockResolvedValue(installed);
    api.start.mockImplementation(
      (_operation, _csrf, signal: AbortSignal) =>
        new Promise((_, reject) => {
          signal.addEventListener('abort', () => reject(new Error('aborted')));
        }),
    );
    api.status.mockResolvedValue({ current_version: '0.8.1', job: queuedJob });
    const deployment = await openReleasePage();
    const submitting = deployment.submit(operation);
    deployment.deactivate();
    deployment.activate();
    await submitting;
    await vi.advanceTimersByTimeAsync(0);
    expect(deployment.isBusy.value).toBe(true);
    await deployment.submit(operation);
    expect(api.start).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(1500);
    expect(deployment.overview.value?.job?.id).toBe(queuedJob.id);
  });
});
