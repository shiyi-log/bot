import type { VNode } from 'vue';

import type { NetworkControls, NetworkRow } from '#/api/network-control';

import { createApp, h, KeepAlive, nextTick, reactive } from 'vue';
import { createMemoryHistory, createRouter, RouterView } from 'vue-router';

import { afterEach, expect, it, vi } from 'vitest';

import Settings from './index.vue';

const { connections, general, request } = vi.hoisted(() => ({
  connections: vi.fn(),
  general: vi.fn(),
  request: vi.fn(),
}));
const auth = reactive({
  can: vi.fn((_key: string) => true),
  moduleEnabled: vi.fn((_key: string) => true),
  refreshSession: vi.fn().mockResolvedValue(undefined),
  session: {
    authenticated: true,
    local_access: false,
    user: { id: 'operator' },
  },
  settingsAllowed: true,
});
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/api/bot-settings', () => ({ getBotSettingsApi: general }));
vi.mock('#/router/guard', () => ({
  recheckAccess: () => auth.refreshSession(),
}));
vi.mock('#/store', () => ({ useAuthStore: () => auth }));
vi.mock('./runtime-connections.vue', () => ({
  default: { mounted: connections, render: () => h('div') },
}));
vi.mock('./NetworkOptions.vue', () => ({ default: () => '附属网络配置' }));

const path = '/network-controls/';
const telegram: NetworkRow = {
  detail: '轮询与消息发送已关闭',
  enabled: false,
  key: 'telegram',
  label: 'Telegram Bot API',
  last_error_at: null,
  last_success_at: null,
  source: 'environment',
  state: 'off',
  version: 0,
  workers: ['run_bot', 'process_private_messages'],
};
const tron: NetworkRow = {
  ...telegram,
  detail: '节点暂时不可用',
  key: 'tron',
  label: 'TRON 只读网络',
  enabled: true,
  source: 'database',
  version: 4,
  state: 'partial',
  workers: [],
};
function snapshot(changes: Partial<NetworkControls> = {}) {
  const data: NetworkControls = {
    active_recharges: 2,
    broadcast_ready: false,
    can_manage: true,
    networks: [telegram, tron],
    pending_messages: 7,
    recharge_ready: false,
    workers: [
      {
        key: 'process_private_messages',
        label: '私聊任务',
        detail: '请核对投递进程',
        state: 'stale',
        heartbeat_at: '2026-12-19T01:05:00Z',
      },
    ],
    ...changes,
  };
  return { data };
}

function readySnapshot() {
  return snapshot({
    broadcast_ready: true,
    recharge_ready: true,
    networks: [
      {
        ...telegram,
        enabled: true,
        state: 'running',
        detail: '轮询与投递正常',
      },
      { ...tron, state: 'running', detail: '扫块正常' },
    ],
    workers: [
      'run_bot',
      'process_private_messages',
      'scan_tron_blocks',
      'recharge',
    ].map((key) => ({
      key,
      label: key,
      detail: '任务正常',
      state: 'running',
      heartbeat_at: '2026-12-19T01:05:00Z',
    })),
  });
}

const writes = () =>
  request.mock.calls.filter(([config]) => config.method === 'PATCH');
const text = () => document.body.textContent?.replaceAll(/\s+/gu, '');
function control(label: string) {
  const el = document.querySelector<HTMLButtonElement>(
    `button[aria-label="${label}"]`,
  );
  if (!el) throw new Error(`找不到开关 ${label}`);
  return el;
}
function button(label: string) {
  const el = [...document.querySelectorAll('button')].find(
    (node) => node.textContent?.replaceAll(/\s+/gu, '') === label,
  );
  if (!el) throw new Error(`找不到按钮 ${label}`);
  return el;
}

let unmount: (() => void) | undefined;
async function mount() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        component: Settings,
        name: 'TelegramBotSettings',
        path: '/admin/settings',
      },
      { component: { render: () => '其他页面' }, path: '/other' },
      { component: { render: () => '模块管理' }, path: '/admin/modules' },
      { component: { render: () => '管理员登录' }, path: '/auth/login' },
    ],
  });
  await router.push('/admin/settings?tab=network&context=keep');
  const app = createApp(() =>
    h(RouterView, null, {
      default: ({ Component }: { Component: VNode }) =>
        h(KeepAlive, null, () => Component),
    }),
  ).use(router);
  const host = document.createElement('div');
  document.body.append(host);
  app.mount(host);
  unmount = () => app.unmount();
  await vi.waitFor(() => expect(request).toHaveBeenCalled());
  await nextTick();
  return router;
}
async function ask(label: string, action = '开启') {
  await vi.waitFor(() => expect(control(label).disabled).toBe(false));
  control(label).click();
  await vi.waitFor(() => expect(button(`确认${action}`)).toBeDefined());
}
afterEach(() => {
  unmount?.();
  unmount = undefined;
  auth.session.local_access = false;
  auth.session.user.id = 'operator';
  auth.settingsAllowed = true;
  auth.can.mockReset();
  auth.moduleEnabled.mockReset();
  vi.restoreAllMocks();
  vi.useRealTimers();
  request.mockReset();
  general.mockReset();
  connections.mockReset();
  auth.refreshSession.mockClear();
  document.body.replaceChildren();
});

