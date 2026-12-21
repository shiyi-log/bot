import type {
  BarkContentMode,
  TelegramGroup,
  TelegramGroupMember,
  TelegramUser,
  UserNotificationSettings,
} from '#/api/telegram-directory';

import { createApp, h, nextTick, shallowRef } from 'vue';
import { createMemoryHistory, createRouter, RouterView } from 'vue-router';

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { BotApiError } from '#/api/bot-api-error';

import GroupMembers from './group-members/index.vue';
import Groups from './groups/index.vue';
import Users from './users/index.vue';

const api = vi.hoisted(() => ({
  getDirectoryBotApi: vi.fn(),
  getDirectoryBotsApi: vi.fn(),
  getTelegramGroupApi: vi.fn(),
  getTelegramGroupMembersApi: vi.fn(),
  getTelegramGroupsApi: vi.fn(),
  getTelegramUsersApi: vi.fn(),
  getUserNotificationSettingsApi: vi.fn(),
  updateUserNotificationSettingsApi: vi.fn(),
}));
const can = vi.hoisted(() => vi.fn<(capability: string) => boolean>());
const moduleEnabled = vi.hoisted(() => vi.fn((_key: string) => true));

vi.mock('#/api/telegram-directory', () => api);
vi.mock('#/store', () => ({
  useAuthStore: () => ({ can, moduleEnabled }),
}));

const largeUserId = '9007199254740993';
const largeGroupId = '-9007199254740993';
const membersPath = '/admin/telegram-group-members';
const bot = { id: 101, name: '主要机器人' };
const otherBot = { id: 202, name: '另一机器人' };
const user: TelegramUser = {
  bot: bot.id,
  bot_name: bot.name,
  first_name: '测试用户',
  first_seen_at: null,
  id: 1,
  is_active: true,
  is_bot: false,
  language_code: '',
  last_name: '',
  last_seen_at: null,
  message_count: 1,
  telegram_id: 42,
  username: 'safe_id',
};
const group: TelegramGroup = {
  bot: bot.id,
  bot_name: bot.name,
  first_seen_at: null,
  group_type: 'supergroup',
  id: 301,
  is_active: true,
  last_seen_at: null,
  member_count: 1,
  message_count: 1,
  telegram_id: largeGroupId,
  title: '',
  username: '',
};

beforeEach(() => {
  api.getDirectoryBotsApi.mockResolvedValue(page([bot, otherBot]));
  api.getDirectoryBotApi.mockImplementation(async (id: number) =>
    [bot, otherBot].find((item) => item.id === id),
  );
});
afterEach(() => vi.resetAllMocks());

function page<T>(results: T[]) {
  return { count: results.length, next: null, previous: null, results };
}

function pendingGroups() {
  type Result = ReturnType<typeof page<TelegramGroup>>;
  let resolve!: (value: Result) => void;
  const promise = new Promise<Result>((accept) => {
    resolve = accept;
  });
  return { promise, resolve };
}

async function mountDirectory(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      {
        component: Users,
        name: 'TelegramUsers',
        path: '/admin/telegram-users',
      },
      {
        component: Groups,
        name: 'TelegramGroups',
        path: '/admin/telegram-groups',
      },
      {
        component: GroupMembers,
        name: 'TelegramGroupMembers',
        path: membersPath,
      },
    ],
  });
  await router.push(path);

  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp({ render: () => h(RouterView) }).use(router);
  app.mount(host);
  return {
    host,
    router,
    unmount: () => {
      app.unmount();
      host.remove();
    },
  };
}

function tableCells(host: HTMLElement) {
  return [...host.querySelectorAll('tbody td')].map((cell) =>
    cell.textContent?.trim(),
  );
}

function openSelect(host: HTMLElement, label: string) {
  const trigger = host
    .querySelector(`[aria-label="${label}"]`)
    ?.closest('.ant-select')
    ?.querySelector('.ant-select-selector');
  if (!trigger) throw new Error(`找不到${label}选择器`);
  trigger.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
}

