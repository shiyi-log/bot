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
      if (isActive && state === 'visible') {
        resume();
      } else {
        pause();
        cancelRefresh();
      }
    },
    { flush: 'sync' },
  );

  onMounted(activate);
  onActivated(activate);
  onDeactivated(deactivate);
  onBeforeUnmount(deactivate);
}