it('网络直达独立加载，区分权限、真实心跳和开单状态，切回基础设置保留其他查询参数', async () => {
  request.mockResolvedValue(snapshot({ can_manage: false }));
  general.mockRejectedValue(new Error('读取基础设置失败'));
  const router = await mount();
  await vi.waitFor(() => expect(text()).toContain('只读模式'));
  expect(request.mock.calls[0]?.[0].url).toBe(path);
  expect(general).not.toHaveBeenCalled();
  expect(control(tron.label).disabled).toBe(true);
  expect(control(tron.label).getAttribute('aria-checked')).toBe('true');
  for (const phrase of [
    '部分可用',
    '心跳已过期',
    '请核对投递进程',
    '09:05:00',
    '暂停提交',
    '待发7条',
    '暂停开单',
    '待到账2笔',
  ]) {
    expect(text()).toContain(phrase);
  }
  expect(text()).not.toContain('附属网络配置');
  const generalTab = [...document.querySelectorAll('label')]
    .find((row) => row.textContent?.trim() === '基础设置')
    ?.querySelector('input');
  expect(generalTab).toBeTruthy();
  generalTab?.click();
  await vi.waitFor(() => expect(general).toHaveBeenCalledTimes(1));
  expect(router.currentRoute.value.query).toEqual({ context: 'keep' });
  expect(writes()).toHaveLength(0);
});

it('缓存的运行设置忽略其他路由的标签，首次进入基础设置才加载并保留草稿', async () => {
  request.mockResolvedValue(snapshot());
  general.mockResolvedValue({
    telegram_api_id: '123',
    tron_api_key_previews: [],
    tron_api_url: 'https://example.com',
  });
  const router = await mount();
  await router.push('/other');
  await nextTick();
  expect(text()).toBe('其他页面');
  expect(general).not.toHaveBeenCalled();
  expect(connections).not.toHaveBeenCalled();

  await router.push('/admin/settings?tab=network');
  await vi.waitFor(() => expect(control(telegram.label).disabled).toBe(false));
  expect(general).not.toHaveBeenCalled();
  expect(connections).not.toHaveBeenCalled();

  await router.push('/admin/settings');
  const apiId = () =>
    document.querySelector<HTMLInputElement>(
      'input[placeholder*="TELEGRAM_API_ID"]',
    );
  await vi.waitFor(() => expect(apiId()?.value).toBe('123'));
  const draft = apiId();
  if (!draft) throw new Error('找不到 Telegram API ID');
  draft.value = '456';
  draft.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();

  request.mockClear();
  await router.push('/other?tab=network');
  await nextTick();
  expect(request).not.toHaveBeenCalled();
  await router.push('/admin/settings');
  await nextTick();
  expect(apiId()?.value).toBe('456');
  expect(general).toHaveBeenCalledTimes(1);
  expect(connections).toHaveBeenCalledTimes(1);
});

it('本机只读身份提供员工管理员登录入口', async () => {
  auth.session.local_access = true;
  request.mockResolvedValue(snapshot({ can_manage: false }));
  await mount();
  await vi.waitFor(() => expect(text()).toContain('只读模式'));
  const login = [...document.querySelectorAll('a')].find((link) =>
    link.textContent?.includes('登录员工超级管理员账号'),
  );
  expect(login?.getAttribute('href')).toContain('/login');
  expect(login?.getAttribute('href')).toContain('/admin/settings?tab=network');
});

