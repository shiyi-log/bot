import type { RouteRecordRaw } from 'vue-router';

import { mergeRouteModules } from '@vben/utils';

import { coreRoutes, fallbackNotFoundRoute } from './core';

const routeModules = import.meta.glob(
  ['./modules/admin.ts', './modules/releases.ts'],
  { eager: true },
);

const accessRoutes: RouteRecordRaw[] = mergeRouteModules(routeModules);
const routes: RouteRecordRaw[] = [
  ...coreRoutes.map((route) =>
    route.name === 'Root'
      ? {
          ...route,
          children: [
            ...accessRoutes,
            {
              component: () => import('#/views/_core/fallback/forbidden.vue'),
              meta: { hideInMenu: true, title: '页面访问提示' },
              name: 'BackofficeForbidden',
              path: '/403',
            },
          ],
        }
      : route,
  ),
  fallbackNotFoundRoute,
];

export { accessRoutes, routes };
