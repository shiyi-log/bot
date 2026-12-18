import type { RouteRecordRaw } from 'vue-router';

import { PackageSearch } from '@vben/icons';

const routes: RouteRecordRaw[] = [
  {
    name: 'BotReleases',
    path: '/admin/releases',
    component: () => import('#/views/telegram/releases/index.vue'),
    meta: {
      authority: ['deployment.manage'],
      icon: PackageSearch,
      moduleKey: 'releases',
      order: 50,
      title: '版本管理',
    },
  },
];

export default routes;