it('恢复 Telegram 明确确认积压数量，重复点击只写一次，已提交仍可能等待进程', async () => {
  let resolve!: (result: ReturnType<typeof snapshot>) => void;
  request.mockResolvedValueOnce(snapshot()).mockImplementationOnce(
    () =>
      new Promise((done) => {
        resolve = done;
      }),
  );
  await mount();
  await ask(telegram.label);
  expect(text()).toContain('7条待发消息');
  expect(text()).toContain('附属网络配置');
  expect(writes()).toHaveLength(0);
  const submit = button('确认开启');
  submit.click();
  submit.click();
  await vi.waitFor(() => expect(writes()).toHaveLength(1));
  expect(writes()[0]?.[0]).toMatchObject({
    url: `${path}telegram/`,
    data: { enabled: true, version: 0, confirm_pending: 7 },
  });
  expect(control(telegram.label).getAttribute('aria-checked')).toBe('false');
  resolve(
    snapshot({
      networks: [
        {
          ...telegram,
          enabled: true,
          version: 1,
          state: 'waiting',
          detail: '投递进程尚未就绪',
        },
      ],
    }),
  );
  await vi.waitFor(() => expect(text()).toContain('投递进程尚未就绪'));
  expect(text()).toContain('已保存「TelegramBotAPI」的网络设置');
  expect(text()).not.toContain('重新确认');
  expect(text()).not.toContain('确认开启');
  expect(text()).toContain('暂停提交');
  expect(control(telegram.label).getAttribute('aria-checked')).toBe('true');
});

it('关闭 TRON 提交待到账数量；409 回读并要求重新确认，不重放开关', async () => {
  request
    .mockResolvedValueOnce(snapshot())
    .mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 409, data: {} },
    })
    .mockResolvedValue(snapshot({ active_recharges: 3 }));
  await mount();
  await ask(tron.label, '关闭');
  expect(text()).toContain('2笔待到账订单');
  button('确认关闭').click();
  await vi.waitFor(() => expect(text()).toContain('待到账3笔'));
  expect(text()).toContain('重新确认');
  expect(writes()).toHaveLength(1);
  expect(writes()[0]?.[0]).toMatchObject({
    url: `${path}tron/`,
    data: { enabled: false, version: 4, confirm_recharges: 2 },
  });
});

it('手动登录独立于账号后台网络，保存后刷新会话并以真实状态展示', async () => {
  const login: NetworkRow = {
    ...telegram,
    key: 'telegram_account_network',
    label: '手动账号登录',
    workers: [],
  };
  request
    .mockResolvedValueOnce(snapshot({ networks: [login] }))
    .mockResolvedValueOnce(
      snapshot({
        networks: [
          {
            ...login,
            state: 'ready',
            enabled: true,
            version: 1,
            detail: '登录可用',
          },
        ],
      }),
    );
  await mount();
  await ask(login.label);
  button('确认开启').click();
  await vi.waitFor(() => expect(text()).toContain('允许调用'));
  expect(text()).toContain('最近成功暂无记录');
  expect(auth.refreshSession).toHaveBeenCalledOnce();
  expect(writes()[0]?.[0].data).toEqual({ enabled: true, version: 0 });
});

it.each([
  null,
  snapshot(),
  snapshot({
    networks: [{ ...telegram, enabled: true, state: 'waiting', version: 3 }],
  }),
])('超时或回执未确认变更时仅回读一次，不提示保存成功', async (response) => {
  request.mockResolvedValueOnce(snapshot());
  if (response) request.mockResolvedValueOnce(response);
  else request.mockRejectedValueOnce(new Error('internal'));
  request.mockResolvedValue(snapshot({ pending_messages: 8 }));
  await mount();
  await ask(telegram.label);
  button('确认开启').click();
  await vi.waitFor(() => expect(text()).toContain('待发8条'));
  expect(text()).toContain('无法确认');
  expect(text()).not.toContain('已保存');
  expect(text()).not.toContain('internal');
  expect(writes()).toHaveLength(1);
});

it('空数据及损坏响应不显示可操作开关，手动刷新能恢复', async () => {
  request
    .mockResolvedValueOnce(snapshot({ networks: [], workers: [] }))
    .mockResolvedValueOnce(snapshot({ pending_messages: -1 }))
    .mockResolvedValueOnce(snapshot());
  await mount();
  await vi.waitFor(() => expect(text()).toContain('暂无网络设置'));
  button('刷新状态').click();
  await vi.waitFor(() => expect(text()).toContain('无法读取运行状态'));
  expect(document.querySelector('button[role="switch"]')).toBeNull();
  button('刷新状态').click();
  await vi.waitFor(() => expect(control(telegram.label).disabled).toBe(false));
});