it(
  '同时逐字显示数字用户 ID 与超出 JavaScript 安全范围的字符串用户 ID',
  { timeout: 30_000 },
  async () => {
    api.getTelegramUsersApi.mockResolvedValue(
      page([
        user,
        { ...user, id: 2, telegram_id: largeUserId, username: 'large_id' },
      ]),
    );

    const { host, unmount } = await mountDirectory('/admin/telegram-users');
    try {
      await vi.waitFor(() =>
        expect(tableCells(host)).toEqual(
          expect.arrayContaining([bot.name, '42', largeUserId]),
        ),
      );
      expect(host.textContent).not.toContain('余额');
      expect(host.textContent).not.toContain('通知参数');
    } finally {
      unmount();
    }
  },
);

it('关闭商城时隐藏用户余额，关闭目录时移除通知参数入口', async () => {
  can.mockReturnValue(true);
  const directory = shallowRef(true);
  moduleEnabled.mockImplementation(
    (key) => key === 'directory' && directory.value,
  );
  api.getTelegramUsersApi.mockResolvedValue(
    page([{ ...user, trx_balance: '0.000001', usdt_balance: '1234.5678' }]),
  );
  const { host, unmount } = await mountDirectory('/admin/telegram-users');
  try {
    await vi.waitFor(() => expect(host.textContent).toContain('通知参数'));
    expect(host.textContent).not.toContain('余额');
    expect(host.textContent).not.toContain('1234.5678');
    directory.value = false;
    await vi.waitFor(() => expect(host.textContent).not.toContain('通知参数'));
  } finally {
    unmount();
  }
});

it('用户余额保留完整精度，区分零和未知，权限撤销后隐藏两列', async () => {
  const allowed = shallowRef(true);
  can.mockImplementation(
    (capability: string) => capability === 'commerce.orders' && allowed.value,
  );
  api.getTelegramUsersApi.mockResolvedValue(
    page<TelegramUser>([
      { ...user, trx_balance: '0.000001', usdt_balance: '9007199254.740993' },
      { ...user, id: 2, telegram_id: 43, trx_balance: '0', usdt_balance: '0' },
    ]),
  );
  const { host, router, unmount } = await mountDirectory(
    '/admin/telegram-users',
  );
  try {
    await vi.waitFor(() =>
      expect(tableCells(host)).toContain('9007199254.740993'),
    );
    expect(host.textContent).toContain('TRX 余额');
    expect(host.textContent).toContain('USDT 余额');
    expect(tableCells(host)).toContain('0.000001');
    expect(tableCells(host).filter((text) => text === '0')).toHaveLength(2);
    allowed.value = false;
    await vi.waitFor(() => expect(host.textContent).not.toContain('余额'));
    expect(host.textContent).not.toContain('9007199254.740993');
    expect(host.textContent).not.toContain('0.000001');

    api.getTelegramUsersApi.mockResolvedValue(
      page<TelegramUser>([
        {
          ...user,
          bot: otherBot.id,
          bot_name: otherBot.name,
          trx_balance: null,
          usdt_balance: null,
        },
      ]),
    );
    await router.replace('/admin/telegram-users?bot=202');
    await vi.waitFor(() => expect(tableCells(host)).toContain(otherBot.name));
    allowed.value = true;
    await vi.waitFor(() =>
      expect(tableCells(host).filter((text) => text === '—')).toHaveLength(2),
    );
    expect(tableCells(host)).not.toContain('0');
  } finally {
    unmount();
  }
});

it(
  '原样显示负群组 ID，并用本地群组主键深链加载成员',
  { timeout: 45_000 },
  async () => {
    const member: TelegramGroupMember = {
      bot: bot.id,
      bot_name: bot.name,
      first_name: '测试成员',
      first_spoke_at: '2026-12-12T00:00:00Z',
      group: group.id,
      group_telegram_id: largeGroupId,
      group_title: '',
      id: 1,
      last_name: '',
      last_spoke_at: '2026-12-12T00:00:00Z',
      message_count: 1,
      telegram_user_id: largeUserId,
      user: 2,
      username: 'large_id',
    };
    api.getTelegramGroupsApi.mockResolvedValue(page([group]));
    api.getTelegramGroupApi.mockResolvedValue(group);
    api.getTelegramGroupMembersApi.mockResolvedValue(page([member]));

    const { host, router, unmount } = await mountDirectory(
      '/admin/telegram-groups',
    );
    try {
      await vi.waitFor(() => expect(tableCells(host)).toContain(largeGroupId));
      const viewMembers = [...host.querySelectorAll('button')].find(
        (button) => button.textContent?.trim() === '查看成员',
      );
      if (!viewMembers) throw new Error('找不到查看成员按钮');
      viewMembers.click();

      await vi.waitFor(() =>
        expect(tableCells(host)).toEqual(
          expect.arrayContaining([largeGroupId, largeUserId]),
        ),
      );
      expect(router.currentRoute.value.fullPath).toBe(
        `${membersPath}?bot=101&group=301`,
      );
      expect(api.getTelegramGroupApi).toHaveBeenCalledWith(301, 101);
      expect(api.getTelegramGroupMembersApi).toHaveBeenCalledWith(
        expect.objectContaining({ bot: 101, group: 301 }),
      );
    } finally {
      unmount();
    }
  },
);

