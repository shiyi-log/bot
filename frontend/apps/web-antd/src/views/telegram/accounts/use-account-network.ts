import type { TelegramAccountLoginRuntimeStatus } from '#/api/telegram-accounts';

import {
  computed,
  onActivated,
  onBeforeUnmount,
  onMounted,
  shallowRef,
  watch,
} from 'vue';

import { message } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { disabledAfterUpdate, setModuleApi } from '#/api/modules';
import { getNetworkControlsApi } from '#/api/network-control';
import { getTelegramAccountLoginRuntimeStatusApi } from '#/api/telegram-accounts';
import { useAuthStore } from '#/store';

const moduleKey = 'telegram_account_network';

export function useAccountNetwork() {
  const auth = useAuthStore();
  const status = shallowRef<TelegramAccountLoginRuntimeStatus>();
  const loading = shallowRef(false);
  const saving = shallowRef(false);
  const busy = computed(() => loading.value || saving.value);
  const allowed = computed(
    () => auth.can('accounts.manage') && auth.moduleEnabled('accounts'),
  );
  const ready = computed(
    () => allowed.value && !busy.value && status.value?.ready === true,
  );
  const eligible = computed(
    () =>
      allowed.value &&
      auth.can('modules.manage') &&
      auth.can('settings.manage') &&
      auth.session?.authenticated &&
      !!auth.session.user?.id,
  );
  const permission = shallowRef<boolean | null>();
  const restriction = computed(() => {
    if (!eligible.value || permission.value === false)
      return '此开关只读，修改网络许可需要具名员工超级管理员。';
    if (permission.value === undefined) return '正在核对网络许可修改权限…';
    if (permission.value !== true)
      return '无法确认网络许可修改权限，此开关只读，请刷新状态。';
    return '';
  });
  const canManage = computed(() => !restriction.value);
  let identity = 0;
  let permissionRead: AbortController | undefined;
  let refreshAfterSave = false;

  // 修改许可与使用已放行的账号功能相互独立，权限查询慢或失败时只锁定开关。
  async function readPermission() {
    permissionRead?.abort();
    permission.value = undefined;
    if (!eligible.value) return;
    const controller = new AbortController();
    permissionRead = controller;
    try {
      const report = await getNetworkControlsApi(controller.signal);
      if (!controller.signal.aborted) permission.value = report.can_manage;
    } catch {
      if (!controller.signal.aborted) permission.value = null;
    }
  }

  async function readStatus() {
    const viewer = identity;
    void readPermission();
    try {
      const next = await getTelegramAccountLoginRuntimeStatusApi();
      if (viewer === identity) status.value = next;
    } catch {
      if (viewer === identity) status.value = undefined;
    }
  }

  async function refresh() {
    if (!allowed.value || busy.value) return;
    const viewer = identity;
    loading.value = true;
    try {
      await readStatus();
    } finally {
      if (viewer === identity) loading.value = false;
    }
  }

  async function toggle() {
    const current = status.value;
    if (!current || !canManage.value || busy.value) return;
    const viewer = identity;
    saving.value = true;
    let saved = false;
    let effective = false;
    try {
      const { modules } = await setModuleApi({
        enabled: current.network_enabled,
        key: moduleKey,
        version: current.network_version,
      });
      if (viewer !== identity) return;
      saved = true;
      effective = modules.some((row) => row.key === moduleKey && row.effective);
      auth.setDisabledModules(
        disabledAfterUpdate(auth.disabledModules, modules),
      );
    } catch (error) {
      if (viewer !== identity) return;
      message.error(
        error instanceof BotApiError && error.status === 409
          ? '开关已被其他管理员修改，请核对最新状态。'
          : botApiErrorMessage(error, '无法确认保存结果，请核对最新状态。'),
      );
    }
    // 保存冲突或响应丢失时只回读，不重放切换。凭据也可能已在运行设置中更新。
    if (viewer !== identity) return;
    await readStatus();
    if (viewer !== identity) return;
    saving.value = false;
    if (refreshAfterSave) {
      refreshAfterSave = false;
      await refresh();
      if (viewer !== identity) return;
    }
    if (!saved) return;
    if (
      !status.value ||
      status.value.network_version !== current.network_version + 1 ||
      status.value.network_enabled !== effective
    ) {
      message.warning('账号开关状态无法确认或已变化，请重新核对最新状态。');
    } else if (!current.network_enabled && !status.value.ready) {
      message.warning(
        '开关已保存，但登录仍未生效，请确认 Telegram 账号模块和 API 凭据已配置。',
      );
    }
  }

  watch(
    () => auth.resumeRevision,
    () => {
      if (!allowed.value) return;
      if (saving.value) {
        refreshAfterSave = true;
        return;
      }
      identity++;
      loading.value = false;
      void refresh();
    },
  );
  watch(
    [allowed, eligible, () => auth.session?.user?.id],
    () => {
      identity++;
      permissionRead?.abort();
      permission.value = undefined;
      status.value = undefined;
      loading.value = false;
      saving.value = false;
      refreshAfterSave = false;
      void refresh();
    },
    { flush: 'sync' },
  );
  onBeforeUnmount(() => {
    identity++;
    permissionRead?.abort();
  });
  onMounted(refresh);
  onActivated(refresh);

  return {
    busy,
    canManage,
    ready,
    refresh,
    restriction,
    saving,
    status,
    toggle,
  };
}