it('自动刷新遇到数量变化会取消旧确认，页面隐藏或卸载停止轮询', async () => {
  vi.useFakeTimers();
  const visibility = vi
    .spyOn(document, 'visibilityState', 'get')
    .mockReturnValue('visible');
  request
    .mockResolvedValueOnce(snapshot())
    .mockResolvedValue(snapshot({ pending_messages: 4 }));
  await mount();
  await ask(telegram.label);
  await vi.advanceTimersByTimeAsync(5000);
  expect(text()).toContain('请核对最新状态后重新确认');
  expect(text()).toContain('待发4条');
  expect(writes()).toHaveLength(0);
  visibility.mockReturnValue('hidden');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.advanceTimersByTimeAsync(30_000);
  expect(request).toHaveBeenCalledTimes(2);
  visibility.mockReturnValue('visible');
  document.dispatchEvent(new Event('visibilitychange'));
  await nextTick();
  expect(request).toHaveBeenCalledTimes(3);
  unmount?.();
  unmount = undefined;
  await vi.advanceTimersByTimeAsync(20_000);
  expect(request).toHaveBeenCalledTimes(3);
});

it('前一次轮询的迟到结果不会覆盖开关写回', async () => {
  vi.useFakeTimers();
  let finish!: (result: ReturnType<typeof snapshot>) => void;
  request
    .mockResolvedValueOnce(snapshot())
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    )
    .mockResolvedValue(
      snapshot({
        networks: [
          {
            ...telegram,
            enabled: true,
            version: 1,
            state: 'running',
            detail: '投递已恢复',
          },
        ],
        workers: readySnapshot().data.workers,
      }),
    );
  await mount();
  await vi.advanceTimersByTimeAsync(5000);
  await ask(telegram.label);
  button('确认开启').click();
  await vi.waitFor(() => expect(text()).toContain('投递已恢复'));
  expect(request.mock.calls[1]?.[0].signal.aborted).toBe(true);
  finish(snapshot());
  await nextTick();
  expect(text()).toContain('投递已恢复');
  expect(control(telegram.label).getAttribute('aria-checked')).toBe('true');
});

it('撤销运行设置权限后立即终止确认和轮询，恢复权限只重读一次', async () => {
  vi.useFakeTimers();
  auth.can.mockImplementation(
    (key) => key !== 'settings.manage' || auth.settingsAllowed,
  );
  request.mockResolvedValue(snapshot());
  await mount();
  await ask(telegram.label);
  auth.settingsAllowed = false;
  await nextTick();
  expect(text()).toContain('当前账号无运行设置权限');
  expect(text()).not.toContain('确认开启');
  expect(document.querySelector('[role="switch"]')).toBeNull();
  await vi.advanceTimersByTimeAsync(15_000);
  expect(request).toHaveBeenCalledOnce();
  auth.settingsAllowed = true;
  await vi.waitFor(() => expect(control(telegram.label).disabled).toBe(false));
  expect(request).toHaveBeenCalledTimes(2);
  expect(writes()).toHaveLength(0);
});

it('切换操作员时清理旧确认，当前只读身份无法继续提交', async () => {
  request
    .mockResolvedValueOnce(snapshot())
    .mockResolvedValue(snapshot({ can_manage: false }));
  await mount();
  await ask(tron.label, '关闭');
  auth.session.user.id = 'readonly';
  await vi.waitFor(() => expect(text()).toContain('只读模式'));
  expect(text()).not.toContain('确认关闭');
  expect(control(tron.label).disabled).toBe(true);
  expect(writes()).toHaveLength(0);
});

it('切换账号后忽略前一位管理员的迟到写入结果', async () => {
  let finish!: (result: ReturnType<typeof snapshot>) => void;
  request
    .mockResolvedValueOnce(snapshot())
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    )
    .mockResolvedValue(snapshot({ can_manage: false, pending_messages: 3 }));
  await mount();
  await ask(telegram.label);
  button('确认开启').click();
  await vi.waitFor(() => expect(writes()).toHaveLength(1));
  auth.session.user.id = 'readonly';
  await vi.waitFor(() => expect(text()).toContain('待发3条'));
  finish(snapshot({ networks: [{ ...telegram, enabled: true, version: 1 }] }));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(text()).toContain('待发3条');
  expect(text()).not.toContain('已保存');
  expect(text()).not.toContain('附属网络配置');
  expect(control(telegram.label).disabled).toBe(true);
  expect(writes()).toHaveLength(1);
});

it('共享任务正常但单发已停时保留阻断说明和处理入口，不宣称单发可提交', async () => {
  auth.moduleEnabled.mockImplementation((key) => key !== 'private_messages');
  request.mockResolvedValue(readySnapshot());
  await mount();
  await vi.waitFor(() => expect(text()).toContain('任务已就绪'));
  expect(text()).toContain('单人私聊发送已暂停');
  expect(text()).toContain('先核对待发消息');
  expect(text()).not.toContain('可提交');
  expect(document.querySelector('a[href="/admin/modules"]')).not.toBeNull();
  expect(writes()).toHaveLength(0);
});

