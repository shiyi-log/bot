<script lang="ts" setup>
import { computed, onBeforeUnmount, onMounted, watch } from 'vue';
import { useRouter } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';
import { useWatermark } from '@vben/hooks';
import { BasicLayout, LockScreen, UserDropdown } from '@vben/layouts';
import { preferences } from '@vben/preferences';
import { useAccessStore, useUserStore } from '@vben/stores';

import { message } from 'ant-design-vue';

import { isEmbeddedReleaseConsole } from '#/router/access';
import { useAuthStore } from '#/store';

const userStore = useUserStore();
const authStore = useAuthStore();
const accessStore = useAccessStore();
const router = useRouter();
const { destroyWatermark, updateWatermark } = useWatermark();

const menus = computed(() => []);
const AUTO_LOCK_IDLE_MS = 60 * 60 * 1000;

let autoLockTimer: null | number = null;

function clearAutoLockTimer() {
  if (autoLockTimer !== null) {
    window.clearTimeout(autoLockTimer);
    autoLockTimer = null;
  }
}

function triggerAutoLock() {
  if (accessStore.isLockScreen || accessStore.loginExpired) {
    return;
  }
  const password = accessStore.lockScreenPassword;
  if (!password) {
    return;
  }
  accessStore.lockScreen(password);
}

function resetAutoLockTimer() {
  clearAutoLockTimer();
  if (accessStore.isLockScreen || accessStore.loginExpired) {
    return;
  }
  autoLockTimer = window.setTimeout(() => {
    triggerAutoLock();
  }, AUTO_LOCK_IDLE_MS);
}

function handleUserActivity() {
  resetAutoLockTimer();
}

const autoLockEvents: Array<keyof WindowEventMap> = [
  'click',
  'keydown',
  'mousemove',
  'mousedown',
  'scroll',
  'touchstart',
];

const avatar = computed(() => {
  return userStore.userInfo?.avatar ?? preferences.app.defaultAvatar;
});

async function handleLogout() {
  if (authStore.logoutLoading) return;
  try {
    await authStore.logout();
    await router.replace(authStore.canEnter ? '/admin/overview' : LOGIN_PATH);
  } catch {
    message.error('退出登录失败，请重试。');
  }
}

watch(
  () => ({
    enable: preferences.app.watermark,
    content: preferences.app.watermarkContent,
  }),
  async ({ enable, content }) => {
    if (enable) {
      await updateWatermark({
        content:
          content ||
          `${userStore.userInfo?.username} - ${userStore.userInfo?.realName}`,
      });
    } else {
      destroyWatermark();
    }
  },
  {
    immediate: true,
  },
);

watch(
  () => [
    accessStore.isLockScreen,
    accessStore.loginExpired,
    accessStore.lockScreenPassword,
  ],
  () => {
    resetAutoLockTimer();
  },
  { immediate: true },
);

onMounted(() => {
  for (const eventName of autoLockEvents) {
    window.addEventListener(eventName, handleUserActivity, { passive: true });
  }
  resetAutoLockTimer();
});

onBeforeUnmount(() => {
  clearAutoLockTimer();
  for (const eventName of autoLockEvents) {
    window.removeEventListener(eventName, handleUserActivity);
  }
});
</script>

<template>
  <BasicLayout
    class="bot-layout"
    @clear-preferences-and-logout="handleLogout"
    @click-logo="
      router.push({
        name: isEmbeddedReleaseConsole ? 'BotReleases' : 'BotOverview',
      })
    "
  >
    <template #logo-text>
      <span class="bot-brand">Bot 控制台</span>
    </template>
    <template #user-dropdown>
      <UserDropdown
        v-if="authStore.session?.authenticated"
        :avatar
        :menus
        :text="userStore.userInfo?.realName"
        @logout="handleLogout"
      />
      <span v-else-if="authStore.session?.local_access" class="px-3 text-sm">
        本地开发
      </span>
    </template>
    <template #lock-screen>
      <LockScreen :avatar @to-login="handleLogout" />
    </template>
  </BasicLayout>
</template>

<style scoped>
.bot-brand {
  overflow: hidden;
  text-overflow: ellipsis;
  font-size: 1.025rem;
  font-weight: 720;
  color: var(--bot-ink);
  letter-spacing: -0.025em;
  white-space: nowrap;
}
</style>
