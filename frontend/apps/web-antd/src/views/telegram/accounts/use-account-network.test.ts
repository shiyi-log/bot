import type { TelegramAccountLoginRuntimeStatus } from '#/api/telegram-accounts';

import { createApp, nextTick } from 'vue';

import { afterEach, expect, it, vi } from 'vitest';

import { useAccountNetwork } from './use-account-network';

const { api, feedback } = vi.hoisted(() => ({
  api: { getStatus: vi.fn(), setModule: vi.fn() },
  feedback: { warning: vi.fn(), error: vi.fn() },
}));

vi.mock('#/api/telegram-accounts', () => ({
  getTelegramAccountLoginRuntimeStatusApi: api.getStatus,
}));
vi.mock('#/api/modules', () => ({ setModuleApi: api.setModule }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: () => true,
    setDisabledModules: vi.fn(),
  }),
}));
vi.mock('ant-design-vue', () => ({ message: feedback }));

function runtime(enabled: boolean, version: number, configured: boolean) {
  return {
    credentials_configured: configured,
    network_enabled: enabled,
    network_version: version,
    ready: enabled && configured,
  } satisfies TelegramAccountLoginRuntimeStatus;
}

afterEach(() => vi.resetAllMocks());

it('开启设置已保存但因父模块或凭据条件仍未生效时提示管理员', async () => {
  api.getStatus
    .mockResolvedValueOnce(runtime(false, 0, true))
    .mockResolvedValueOnce(runtime(false, 1, true));
  api.setModule.mockResolvedValue({
    modules: [{ key: 'telegram_account_network', effective: false }],
  });

  let network!: ReturnType<typeof useAccountNetwork>;
  const app = createApp({
    setup() {
      network = useAccountNetwork();
      return () => null;
    },
  });
  const host = document.createElement('div');
  app.mount(host);
  try {
    await vi.waitFor(() => expect(network.status.value?.network_version).toBe(0));
    await network.toggle();
    expect(api.setModule).toHaveBeenCalledOnce();
    expect(feedback.warning).toHaveBeenCalledWith(
      '开关已保存，但登录仍未生效，请确认 Telegram 账号模块和 API 凭据已配置。',
    );
  } finally {
    app.unmount();
  }
});

it('网络开关已开启但凭据缺失时提示管理员', async () => {
  api.getStatus
    .mockResolvedValueOnce(runtime(false, 0, true))
    .mockResolvedValueOnce(runtime(true, 1, false));
  api.setModule.mockResolvedValue({
    modules: [{ key: 'telegram_account_network', effective: true }],
  });

  let network!: ReturnType<typeof useAccountNetwork>;
  const app = createApp({
    setup() {
      network = useAccountNetwork();
      return () => null;
    },
  });
  const host = document.createElement('div');
  app.mount(host);
  try {
    await vi.waitFor(() => expect(network.status.value?.network_version).toBe(0));
    await network.toggle();
    expect(network.status.value?.network_enabled).toBe(true);
    expect(network.status.value?.credentials_configured).toBe(false);
    expect(network.ready.value).toBe(false);
    expect(feedback.warning).toHaveBeenCalledOnce();
  } finally {
    app.unmount();
  }
});
