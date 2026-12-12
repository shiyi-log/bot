import type { Router, RouteRecordRaw } from 'vue-router';

import { generateMenus } from '@vben/utils';

export const isEmbeddedReleaseConsole =
  import.meta.env.BASE_URL === '/version-management/';

export function hasRouteAuthority(
  authority: readonly string[] | undefined,
  capabilities: readonly string[],
) {
  return !authority || authority.some((code) => capabilities.includes(code));
}

function accessibleRoutes(
  routes: RouteRecordRaw[],
  capabilities: readonly string[],
): RouteRecordRaw[] {
  return routes.flatMap<RouteRecordRaw>((route) => {
    if (!hasRouteAuthority(route.meta?.authority, capabilities)) return [];
    if (!route.children) return [route];
    const children = accessibleRoutes(route.children, capabilities);
    return children.length === 0 ? [] : [{ ...route, children }];
  });
}

export function createAccessMenus(
  routes: RouteRecordRaw[],
  router: Router,
  capabilities: readonly string[],
) {
  return generateMenus(accessibleRoutes(routes, capabilities), router);
}

export function loginDestination(redirect: unknown) {
  return typeof redirect === 'string' &&
    redirect.startsWith('/admin/') &&
    !redirect.includes('\\')
    ? redirect
    : '/admin/overview';
}