it.each([
  ['/admin/telegram-users', api.getTelegramUsersApi],
  ['/admin/telegram-groups', api.getTelegramGroupsApi],
  [membersPath, api.getTelegramGroupMembersApi],
] as const)(
  '目录 %s 按默认机器人请求，显式无效的机器人不能回退到全局列表',
  async (path, query) => {
    query.mockResolvedValue(page([]));
    const { router, host, unmount } = await mountDirectory(path);
    try {
      await vi.waitFor(() =>
        expect(query).toHaveBeenCalledWith(
          expect.objectContaining({ bot: bot.id }),
        ),
      );
      await router.replace({ path, query: { bot: '999' } });
      await vi.waitFor(() =>
        expect(host.textContent).toContain('机器人不存在'),
      );
      expect(query).toHaveBeenCalledTimes(1);
      await router.replace({ path, query: { bot: String(otherBot.id) } });
      await vi.waitFor(() =>
        expect(query).toHaveBeenLastCalledWith(
          expect.objectContaining({ bot: otherBot.id, page: 1 }),
        ),
      );
      const input = host.querySelector<HTMLInputElement>(
        'input[aria-label^="搜索"]',
      )!;
      input.value = '示例';
      input.dispatchEvent(new Event('input', { bubbles: true }));
      await vi.waitFor(() =>
        expect(
          host.querySelector<HTMLButtonElement>('button[aria-label="搜索"]'),
        ).toBeTruthy(),
      );
      host
        .querySelector<HTMLButtonElement>('button[aria-label="搜索"]')!
        .click();
      await vi.waitFor(() =>
        expect(query).toHaveBeenLastCalledWith(
          expect.objectContaining({ bot: otherBot.id, search: '示例' }),
        ),
      );
    } finally {
      unmount();
    }
  },
);

it('切换机器人后忽略原群组和过期列表，成员链接只保留新机器人的群组', async () => {
  const late = pendingGroups();
  const second = {
    ...group,
    bot: otherBot.id,
    bot_name: otherBot.name,
    id: 302,
    title: '新群组',
  };
  api.getTelegramGroupsApi
    .mockReturnValueOnce(late.promise)
    .mockResolvedValue(page([second]));
  api.getTelegramGroupApi.mockResolvedValue(second);
  api.getTelegramGroupMembersApi.mockResolvedValue(page([]));
  const { host, router, unmount } = await mountDirectory(
    '/admin/telegram-groups?bot=101',
  );
  try {
    await vi.waitFor(() =>
      expect(api.getTelegramGroupsApi).toHaveBeenCalledWith(
        expect.objectContaining({ bot: 101 }),
      ),
    );
    await router.replace('/admin/telegram-groups?bot=202');
    await vi.waitFor(() => expect(tableCells(host)).toContain('新群组'));
    late.resolve(page([{ ...group, title: '旧群组' }]));
    await late.promise;
    await nextTick();
    expect(tableCells(host)).not.toContain('旧群组');
    expect(tableCells(host)).toContain('新群组');
    const open = [...host.querySelectorAll('button')].find(
      (button) => button.textContent?.trim() === '查看成员',
    );
    open!.click();
    await vi.waitFor(() =>
      expect(api.getTelegramGroupMembersApi).toHaveBeenCalledWith(
        expect.objectContaining({ bot: 202, group: 302 }),
      ),
    );
    expect(router.currentRoute.value.query).toEqual({
      bot: '202',
      group: '302',
    });
  } finally {
    unmount();
  }
});

