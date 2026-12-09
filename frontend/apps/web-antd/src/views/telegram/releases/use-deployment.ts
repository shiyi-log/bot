import type {
  DeploymentJob,
  DeploymentOperation,
  DeploymentOverview,
} from '#/api/deployment';

import { computed, onScopeDispose, shallowRef } from 'vue';

import {
  DeploymentApiError,
  fetchDeploymentOverview,
  fetchDeploymentStatus,
  loginDeployment,
  logoutDeployment,
  startDeploymentJob,
} from '#/api/deployment';

const POLL_INTERVAL_MS = 1500;
const RECONNECT_ATTEMPTS_MAX = 60;
const SUBMISSION_WAIT_MS = 10_000;

type Mutation = '' | 'login' | 'logout' | 'operation';

type PendingSubmission = {
  deadline?: number;
  operation: DeploymentOperation;
  previousJobId: string;
};

function isActiveJob(job: DeploymentJob | null | undefined): boolean {
  return (
    job?.status === 'queued' ||
    job?.status === 'preparing' ||
    job?.status === 'switching'
  );
}

function errorMessage(error: unknown, fallback: string): string {
  return error instanceof DeploymentApiError && error.detail
    ? error.detail
    : fallback;
}

function isTemporary(error: unknown): boolean {
  return (
    error instanceof DeploymentApiError &&
    (error.status === undefined || error.status >= 500)
  );
}

