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
  SessionModulesUnavailableError,
} from '#/api/backoffice-session';

export const useAuthStore = defineStore('auth', () => {
  const accessStore = useAccessStore();
  const userStore = useUserStore();
  const session = shallowRef<BackofficeSession | null>(null);
  const loginLoading = shallowRef(false);
  const logoutLoading = shallowRef(false);
  const sessionError = shallowRef('');
  const resumeRevision = shallowRef(0);
  const canEnter = computed(() =>
    Boolean(session.value?.authenticated || session.value?.local_access),
  );
  const capabilities = computed(() => session.value?.capabilities ?? []);
  const disabledModules = computed(() => session.value?.disabled_modules ?? []);
  let sessionRequest: Promise<BackofficeSession | null> | undefined;
  let sessionRevision = 0;
  let moduleRevision = 0;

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

  function moduleEnabled(key: string) {
    return canEnter.value && !disabledModules.value.includes(key);
  }

  function setDisabledModules(keys: string[]) {
    if (!session.value) return;
    moduleRevision += 1;
    session.value = { ...session.value, disabled_modules: keys };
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
    const modulesAtStart = moduleRevision;
    sessionRequest = getBackofficeSession()
      .then((value) => {
        if (revision === sessionRevision) {
          // 开关写入后的旧响应仍要执行角色撤销和会话过期检查。
          sessionError.value = '';
          if (
            modulesAtStart !== moduleRevision &&
            value.user?.id === session.value?.user?.id &&
            (value.authenticated || value.local_access)
          ) {
            value.disabled_modules = disabledModules.value;
          }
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
    const revision = sessionRevision;
    const priorToken = session.value.authenticated && session.value.csrf_token;
    logoutLoading.value = true;
    try {
      let csrfToken: string | undefined;
      try {
        csrfToken = (await refreshSession())?.csrf_token;
      } catch (error) {
        // 模块快照故障已清空本地权限，仅让服务端校验本次退出前的令牌。
        if (
          !(error instanceof SessionModulesUnavailableError) ||
          revision !== sessionRevision ||
          !priorToken
        ) {
          throw error;
        }
        csrfToken = priorToken;
      }
      if (!csrfToken) throw new Error('无法读取后台会话，请重试。');
      sessionRevision += 1;
      // 页面恢复时的并发刷新等待注销结果，避免用注销前的快照重新授予权限。
      sessionRequest = logoutBackoffice(csrfToken).finally(() => {
        sessionRequest = undefined;
      });
      const value = await sessionRequest;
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
    disabledModules,
    loginLoading,
    logout,
    logoutLoading,
    moduleEnabled,
    refreshSession,
    resumeRevision,
    session,
    sessionError,
    setDisabledModules,
  };
});