it('在群组成员页面选择另一机器人时移除旧群组条件', async () => {
  api.getTelegramGroupApi.mockResolvedValue(group);
  api.getTelegramGroupMembersApi.mockResolvedValue(page([]));
  const { host, router, unmount } = await mountDirectory(
    membersPath + '?bot=101&group=301',
  );
  try {
    await vi.waitFor(() =>
      expect(api.getTelegramGroupMembersApi).toHaveBeenCalledWith(
        expect.objectContaining({ bot: 101, group: 301 }),
      ),
    );
    openSelect(host, '选择机器人');
    const option = await vi.waitFor(() => {
      const match = [
        ...document.querySelectorAll<HTMLElement>('.ant-select-item-option'),
      ].find((item) => item.textContent?.includes('另一机器人 · #202'));
      if (!match) throw new Error('找不到另一机器人的选项');
      return match;
    });
    option.click();
    await vi.waitFor(() =>
      expect(api.getTelegramGroupMembersApi).toHaveBeenLastCalledWith({
        bot: 202,
        page: 1,
        page_size: 20,
        search: '',
      }),
    );
    expect(router.currentRoute.value.query).toEqual({ bot: '202' });
    expect(host.textContent).not.toContain(largeGroupId);
  } finally {
    unmount();
  }
});

it('机器人列表为空或目录响应混入其他机器人时不显示记录', async () => {
  api.getDirectoryBotsApi.mockResolvedValueOnce(page([]));
  api.getTelegramGroupsApi.mockResolvedValue(
    page([{ ...group, title: '不应显示的群组' }]),
  );
  const { host, router, unmount } = await mountDirectory(
    '/admin/telegram-groups',
  );
  try {
    await vi.waitFor(() =>
      expect(host.textContent).toContain('选择机器人后查看记录'),
    );
    expect(api.getTelegramGroupsApi).not.toHaveBeenCalled();
    await router.replace('/admin/telegram-groups?bot=202');
    await vi.waitFor(() =>
      expect(host.textContent).toContain('加载失败，请刷新重试'),
    );
    expect(host.textContent).not.toContain('不应显示的群组');
  } finally {
    unmount();
  }
});

it('群组选择器按机器人请求，校验群组归属失败时不显示成员', async () => {
  const late = pendingGroups();
  api.getTelegramGroupApi.mockResolvedValue(group);
  api.getTelegramGroupMembersApi.mockResolvedValue(page([]));
  api.getTelegramGroupsApi
    .mockReturnValueOnce(late.promise)
    .mockResolvedValue(page([{ ...group, title: '当前群组' }]));
  const { host, router, unmount } = await mountDirectory(
    membersPath + '?bot=202&group=301',
  );
  try {
    await vi.waitFor(() => expect(host.textContent).toContain('群组不存在'));
    expect(api.getTelegramGroupApi).toHaveBeenCalledWith(301, 202);
    expect(api.getTelegramGroupMembersApi).not.toHaveBeenCalled();
    openSelect(host, '筛选群组');
    await vi.waitFor(() =>
      expect(api.getTelegramGroupsApi).toHaveBeenCalledWith(
        expect.objectContaining({ bot: 202 }),
      ),
    );
    await router.replace(membersPath + '?bot=101');
    await vi.waitFor(() =>
      expect(api.getTelegramGroupMembersApi).toHaveBeenCalledWith(
        expect.objectContaining({ bot: 101 }),
      ),
    );
    expect(api.getTelegramGroupMembersApi).toHaveBeenCalledTimes(1);
    late.resolve(page([{ ...group, bot: otherBot.id, title: '另一群组' }]));
    await late.promise;
    await nextTick();
    openSelect(host, '筛选群组');
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('当前群组'),
    );
    expect(api.getTelegramGroupsApi).toHaveBeenLastCalledWith(
      expect.objectContaining({ bot: 101 }),
    );
    expect(document.body.textContent).not.toContain('另一群组');
  } finally {
    unmount();
  }
});

const subscription = {
  address: 'TExample',
  address_enabled: true,
  bandwidth_threshold: '1',
  energy_threshold: '9007199254740993',
  id: 39,
  incoming_only: false,
  resource_enabled: true,
  transfer_enabled: true,
  trx_threshold: '1',
  usdt_threshold: '0.000001',
};
const notifications: UserNotificationSettings = {
  revision: 'v1',
  subscriptions: [subscription],
  switches: {
    authorization: true,
    permission: true,
    private: true,
    resource: true,
    transfer: true,
    trc10: true,
    usdt_freeze: false,
  },
};

