import {
  onActivated,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  shallowRef,
  watch,
} from 'vue';

import { useDocumentVisibility, useIntervalFn } from '@vueuse/core';

const REFRESH_INTERVAL_MS = 10_000;

export function useBotListAutoRefresh(
  refresh: () => Promise<void>,
  cancelRefresh: () => void,
) {
  const active = shallowRef(false);
  const resuming = shallowRef(false);
  let revision = 0;
  const visibility = useDocumentVisibility();
  const { pause, resume } = useIntervalFn(refresh, REFRESH_INTERVAL_MS, {
    immediate: false,
  });

  function activate() {
    active.value = true;
  }

  function deactivate() {
    active.value = false;
  }

  watch(
    [active, visibility],
    ([isActive, state]) => {
      const current = ++revision;
      if (isActive && state === 'visible') {
        // 首次挂载由页面加载。重新激活时先核对状态，避免展示缓存中的旧心跳。
        if (resuming.value) {
          void refresh().finally(() => {
            if (revision === current) resuming.value = false;
          });
        }
        resume();
      } else {
        pause();
        cancelRefresh();
        resuming.value = true;
      }
    },
    { flush: 'sync' },
  );

  onMounted(activate);
  onActivated(activate);
  onDeactivated(deactivate);
  onBeforeUnmount(deactivate);
  return resuming;
}
