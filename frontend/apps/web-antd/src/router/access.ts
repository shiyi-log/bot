import type { RouteMeta, Router, RouteRecordRaw } from 'vue-router';

import { generateMenus } from '@vben/utils';

export const isEmbeddedReleaseConsole =
  import.meta.env.BASE_URL === '/version-management/';

export function hasRouteAccess(
  meta: RouteMeta | undefined,
  capabilities: readonly string[],
  disabled: readonly string[],
) {
  const key = meta?.moduleKey;
  if (typeof key === 'string' && disabled.includes(key)) return false;
  if (!meta?.authority) return true;
  if (meta.requireAllAuthorities === true)
    return meta.authority.every((code) => capabilities.includes(code));
  return meta.authority.some((code) => {
    if (!capabilities.includes(code)) return false;
    // 订单中心至少要有一种已开启且当前用户可读的订单来源。
    if (key !== 'order_center') return true;
    return !disabled.includes(
      code === 'commerce.recharges' ? 'recharge' : 'orders',
    );
  });
}

function accessibleRoutes(
  routes: RouteRecordRaw[],
  capabilities: readonly string[],
  disabled: readonly string[],
): RouteRecordRaw[] {
  return routes.flatMap<RouteRecordRaw>((route) => {
    if (!hasRouteAccess(route.meta, capabilities, disabled)) return [];
    if (!route.children) return [route];
    const children = accessibleRoutes(route.children, capabilities, disabled);
    return children.length === 0 ? [] : [{ ...route, children }];
  });
}

export function createAccessMenus(
  routes: RouteRecordRaw[],
  router: Router,
  capabilities: readonly string[],
  disabled: readonly string[] = [],
) {
  return generateMenus(
    accessibleRoutes(routes, capabilities, disabled),
    router,
  );
}

export function loginDestination(redirect: unknown) {
  return typeof redirect === 'string' &&
    redirect.startsWith('/admin/') &&
    !redirect.includes('\\')
    ? redirect
    : '/admin/overview';
}