function button(label: string) {
  const element = [...document.querySelectorAll('button')].find(
    (item) => item.textContent?.replaceAll(/\s+/gu, '') === label,
  );
  if (!element) throw new Error(`找不到按钮 ${label}`);
  return element;
}

function field(label: string) {
  const element = document.querySelector<HTMLInputElement>(
    `[role="dialog"] input[aria-label="${label}"]`,
  );
  if (!element) throw new Error(`找不到输入框 ${label}`);
  return element;
}

function barkChoice(mode: BarkContentMode) {
  const input = document.querySelector<HTMLInputElement>(
    `[role="radiogroup"][aria-label="推送内容"] input[value="${mode}"]`,
  );
  if (!input) throw new Error(`找不到 Bark 推送内容选项 ${mode}`);
  return input;
}

async function input(label: string, value: string) {
  const element = field(label);
  element.value = value;
  element.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();
}

function toggle(label: string, scope: ParentNode = document) {
  const element = scope.querySelector<HTMLButtonElement>(
    `button[aria-label="${label}"]`,
  );
  if (!element) throw new Error(`找不到开关 ${label}`);
  return element;
}

it('按用户和机器人提交修改的开关及地址参数，保留阈值精度并禁止重复保存', async () => {
  can.mockReturnValue(true);
  api.getTelegramUsersApi.mockResolvedValue(
    page([user, { ...user, id: 2, is_bot: true }]),
  );
  api.getUserNotificationSettingsApi.mockResolvedValue({
    ...notifications,
    subscriptions: [
      subscription,
      {
        ...subscription,
        id: 40,
        address: 'TPaused',
        address_enabled: false,
        resource_enabled: false,
      },
    ],
  });
  let finish!: () => void;
  api.updateUserNotificationSettingsApi.mockReturnValue(
    new Promise<void>((resolve) => {
      finish = resolve;
    }),
  );
  const { host, unmount } = await mountDirectory('/admin/telegram-users');
  try {
    await vi.waitFor(() =>
      expect(
        tableCells(host).filter((cell) => cell === '通知参数'),
      ).toHaveLength(1),
    );
    button('通知参数').click();
    await vi.waitFor(() =>
      expect(field('能量阈值').value).toBe('9007199254740993'),
    );
    expect(api.getUserNotificationSettingsApi).toHaveBeenCalledWith(
      user.id,
      bot.id,
      expect.any(AbortSignal),
    );
    // 旧服务器不会返回 bark_content，保留原先的通知类别和阈值功能。
    expect(document.body.textContent).not.toContain('Bark 私聊推送内容');
    expect(button('保存').disabled).toBe(true);
    expect(
      toggle(
        '资源监听',
        document.querySelector('section[aria-label="TPaused"]')!,
      ).disabled,
    ).toBe(true);
    expect(toggle('USDT 冻结预警与结果').getAttribute('aria-checked')).toBe(
      'false',
    );
    toggle('USDT 冻结预警与结果').click();
    toggle('仅提醒入账').click();
    toggle('转账监听').click();
    for (const value of ['0', '1.1234567', '9223372036854.775808']) {
      await input('TRX 阈值', value);
      expect(button('保存').disabled).toBe(true);
    }
    await input('TRX 阈值', '9223372036854.775807');
    await input('带宽阈值', '0');
    await input('能量阈值', '9223372036854775808');
    expect(button('保存').disabled).toBe(true);
    await input('能量阈值', '9223372036854775807');
    button('保存').click();
    button('保存').click();
    await nextTick();
    expect(field('TRX 阈值').disabled).toBe(true);
    expect(
      api.updateUserNotificationSettingsApi,
    ).toHaveBeenCalledExactlyOnceWith(user.id, bot.id, {
      revision: 'v1',
      switches: { usdt_freeze: true },
      subscriptions: [
        {
          id: subscription.id,
          bandwidth_threshold: '0',
          energy_threshold: '9223372036854775807',
          incoming_only: true,
          transfer_enabled: false,
          trx_threshold: '9223372036854.775807',
        },
      ],
    });
    finish();
    await vi.waitFor(() =>
      expect(document.querySelector('[role="dialog"]')).toBeNull(),
    );
  } finally {
    unmount();
  }
});

