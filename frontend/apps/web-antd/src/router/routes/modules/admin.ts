import type { RouteRecordRaw } from 'vue-router';

import {
  LayoutDashboard,
  Link2,
  Logs,
  MessageCircle,
  MessageSquareCode,
  MonitorSmartphone,
  Settings2,
  Users,
} from '@vben/icons';

const routes: RouteRecordRaw[] = [
  {
    name: 'BotOverview',
    path: '/admin/overview',
    component: () => import('#/views/telegram/overview/index.vue'),
    meta: {
      affixTab: true,
      icon: LayoutDashboard,
      order: 0,
      title: '运行总览',
    },
  },
  {
    meta: { icon: MessageSquareCode, order: 10, title: 'Telegram 管理' },
    name: 'TelegramBotConsole',
    path: '/admin',
    redirect: '/admin/overview',
    children: [
      {
        name: 'TelegramBots',
        path: 'telegram-bots',
        component: () => import('#/views/telegram/bots/index.vue'),
        meta: { icon: MessageSquareCode, title: '机器人管理' },
      },
      {
        name: 'TelegramAccounts',
        path: 'telegram-accounts',
        component: () => import('#/views/telegram/accounts/index.vue'),
        meta: { icon: MonitorSmartphone, title: 'Telegram 账号' },
      },
      {
        name: 'TelegramBotButtons',
        path: 'telegram-buttons',
        component: () => import('#/views/telegram/buttons/index.vue'),
        meta: { fullPathKey: false, icon: Link2, title: '按钮设置' },
      },
    ],
  },
  {
    name: 'TelegramDirectory',
    path: '/admin/telegram-directory',
    redirect: '/admin/telegram-users',
    meta: { icon: Users, order: 20, title: '用户与群组' },
    children: [
      {
        name: 'TelegramUsers',
        path: '/admin/telegram-users',
        component: () => import('#/views/telegram/users/index.vue'),
        meta: { icon: Users, title: '用户列表' },
      },
      {
        name: 'TelegramGroups',
        path: '/admin/telegram-groups',
        component: () => import('#/views/telegram/groups/index.vue'),
        meta: { icon: MessageCircle, title: '群组列表' },
      },
      {
        name: 'TelegramGroupMembers',
        path: '/admin/telegram-group-members',
        component: () => import('#/views/telegram/group-members/index.vue'),
        meta: { fullPathKey: false, icon: Users, title: '群组成员' },
      },
    ],
  },
  {
    name: 'TronAddresses',
    path: '/admin/tron-addresses',
    component: () => import('#/views/telegram/tron-addresses/index.vue'),
    meta: {
      fullPathKey: false,
      icon: LayoutDashboard,
      order: 30,
      title: 'TRON 地址监控',
    },
  },
  {
    name: 'TelegramBotSettings',
    path: '/admin/settings',
    component: () => import('#/views/telegram/settings/index.vue'),
    meta: { icon: Settings2, order: 40, title: '运行设置' },
  },
  {
    name: 'OperationLogs',
    path: '/admin/logs',
    component: () => import('#/views/telegram/operation-logs/index.vue'),
    meta: { icon: Logs, order: 45, title: '日志管理' },
  },
];

export default routes;
