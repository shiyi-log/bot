import { computed, onActivated, onDeactivated, shallowRef, watch } from 'vue';

import { useDocumentVisibility } from '@vueuse/core';

import { useAuthStore } from '#/store';

// 业务页仅读取当前状态。未开始查询与查询失败分别用 undefined 和 null 表示。
export function useLiveStatus<T>(
  allowed: () => boolean,
  load: (signal: AbortSignal) => Promise<T>,
  refresh: () => number = () => 0,
) {
  const active = shallowRef(true);
  const auth = useAuthStore();
  const result = shallowRef<null | T>();
  const visibility = useDocumentVisibility();
  const enabled = computed(
    () => active.value && visibility.value === 'visible' && allowed(),
  );

  onActivated(() => {
    active.value = true;
  });
  onDeactivated(() => {
    active.value = false;
  });

  watch(
    [enabled, () => auth.session?.user?.id, refresh],
    ([canRead], _, cleanup) => {
      result.value = undefined;
      if (!canRead) return;

      const controller = new AbortController();
      const { signal } = controller;
      let timer: ReturnType<typeof setTimeout>;
      cleanup(() => {
        controller.abort();
        clearTimeout(timer);
      });
      async function read() {
        try {
          const next = await load(signal);
          if (!signal.aborted) result.value = next;
        } catch {
          if (!signal.aborted) result.value = null;
        } finally {
          if (!signal.aborted) timer = setTimeout(read, 5000);
        }
      }
      void read();
    },
    { immediate: true, flush: 'sync' },
  );
  return result;
}