it('Bark 内容变更仅提交目标模式，遇到冲突保留草稿并可撤销重载后的待确认申请', async () => {
  can.mockReturnValue(true);
  api.getTelegramUsersApi.mockResolvedValue(page([user]));
  const saved = {
    ...notifications,
    subscriptions: [],
    bark_content: { mode: 'private', pending: null },
  };
  api.getUserNotificationSettingsApi
    .mockResolvedValueOnce(saved)
    .mockResolvedValueOnce({
      ...saved,
      revision: 'v2',
      bark_content: { mode: 'private', pending: 'summary' },
    });
  api.updateUserNotificationSettingsApi
    .mockRejectedValueOnce(new BotApiError(409, '已过期'))
    .mockResolvedValueOnce({ ...saved, revision: 'v3' });
  const { unmount } = await mountDirectory('/admin/telegram-users');
  try {
    (await vi.waitFor(() => button('通知参数'))).click();
    await vi.waitFor(() => expect(barkChoice('private').checked).toBe(true));
    expect(button('保存').disabled).toBe(true);
    expect(document.body.textContent).toContain('隐藏发送者及正文');
    barkChoice('full').click();
    await nextTick();
    expect(document.body.textContent).toContain('最多 1000 字');
    expect(document.body.textContent).toContain('疑似验证码仅提示时间');
    expect(document.body.textContent).toContain('需本人在 /bark 确认');
    button('保存').click();
    await vi.waitFor(() => expect(barkChoice('full').disabled).toBe(true));
    expect(barkChoice('full').checked).toBe(true);
    expect(
      api.updateUserNotificationSettingsApi,
    ).toHaveBeenCalledExactlyOnceWith(user.id, bot.id, {
      revision: 'v1',
      bark_content: 'full',
    });
    (await vi.waitFor(() => button('重新加载'))).click();
    await vi.waitFor(() => expect(barkChoice('summary').checked).toBe(true));
    expect(document.body.textContent).toContain('当前模式 · 隐私');
    expect(document.body.textContent).toContain('待本人确认 · 摘要');
    expect(button('保存').disabled).toBe(true);
    barkChoice('private').click();
    await nextTick();
    expect(document.body.textContent).toContain('撤销待确认的申请');
    button('保存').click();
    await vi.waitFor(() =>
      expect(document.querySelector('[role="dialog"]')).toBeNull(),
    );
    expect(api.updateUserNotificationSettingsApi).toHaveBeenLastCalledWith(
      user.id,
      bot.id,
      { revision: 'v2', bark_content: 'private' },
    );
  } finally {
    unmount();
  }
});

it('Bark 摘要可以和私聊总开关单独设置，扩大内容范围显示待本人确认', async () => {
  can.mockReturnValue(true);
  api.getTelegramUsersApi.mockResolvedValue(page([user]));
  api.getUserNotificationSettingsApi.mockResolvedValue({
    ...notifications,
    switches: { ...notifications.switches, private: false },
    bark_content: { mode: 'private', pending: null },
  });
  api.updateUserNotificationSettingsApi.mockResolvedValue({
    ...notifications,
    bark_content: { mode: 'private', pending: 'summary' },
  });
  const { unmount } = await mountDirectory('/admin/telegram-users');
  try {
    (await vi.waitFor(() => button('通知参数'))).click();
    (await vi.waitFor(() => barkChoice('summary'))).click();
    await nextTick();
    expect(document.body.textContent).toContain('发送者名称、时间和消息类型');
    expect(toggle('私聊第三方提醒').getAttribute('aria-checked')).toBe('false');
    button('保存').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('等待本人在 /bark 确认'),
    );
    expect(
      api.updateUserNotificationSettingsApi,
    ).toHaveBeenCalledExactlyOnceWith(user.id, bot.id, {
      revision: 'v1',
      bark_content: 'summary',
    });
  } finally {
    unmount();
  }
});

