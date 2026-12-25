import type { TelegramAccountLoginRuntimeStatus } from '#/api/telegram-accounts';

import { createApp } from 'vue';

import { afterEach, expect, it, vi } from 'vitest';

import { useAccountNetwork } from './use-account-network';

const { api, feedback } = vi.hoisted(() => ({
  api: { getStatus: vi.fn(), setModule: vi.fn() },
  feedback: { warning: vi.fn(), error: vi.fn() },
}));

vi.mock('#/api/telegram-accounts', () => ({
  getTelegramAccountLoginRuntimeStatusApi: api.getStatus,
}));
vi.mock('#/api/network-control', () => ({
  getNetworkControlsApi: async () => ({ can_manage: true }),
}));
vi.mock('#/api/modules', () => ({
  disabledAfterUpdate: vi.fn(() => []),
  setModuleApi: api.setModule,
}));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: () => true,
    disabledModules: [],
    moduleEnabled: () => true,
    session: { authenticated: true, user: { id: '1' } },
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

let unmount: (() => void) | undefined;
afterEach(() => {
  unmount?.();
  unmount = undefined;
  vi.resetAllMocks();
});

async function enableLogin(
  effective: boolean,
  latest: TelegramAccountLoginRuntimeStatus,
) {
  api.getStatus
    .mockResolvedValueOnce(runtime(false, 0, true))
    .mockResolvedValueOnce(latest);
  api.setModule.mockResolvedValue({
    modules: [{ key: 'telegram_account_network', effective }],
  });
  let network!: ReturnType<typeof useAccountNetwork>;
  const app = createApp({
    setup() {
      network = useAccountNetwork();
      return () => null;
    },
  });
  app.mount(document.createElement('div'));
  unmount = () => app.unmount();
  await vi.waitFor(() => expect(network.status.value?.network_version).toBe(0));
  await network.toggle();
  expect(api.setModule).toHaveBeenCalledOnce();
  expect(feedback.error).not.toHaveBeenCalled();
  return network;
}

it.each([
  [
    false,
    '开关已保存，但登录仍未生效，请确认 Telegram 账号模块和 API 凭据已配置。',
  ],
  [true, '账号开关状态无法确认或已变化，请重新核对最新状态。'],
] as const)(
  '开启后回读未生效时按回执中的生效状态 %s 区分依赖阻断与状态变化',
  async (effective, warning) => {
    const network = await enableLogin(effective, runtime(false, 1, true));
    expect(network.ready.value).toBe(false);
    expect(feedback.warning).toHaveBeenCalledExactlyOnceWith(warning);
  },
);

it('网络开关已开启但凭据缺失时提示管理员', async () => {
  const network = await enableLogin(true, runtime(true, 1, false));
  expect(network.status.value?.network_enabled).toBe(true);
  expect(network.status.value?.credentials_configured).toBe(false);
  expect(network.ready.value).toBe(false);
  expect(feedback.warning).toHaveBeenCalledOnce();
});
