import type {
  BackofficeCredentials,
  BackofficeSession,
} from '#/api/backoffice-session';

import { computed, shallowRef } from 'vue';

import { useAccessStore, useUserStore } from '@vben/stores';

import { defineStore } from 'pinia';

import {
  getBackofficeSession,
  loginBackoffice,
  logoutBackoffice,
} from '#/api/backoffice-session';

export const useAuthStore = defineStore('auth', () => {
  const accessStore = useAccessStore();
  const userStore = useUserStore();
  const session = shallowRef<BackofficeSession | null>(null);
  const loginLoading = shallowRef(false);
  const logoutLoading = shallowRef(false);
  const sessionError = shallowRef('');
  const canEnter = computed(() =>
    Boolean(session.value?.authenticated || session.value?.local_access),
  );
  const capabilities = computed(() => session.value?.capabilities ?? []);
  let sessionRequest: Promise<BackofficeSession | null> | undefined;
  let sessionRevision = 0;

  if (accessStore.accessToken || accessStore.refreshToken) {
    accessStore.unlockScreen();
  }
  accessStore.setAccessToken(null);
  accessStore.setRefreshToken(null);
  accessStore.setAccessCodes([]);
  userStore.setUserInfo(null);

  function can(capability: string) {
    return canEnter.value && capabilities.value.includes(capability);
  }

  function applySession(value: BackofficeSession | null) {
    session.value = value;
    accessStore.setLoginExpired(false);
    accessStore.setAccessCodes(canEnter.value ? capabilities.value : []);
    const user = value?.authenticated ? value.user : null;
    userStore.setUserInfo(
      user
        ? {
            avatar: '',
            realName: user.name || user.username,
            roles: capabilities.value,
            userId: user.id,
            username: user.username,
          }
        : null,
    );
    if (!canEnter.value) accessStore.unlockScreen();
  }

  function refreshSession() {
    if (sessionRequest) return sessionRequest;
    const revision = sessionRevision;
    sessionRequest = getBackofficeSession()
      .then((value) => {
        if (revision === sessionRevision) {
          sessionError.value = '';
          applySession(value);
        }
        return session.value;
      })
      .catch((error: unknown) => {
        if (revision === sessionRevision) {
          sessionError.value = '无法读取后台会话，请重试。';
          applySession(null);
        }
        throw error;
      })
      .finally(() => {
        sessionRequest = undefined;
      });
    return sessionRequest;
  }

  async function authLogin(credentials: BackofficeCredentials) {
    if (loginLoading.value || logoutLoading.value) return;
    loginLoading.value = true;
    try {
      const current = session.value ?? (await refreshSession());
      if (!current) throw new Error('无法读取后台会话，请重试。');
      sessionRevision += 1;
      const value = await loginBackoffice(credentials, current.csrf_token);
      if (!value.authenticated) throw new Error('登录失败，请重试。');
      sessionRevision += 1;
      sessionError.value = '';
      applySession(value);
    } finally {
      loginLoading.value = false;
    }
  }

  async function logout() {
    if (loginLoading.value || logoutLoading.value || !session.value) return;
    logoutLoading.value = true;
    try {
      const current = await refreshSession();
      if (!current) throw new Error('无法读取后台会话，请重试。');
      sessionRevision += 1;
      const value = await logoutBackoffice(current.csrf_token);
      sessionRevision += 1;
      applySession(value);
      sessionError.value = '';
    } finally {
      logoutLoading.value = false;
    }
  }

  return {
    authLogin,
    can,
    canEnter,
    capabilities,
    loginLoading,
    logout,
    logoutLoading,
    refreshSession,
    session,
    sessionError,
  };
});
