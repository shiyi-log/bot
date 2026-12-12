import type {
  TelegramGroup,
  TelegramGroupMember,
  TelegramUser,
} from '#/api/telegram-directory';

import { createApp, h } from 'vue';
import { createMemoryHistory, createRouter, RouterView } from 'vue-router';
import { afterEach, expect, it, vi } from 'vitest';

import GroupMembers from './group-members/index.vue';
import Groups from './groups/index.vue';
import Users from './users/index.vue';

const api = vi.hoisted(() => ({
  getTelegramGroupApi: vi.fn(),
  getTelegramGroupMembersApi: vi.fn(),
  getTelegramGroupsApi: vi.fn(),
  getTelegramUsersApi: vi.fn(),
}));

vi.mock('#/api/telegram-bots', () => ({
  getTelegramBotApi: vi.fn(),
  getTelegramBotsApi: vi.fn(),
}));
vi.mock('#/api/telegram-directory', () => api);

const largeUserId = '9007199254740993';
const largeGroupId = '-9007199254740993';
const membersPath = '/admin/telegram-group-members';
const group: TelegramGroup = {
  first_seen_at: null,
  group_type: 'supergroup',
  id: 101,
  is_active: true,
  last_seen_at: null,
  member_count: 1,
  message_count: 1,
  telegram_id: largeGroupId,
  title: '',
  username: '',
};

afterEach(() => vi.resetAllMocks());

function page<T>(results: T[]) {
  return { count: results.length, next: null, previous: null, results };
}

async function mountDirectory(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { component: Users, path: '/admin/telegram-users' },
      { component: Groups, path: '/admin/telegram-groups' },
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

it(
  '同时逐字显示数字用户 ID 与超出 JavaScript 安全范围的字符串用户 ID',
  { timeout: 30_000 },
  async () => {
    const user: TelegramUser = {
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
          expect.arrayContaining(['42', largeUserId]),
        ),
      );
    } finally {
      unmount();
    }
  },
);

it(
  '原样显示负群组 ID，并用本地群组主键深链加载成员',
  { timeout: 45_000 },
  async () => {
    const member: TelegramGroupMember = {
      bot: 1,
      bot_name: '测试机器人',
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
        `${membersPath}?group=101`,
      );
      expect(api.getTelegramGroupApi).toHaveBeenCalledWith(101);
      expect(api.getTelegramGroupMembersApi).toHaveBeenCalledWith(
        expect.objectContaining({ group: 101 }),
      );
    } finally {
      unmount();
    }
  },
);
