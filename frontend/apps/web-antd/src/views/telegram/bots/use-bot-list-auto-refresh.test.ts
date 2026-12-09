import { afterEach, expect, it, vi } from 'vitest';
import {
  createApp,
  defineComponent,
  h,
  KeepAlive,
  nextTick,
  shallowRef,
} from 'vue';

import { useBotListAutoRefresh } from './use-bot-list-auto-refresh';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it('refreshes on one interval and pauses when hidden, cached, or unmounted', async () => {
  vi.useFakeTimers();
  const visibility = vi
    .spyOn(document, 'visibilityState', 'get')
    .mockReturnValue('visible');
  const refresh = vi.fn().mockResolvedValue(undefined);
  const cancelRefresh = vi.fn();
  const activePage = shallowRef(true);
  const page = defineComponent({
    setup() {
      useBotListAutoRefresh(refresh, cancelRefresh);
      return () => h('div');
    },
  });
  const app = createApp(() =>
    h(KeepAlive, null, () => (activePage.value ? h(page) : null)),
  );
  app.mount(document.createElement('div'));

  try {
    expect(refresh).not.toHaveBeenCalled();
    vi.advanceTimersByTime(10_000);
    expect(refresh).toHaveBeenCalledTimes(1);

    visibility.mockReturnValue('hidden');
    document.dispatchEvent(new Event('visibilitychange'));
    vi.advanceTimersByTime(20_000);
    expect(cancelRefresh).toHaveBeenCalledTimes(1);
    expect(refresh).toHaveBeenCalledTimes(1);

    visibility.mockReturnValue('visible');
    document.dispatchEvent(new Event('visibilitychange'));
    vi.advanceTimersByTime(10_000);
    expect(refresh).toHaveBeenCalledTimes(2);

    activePage.value = false;
    await nextTick();
    vi.advanceTimersByTime(20_000);
    expect(cancelRefresh).toHaveBeenCalledTimes(2);
    expect(refresh).toHaveBeenCalledTimes(2);

    activePage.value = true;
    await nextTick();
    vi.advanceTimersByTime(10_000);
    expect(refresh).toHaveBeenCalledTimes(3);
  } finally {
    app.unmount();
  }

  vi.advanceTimersByTime(20_000);
  expect(cancelRefresh).toHaveBeenCalledTimes(3);
  expect(refresh).toHaveBeenCalledTimes(3);
});
