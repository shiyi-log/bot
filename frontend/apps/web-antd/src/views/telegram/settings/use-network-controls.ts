import type {
  NetworkChange,
  NetworkControls,
  NetworkRow,
} from '#/api/network-control';

import {
  computed,
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  shallowRef,
  watch,
} from 'vue';
import { useRouter } from 'vue-router';

import { useDocumentVisibility, useIntervalFn } from '@vueuse/core';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import {
  getNetworkControlsApi,
  setNetworkControlApi,
} from '#/api/network-control';
import { recheckAccess } from '#/router/guard';
import { useAuthStore } from '#/store';
import { notifyModuleChange } from '#/store/module-change';

interface Confirmation {
  change: NetworkChange;
  key: string;
  label: string;
}

function affectedCountChanged(target: Confirmation, latest: NetworkControls) {
  const { confirm_pending, confirm_recharges } = target.change;
  return (
    (confirm_pending !== undefined &&
      confirm_pending !== latest.pending_messages) ||
    (confirm_recharges !== undefined &&
      confirm_recharges !== latest.active_recharges)
  );
}

export function useNetworkControls() {
  const auth = useAuthStore();
  const router = useRouter();
  const active = shallowRef(false);
  const visibility = useDocumentVisibility();
  const allowed = computed(() => auth.can('settings.manage'));
  const visible = computed(
    () => active.value && visibility.value === 'visible' && allowed.value,
  );
  const snapshot = shallowRef<NetworkControls>();
  const pending = shallowRef<Confirmation>();
  const saving = shallowRef(false);
  const loading = shallowRef(false);
  const loadError = shallowRef('');
  const warning = shallowRef('');
  const saved = shallowRef('');
  const refreshedAt = shallowRef('');
  const viewer = computed(() =>
    auth.session?.authenticated ? auth.session.user?.id : undefined,
  );
  const canManage = computed(
    () => !!snapshot.value?.can_manage && !!viewer.value && allowed.value,
  );
  let sessionVersion = 0;
  let reading: AbortController | undefined;
  let disposed = false;

  function stopReading() {
    reading?.abort();
    reading = undefined;
    loading.value = false;
  }

  function apply(data: NetworkControls) {
    snapshot.value = data;
    refreshedAt.value = new Date().toISOString();
    loadError.value = '';
    const target = pending.value;
    if (!target || saving.value) return;
    // 确认窗口中的数字和版本不能随自动刷新被悄悄替换。
    const row = data.networks.find((item) => item.key === target.key);
    if (
      !data.can_manage ||
      !row ||
      row.version !== target.change.version ||
      row.enabled === target.change.enabled ||
      affectedCountChanged(target, data)
    ) {
      pending.value = undefined;
      warning.value =
        '网络设置或受影响的任务已变化，请核对最新状态后重新确认。';
    }
  }

  async function refresh(background = false) {
    if (!visible.value || saving.value || (background && reading)) return;
    stopReading();
    const request = new AbortController();
    reading = request;
    loading.value = !background;
    try {
      const data = await getNetworkControlsApi(request.signal);
      if (!request.signal.aborted) apply(data);
    } catch (error) {
      if (request.signal.aborted) return;
      pending.value = undefined;
      loadError.value = botApiErrorMessage(
        error,
        '暂时无法读取运行状态，请刷新重试。',
      );
      if (
        error instanceof BotApiError &&
        [401, 403].includes(error.status ?? 0)
      ) {
        snapshot.value = undefined;
      }
    } finally {
      if (reading === request) {
        reading = undefined;
        loading.value = false;
      }
    }
  }

  function ask(row: NetworkRow) {
    const data = snapshot.value;
    if (
      !data ||
      loadError.value ||
      !canManage.value ||
      pending.value ||
      saving.value ||
      loading.value ||
      !visible.value ||
      !data.networks.includes(row)
    )
      return;
    saved.value = '';
    warning.value = '';
    const change: NetworkChange = {
      enabled: !row.enabled,
      version: row.version,
    };
    if (row.key === 'telegram' && change.enabled)
      change.confirm_pending = data.pending_messages;
    if (row.key === 'tron' && !change.enabled)
      change.confirm_recharges = data.active_recharges;
    pending.value = { change, key: row.key, label: row.label };
  }

  async function save() {
    const target = pending.value;
    if (
      !target ||
      saving.value ||
      loadError.value ||
      !canManage.value ||
      !visible.value
    )
      return;
    stopReading();
    const version = sessionVersion;
    saving.value = true;
    let reload = false;
    try {
      const data = await setNetworkControlApi(
        target.key,
        target.change,
      ).finally(() => {
        if (target.key === 'telegram_account_network') notifyModuleChange();
      });
      if (disposed || sessionVersion !== version) return;
      const updated = data.networks.find((row) => row.key === target.key);
      if (
        updated?.enabled !== target.change.enabled ||
        updated.version !== target.change.version + 1
      ) {
        throw new Error('未确认开关的新版本');
      }
      // 已核对本次写入的回执，后续状态同步无需再检查旧确认。
      pending.value = undefined;
      apply(data);
      saved.value = `已保存「${target.label}」的网络设置。`;
    } catch (error) {
      if (disposed || sessionVersion !== version) return;
      reload = true;
      warning.value =
        error instanceof BotApiError && error.status === 409
          ? '设置或任务数量已变化，请核对最新状态后重新确认。'
          : '无法确认本次修改结果。请核对最新状态，系统不会自动重新提交。';
    } finally {
      if (!disposed && sessionVersion === version) {
        pending.value = undefined;
        saving.value = false;
        if (reload) await refresh();
        if (
          !disposed &&
          sessionVersion === version &&
          target.key === 'telegram_account_network' &&
          auth.session?.authenticated
        ) {
          await recheckAccess(router).catch(() => {
            warning.value = '页面权限未能更新，请重新加载后核对状态。';
          });
        }
      }
    }
  }

  const timer = useIntervalFn(() => refresh(true), 5000, { immediate: false });
  watch(
    () => auth.resumeRevision,
    () => void refresh(),
  );
  watch(
    [viewer, allowed],
    ([, canRead], [, wasAllowed]) => {
      // 身份或权限改变时，旧请求的结果和确认内容不能带入下一次操作。
      sessionVersion++;
      stopReading();
      pending.value = undefined;
      snapshot.value = undefined;
      saving.value = false;
      refreshedAt.value = '';
      saved.value = '';
      warning.value = '';
      loadError.value = '';
      // 权限恢复会由 visible 统一重读，切换操作员但仍有权限时需要主动重读。
      if (canRead && wasAllowed) void refresh();
    },
    { flush: 'sync' },
  );
  watch(
    visible,
    (show) => {
      if (show) {
        timer.resume();
        void refresh();
      } else {
        timer.pause();
        stopReading();
        // 回到标签页后先读取新心跳，不能沿用休眠前的“运行中”。
        refreshedAt.value = '';
        if (!saving.value) pending.value = undefined;
      }
    },
    { flush: 'sync' },
  );
  onMounted(() => {
    active.value = true;
  });
  onActivated(() => {
    active.value = true;
  });
  onDeactivated(() => {
    active.value = false;
  });
  onBeforeUnmount(() => {
    disposed = true;
    active.value = false;
    stopReading();
  });

  return {
    allowed,
    ask,
    canManage,
    loading,
    loadError,
    pending,
    refresh,
    refreshedAt,
    save,
    saved,
    saving,
    snapshot,
    warning,
  };
}