export function useDeployment() {
  const overview = shallowRef<DeploymentOverview>();
  const loading = shallowRef(false);
  const reconnecting = shallowRef(false);
  const pendingSubmission = shallowRef<PendingSubmission>();
  const mutation = shallowRef<Mutation>('');
  const pageError = shallowRef('');
  const actionError = shallowRef('');
  const activeJob = computed(() => isActiveJob(overview.value?.job));
  const verifyingSubmission = computed(
    () => pendingSubmission.value?.deadline !== undefined,
  );
  const isBusy = computed(
    () =>
      loading.value ||
      reconnecting.value ||
      Boolean(pendingSubmission.value) ||
      Boolean(mutation.value) ||
      activeJob.value,
  );

  let controller: AbortController | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let reconnectAttempts = 0;

  function schedule(action: () => Promise<void>): void {
    clearTimeout(timer);
    timer = setTimeout(() => void action(), POLL_INTERVAL_MS);
  }

  function retryConnection(action: () => Promise<void>): void {
    reconnectAttempts += 1;
    reconnecting.value = reconnectAttempts <= RECONNECT_ATTEMPTS_MAX;
    if (reconnecting.value) {
      schedule(action);
    } else {
      pageError.value = '连接仍未恢复，请重新加载版本信息。';
    }
  }

  function resetConnection(): void {
    reconnecting.value = false;
    reconnectAttempts = 0;
  }

  function clearSubmission(): void {
    pendingSubmission.value = undefined;
  }

  function reconcileSubmission(): void {
    if (pendingSubmission.value && !pendingSubmission.value.deadline) {
      pendingSubmission.value = {
        ...pendingSubmission.value,
        deadline: Date.now() + SUBMISSION_WAIT_MS,
      };
    }
  }

  function checkSubmission(job: DeploymentJob | null): void {
    if (!pendingSubmission.value) {
      return;
    }
    const { deadline, operation, previousJobId } = pendingSubmission.value;
    if (
      job &&
      job.id !== previousJobId &&
      job.action === operation.action &&
      job.source_version === operation.source_version &&
      job.target_version === operation.target_version
    ) {
      clearSubmission();
    } else if (deadline !== undefined && Date.now() >= deadline) {
      clearSubmission();
      actionError.value = '未能确认提交结果，请核对当前版本和最近任务后重试。';
    }
  }

  async function pollJob(signal: AbortSignal): Promise<void> {
    try {
      const result = await fetchDeploymentStatus(signal);
      if (signal.aborted || !overview.value) {
        return;
      }
      resetConnection();
      overview.value = { ...overview.value, ...result };
      checkSubmission(result.job);
      if (activeJob.value || pendingSubmission.value) {
        schedule(() => pollJob(signal));
      } else {
        await loadOverview(signal);
      }
    } catch (error) {
      if (signal.aborted) {
        return;
      }
      if (isTemporary(error)) {
        retryConnection(() => pollJob(signal));
      } else {
        clearSubmission();
        pageError.value = '无法查询切换进度，请重新加载版本信息。';
        await loadOverview(signal);
      }
    }
  }

  async function loadOverview(signal: AbortSignal): Promise<void> {
    loading.value = true;
    pageError.value = '';
    try {
      const next = await fetchDeploymentOverview(signal);
      if (signal.aborted) {
        return;
      }
      resetConnection();
      overview.value = next;
      if (!next.authenticated) {
        clearSubmission();
        return;
      }
      checkSubmission(next.job);
      if (activeJob.value || pendingSubmission.value) {
        schedule(() => pollJob(signal));
      }
    } catch (error) {
      if (signal.aborted) {
        return;
      }
      if (isTemporary(error)) {
        retryConnection(() => loadOverview(signal));
      } else {
        pageError.value =
          error instanceof DeploymentApiError && error.status === 404
            ? '版本管理需要 Docker 托管部署。'
            : errorMessage(error, '无法加载版本信息，请重新加载。');
      }
    } finally {
      if (!signal.aborted) {
        loading.value = false;
      }
    }
  }

  function reload(): void {
    if (!controller || loading.value || mutation.value) {
      return;
    }
    clearTimeout(timer);
    resetConnection();
    void loadOverview(controller.signal);
  }

  function activate(): void {
    if (!controller) {
      controller = new AbortController();
      reload();
    }
  }

  function deactivate(): void {
    clearTimeout(timer);
    reconcileSubmission();
    controller?.abort();
    controller = undefined;
    mutation.value = '';
    loading.value = false;
    resetConnection();
  }

  onScopeDispose(deactivate);

  async function changeSession(
    action: 'login' | 'logout',
    credentials?: { password: string; username: string },
  ): Promise<void> {
    const signal = controller?.signal;
    const csrfToken = overview.value?.csrf_token;
    if (!signal || !csrfToken || isBusy.value) {
      return;
    }

    mutation.value = action;
    actionError.value = '';
    try {
      if (action === 'login' && credentials) {
        await loginDeployment(credentials, csrfToken, signal);
      } else if (action === 'logout') {
        await logoutDeployment(csrfToken, signal);
        if (!signal.aborted) {
          overview.value = undefined;
          clearSubmission();
        }
      }
    } catch (error) {
      if (signal.aborted) {
        return;
      }
      actionError.value = errorMessage(
        error,
        action === 'login' ? '登录失败，请重试。' : '退出失败，请重试。',
      );
    } finally {
      if (!signal.aborted) {
        await loadOverview(signal);
        if (!signal.aborted) {
          mutation.value = '';
        }
      }
    }
  }

  async function submit(operation: DeploymentOperation): Promise<void> {
    const signal = controller?.signal;
    const current = overview.value;
    if (!signal || !current?.authenticated || isBusy.value) {
      return;
    }
    mutation.value = 'operation';
    actionError.value = '';
    pendingSubmission.value = {
      operation,
      previousJobId: current.job?.id ?? '',
    };
    try {
      const job = await startDeploymentJob(
        operation,
        current.csrf_token,
        signal,
      );
      if (!signal.aborted) {
        clearSubmission();
        overview.value = { ...current, job };
        schedule(() => pollJob(signal));
      }
    } catch (error) {
      if (signal.aborted) {
        return;
      }
      if (isTemporary(error)) {
        reconcileSubmission();
        schedule(() => pollJob(signal));
      } else {
        clearSubmission();
        actionError.value = errorMessage(
          error,
          '提交失败，请核对版本和登录状态。',
        );
        await loadOverview(signal);
      }
    } finally {
      if (!signal.aborted) {
        mutation.value = '';
      }
    }
  }

  return {
    actionError,
    activate,
    deactivate,
    isBusy,
    loading,
    mutation,
    overview,
    pageError,
    reconnecting,
    reload,
    submit,
    verifyingSubmission,
    login: (credentials: { password: string; username: string }) =>
      changeSession('login', credentials),
    logout: () => changeSession('logout'),
  };
}
