import type { RouteLocationNormalized, Router } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';
import { preferences } from '@vben/preferences';
import { isAxiosError } from '@vben/request';
import { useAccessStore } from '@vben/stores';
import { startProgress, stopProgress } from '@vben/utils';

import { requestClient } from '#/api/request';
import { accessRoutes } from '#/router/routes';
import { useAuthStore } from '#/store';

import {
  createAccessMenus,
  hasRouteAuthority,
  isEmbeddedReleaseConsole,
  loginDestination,
} from './access';

function setupCommonGuard(router: Router) {
  const loadedPaths = new Set<string>();
  router.beforeEach((to) => {
    to.meta.loaded = loadedPaths.has(to.path);
    if (!to.meta.loaded && preferences.transition.progress) startProgress();
  });
  router.afterEach((to) => {
    loadedPaths.add(to.path);
    if (preferences.transition.progress) stopProgress();
  });
}

function loginRoute(to: RouteLocationNormalized) {
  return { path: LOGIN_PATH, query: { redirect: to.fullPath }, replace: true };
}

function canVisit(
  route: RouteLocationNormalized,
  capabilities: readonly string[],
) {
  return route.matched.every((record) =>
    hasRouteAuthority(record.meta.authority, capabilities),
  );
}

function updateMenus(router: Router) {
  const auth = useAuthStore();
  const access = useAccessStore();
  access.setAccessMenus(
    auth.canEnter
      ? createAccessMenus(accessRoutes, router, auth.capabilities)
      : [],
  );
}

function setupAccessGuard(router: Router) {
  if (isEmbeddedReleaseConsole) {
    router.beforeEach((to) => {
      if (to.name !== 'BotReleases')
        return { name: 'BotReleases', replace: true };
    });
    return;
  }

  router.beforeEach(async (to) => {
    const auth = useAuthStore();
    if (!auth.session && !auth.sessionError) {
      await auth.refreshSession().catch(() => null);
    }
    updateMenus(router);

    if (to.path === LOGIN_PATH) {
      if (auth.canEnter) return loginDestination(to.query.redirect);
      return;
    }
    if (!auth.canEnter) return loginRoute(to);
    if (!canVisit(to, auth.capabilities)) {
      return { name: 'BackofficeForbidden', replace: true };
    }
  });

  let refreshing = false;
  async function recheckAccess() {
    if (refreshing) return;
    refreshing = true;
    try {
      const auth = useAuthStore();
      const session = await auth.refreshSession().catch(() => null);
      updateMenus(router);
      const current = router.currentRoute.value;
      if (current.path === LOGIN_PATH) return;
      if (!session || !auth.canEnter) {
        await router.replace(loginRoute(current));
      } else if (!canVisit(current, auth.capabilities)) {
        await router.replace({ name: 'BackofficeForbidden' });
      }
    } finally {
      refreshing = false;
    }
  }

  requestClient.addResponseInterceptor({
    rejected: (error: unknown) => {
      if (
        isAxiosError(error) &&
        [401, 403].includes(error.response?.status ?? 0)
      ) {
        void recheckAccess().catch(() => undefined);
      }
      return Promise.reject(error);
    },
  });
}

export function createRouterGuard(router: Router) {
  setupCommonGuard(router);
  setupAccessGuard(router);
}