it('无单发和模块管理权限时保留共享任务和权限提示，隐藏模块链接', async () => {
  auth.can.mockImplementation(
    (key) => !['broadcasts.manage', 'modules.manage'].includes(key),
  );
  request.mockResolvedValue(readySnapshot());
  await mount();
  await vi.waitFor(() => expect(text()).toContain('任务已就绪'));
  expect(text()).toContain('没有通过机器人发送私聊消息的权限');
  expect(document.querySelector('a[href="/admin/modules"]')).toBeNull();
  expect(writes()).toHaveLength(0);
});

it('网络已关或心跳与就绪汇总矛盾时展示未知和复核路径，仍能查看开关', async () => {
  request.mockResolvedValue(
    snapshot({ broadcast_ready: true, recharge_ready: true }),
  );
  await mount();
  await vi.waitFor(() =>
    expect(text()).toContain('汇总状态与许可或任务心跳不一致'),
  );
  expect(text()).toContain('状态未知');
  expect(text()).not.toContain('可开单');
  expect(text()).not.toContain('任务已就绪');
  expect(control(telegram.label).getAttribute('aria-checked')).toBe('false');
  expect(writes()).toHaveLength(0);
});

it.each(['paused', 'false-ready', 'bad-beat', 'no-poll'] as const)(
  '主动停用私聊队列时核对轮询和投递状态（%s）',
  async (mode) => {
    const first = readySnapshot();
    const data = first.data;
    const [network] = data.networks;
    const [polling, delivery] = data.workers;
    if (!network || !polling || !delivery) throw new Error('缺少测试任务');
    data.broadcast_ready = mode === 'false-ready' || mode === 'bad-beat';
    network.detail = '仅轮询运行中';
    data.workers[1] = {
      ...delivery,
      required: false,
      ...(mode === 'bad-beat' ? {} : { state: 'stopped', heartbeat_at: null }),
      detail: '私聊队列已关闭',
    };
    if (mode === 'no-poll') polling.heartbeat_at = null;
    request.mockResolvedValueOnce(first).mockResolvedValueOnce(readySnapshot());
    await mount();
    await vi.waitFor(() => expect(text()).toContain('待发7条'));
    expect(text()).not.toContain('任务已就绪');
    if (mode === 'paused') {
      expect(text()).toContain('仅轮询运行中');
      expect(text()).toContain('无需调度');
      expect(text()).not.toContain('状态未知');
    } else {
      expect(text()).toContain('状态未知');
      expect(text()).not.toContain('仅轮询运行中');
    }
    expect(control(telegram.label).disabled).toBe(false);
    button('刷新状态').click();
    await vi.waitFor(() => expect(text()).toContain('任务已就绪'));
    expect(text()).not.toContain('无需调度');
    expect(writes()).toHaveLength(0);
  },
);

it('恢复标签页后不能用旧心跳显示可开单，读取失败时禁止操作并能重新加载', async () => {
  vi.useFakeTimers();
  const visibility = vi
    .spyOn(document, 'visibilityState', 'get')
    .mockReturnValue('visible');
  request
    .mockResolvedValueOnce(readySnapshot())
    .mockRejectedValueOnce(new Error('internal'))
    .mockResolvedValue(snapshot());
  await mount();
  await vi.waitFor(() => expect(text()).toContain('可开单'));
  expect(text()).toContain('任务已就绪');
  visibility.mockReturnValue('hidden');
  document.dispatchEvent(new Event('visibilitychange'));
  await nextTick();
  expect(text()).not.toContain('可开单');
  visibility.mockReturnValue('visible');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.waitFor(() => expect(text()).toContain('无法读取运行状态'));
  expect(text()).not.toContain('任务已就绪');
  expect(document.querySelector('button[role="switch"]')).toBeNull();
  await vi.advanceTimersByTimeAsync(5000);
  expect(text()).toContain('暂停开单');
  expect(text()).not.toContain('无法读取运行状态');
});

it('AWS 切换前说明费用和账户操作边界，取消不会触发写入', async () => {
  const aws = {
    ...telegram,
    key: 'aws_lightsail',
    label: 'AWS 光帆',
    workers: [],
  };
  request.mockResolvedValue(snapshot({ networks: [aws] }));
  await mount();
  await ask(aws.label);
  expect(text()).toContain('可能产生费用');
  button('取消').click();
  await vi.waitFor(() => expect(control(aws.label).disabled).toBe(false));
  expect(control(aws.label).getAttribute('aria-checked')).toBe('false');
  expect(writes()).toHaveLength(0);
});