it.each(['bark', 'accounts'])(
  '关闭 %s 后不再提交被隐藏的推送内容草稿',
  async (module) => {
    can.mockReturnValue(true);
    const enabled = shallowRef(true);
    moduleEnabled.mockImplementation((key) => key !== module || enabled.value);
    api.getTelegramUsersApi.mockResolvedValue(page([user]));
    api.getUserNotificationSettingsApi.mockResolvedValue({
      ...notifications,
      bark_content: { mode: 'full', pending: null },
    });
    api.updateUserNotificationSettingsApi.mockResolvedValue(notifications);
    const { unmount } = await mountDirectory('/admin/telegram-users');
    try {
      (await vi.waitFor(() => button('通知参数'))).click();
      (await vi.waitFor(() => barkChoice('summary'))).click();
      await nextTick();
      expect(document.body.textContent).toContain('保存后立即');
      expect(button('保存').disabled).toBe(false);
      enabled.value = false;
      await nextTick();
      expect(document.body.textContent).not.toContain('Bark 私聊推送内容');
      expect(button('保存').disabled).toBe(true);
      toggle('私聊第三方提醒').click();
      await nextTick();
      button('保存').click();
      expect(
        api.updateUserNotificationSettingsApi,
      ).toHaveBeenCalledExactlyOnceWith(user.id, bot.id, {
        revision: 'v1',
        switches: { private: false },
      });
    } finally {
      unmount();
    }
  },
);

it('冲突时保留草稿，重新加载后可在无订阅时只修改通知类别', async () => {
  can.mockReturnValue(true);
  api.getTelegramUsersApi.mockResolvedValue(page([user]));
  api.getUserNotificationSettingsApi
    .mockResolvedValueOnce(notifications)
    .mockResolvedValueOnce({
      ...notifications,
      subscriptions: [],
      revision: 'v2',
    });
  api.updateUserNotificationSettingsApi.mockRejectedValueOnce(
    new BotApiError(409, '过期'),
  );
  const { unmount } = await mountDirectory('/admin/telegram-users');
  try {
    const open = await vi.waitFor(() => button('通知参数'));
    open.click();
    await vi.waitFor(() => expect(field('USDT 阈值').value).toBe('0.000001'));
    await input('USDT 阈值', '.5');
    button('保存').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('重新加载会替换当前草稿'),
    );
    expect(field('USDT 阈值').value).toBe('.5');
    expect(field('USDT 阈值').disabled).toBe(true);
    button('重新加载').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('尚未在此机器人订阅地址'),
    );
    toggle('私聊第三方提醒').click();
    await nextTick();
    button('保存').click();
    await vi.waitFor(() =>
      expect(api.updateUserNotificationSettingsApi).toHaveBeenLastCalledWith(
        user.id,
        bot.id,
        {
          revision: 'v2',
          switches: { private: false },
        },
      ),
    );
  } finally {
    unmount();
  }
});

it('切换机器人时丢弃上一用户的迟到回包，加载失败可重试，撤权后关闭弹窗', async () => {
  const allowed = shallowRef(true);
  can.mockImplementation(
    (key: string) => key === 'directory.read' || allowed.value,
  );
  api.getTelegramUsersApi
    .mockResolvedValueOnce(page([user]))
    .mockResolvedValue(
      page([{ ...user, bot: otherBot.id, bot_name: otherBot.name }]),
    );
  let finish!: (data: UserNotificationSettings) => void;
  api.getUserNotificationSettingsApi
    .mockReturnValueOnce(
      new Promise<UserNotificationSettings>((resolve) => {
        finish = resolve;
      }),
    )
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce({
      ...notifications,
      bark_content: null,
      subscriptions: [],
    });
  const { host, router, unmount } = await mountDirectory(
    '/admin/telegram-users',
  );
  try {
    const open = await vi.waitFor(() => button('通知参数'));
    open.click();
    await vi.waitFor(() =>
      expect(api.getUserNotificationSettingsApi).toHaveBeenCalledOnce(),
    );
    await router.replace('/admin/telegram-users?bot=202');
    await vi.waitFor(() => expect(tableCells(host)).toContain(otherBot.name));
    button('通知参数').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('通知参数加载失败'),
    );
    button('重新加载').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('尚未在此机器人订阅地址'),
    );
    finish({ ...notifications, bark_content: { mode: 'full', pending: null } });
    await nextTick();
    expect(document.body.textContent).not.toContain(subscription.address);
    expect(document.body.textContent).toContain('暂无可配置的设备');
    expect(document.querySelector('[aria-label="推送内容"]')).toBeNull();
    expect(api.getUserNotificationSettingsApi).toHaveBeenLastCalledWith(
      user.id,
      otherBot.id,
      expect.any(AbortSignal),
    );
    allowed.value = false;
    await vi.waitFor(() =>
      expect(document.querySelector('[role="dialog"]')).toBeNull(),
    );
    expect(host.textContent).not.toContain('通知参数');
  } finally {
    unmount();
  }
});
