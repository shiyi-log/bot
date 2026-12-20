import type { TelegramAccountLoginRuntimeStatus } from '#/api/telegram-accounts';

import { computed, onActivated, onMounted, shallowRef } from 'vue';

import { message } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { setModuleApi } from '#/api/modules';
import { getTelegramAccountLoginRuntimeStatusApi } from '#/api/telegram-accounts';
import { useAuthStore } from '#/store';

const moduleKey = 'telegram_account_network';

export function useAccountNetwork() {
  const auth = useAuthStore();
  const status = shallowRef<TelegramAccountLoginRuntimeStatus>();
  const loading = shallowRef(false);
  const saving = shallowRef(false);
  const busy = computed(() => loading.value || saving.value);
  const ready = computed(() => !busy.value && status.value?.ready === true);
  const canManage = computed(() => auth.can('modules.manage'));

  async function readStatus() {
    try {
      status.value = await getTelegramAccountLoginRuntimeStatusApi();
    } catch {
      status.value = undefined;
    }
  }

  async function refresh() {
    if (busy.value) return;
    loading.value = true;
    try {
      await readStatus();
    } finally {
      loading.value = false;
    }
  }

  async function toggle() {
    const current = status.value;
    if (!current || !canManage.value || busy.value) return;
    saving.value = true;
    let saved = false;
    try {
      const { modules } = await setModuleApi({
        enabled: current.network_enabled,
        key: moduleKey,
        version: current.network_version,
      });
      saved = true;
      auth.setDisabledModules(
        modules.filter((item) => !item.effective).map((item) => item.key),
      );
    } catch (error) {
      message.error(
        error instanceof BotApiError && error.status === 409
          ? '开关已被其他管理员修改，请核对最新状态。'
          : botApiErrorMessage(error, '无法确认保存结果，请核对最新状态。'),
      );
    } finally {
      // 保存冲突或响应丢失时只回读，不重放切换。凭据也可能已在运行设置中更新。
      await readStatus();
      saving.value = false;
      if (
        saved &&
        !current.network_enabled &&
        status.value &&
        !status.value.network_enabled
      ) {
        message.warning('开关已保存，但登录仍未生效，请确认 Telegram 账号模块和 API 凭据已配置。');
      }
    }
  }

  onMounted(refresh);
  onActivated(refresh);

  return { busy, canManage, ready, refresh, saving, status, toggle };
}
