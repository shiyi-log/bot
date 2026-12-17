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
  hasRouteAccess,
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
  auth: ReturnType<typeof useAuthStore>,
) {
  return route.matched.every((record) =>
    hasRouteAccess(record.meta, auth.capabilities, auth.disabledModules),
  );
}

export function updateMenus(router: Router) {
  const auth = useAuthStore();
  const access = useAccessStore();
  access.setAccessMenus(
    auth.canEnter
      ? createAccessMenus(
          accessRoutes,
          router,
          auth.capabilities,
          auth.disabledModules,
        )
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
      // 本机免登录身份仍可通过登录页切换为具名管理员。
      if (auth.session?.authenticated)
        return loginDestination(to.query.redirect);
      return;
    }
    if (!auth.canEnter) return loginRoute(to);
    if (!canVisit(to, auth)) {
      if (to.name === 'BotOverview' && !auth.moduleEnabled('dashboard')) {
        const [first] = useAccessStore().accessMenus;
        if (first)
          return {
            path: first.children?.[0]?.path ?? first.path,
            replace: true,
          };
      }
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
      } else if (!canVisit(current, auth)) {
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
