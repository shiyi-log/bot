import {
  createApp,
  defineComponent,
  h,
  KeepAlive,
  nextTick,
  shallowRef,
} from 'vue';

import { afterEach, expect, it, vi } from 'vitest';

import { useLatestList } from '../use-latest-list';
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
  let resuming: ReturnType<typeof useBotListAutoRefresh> | undefined;
  const page = defineComponent({
    setup() {
      resuming = useBotListAutoRefresh(refresh, cancelRefresh);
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
    expect(refresh).toHaveBeenCalledTimes(2);
    expect(resuming?.value).toBe(true);
    await nextTick();
    expect(resuming?.value).toBe(false);
    vi.advanceTimersByTime(10_000);
    expect(refresh).toHaveBeenCalledTimes(3);

    activePage.value = false;
    await nextTick();
    vi.advanceTimersByTime(20_000);
    expect(cancelRefresh).toHaveBeenCalledTimes(2);
    expect(refresh).toHaveBeenCalledTimes(3);

    activePage.value = true;
    await nextTick();
    expect(refresh).toHaveBeenCalledTimes(4);
    vi.advanceTimersByTime(10_000);
    expect(refresh).toHaveBeenCalledTimes(5);
  } finally {
    app.unmount();
  }

  vi.advanceTimersByTime(20_000);
  expect(cancelRefresh).toHaveBeenCalledTimes(3);
  expect(refresh).toHaveBeenCalledTimes(5);
});

it('后台读取失败标记旧状态，取消刷新不误报，再次成功时解除标记', async () => {
  const page = { count: 1, next: null, previous: null, results: ['第一版'] };
  const query = vi.fn(async () => page);
  const list = useLatestList(query, {
    reportRefreshErrors: true,
    retainOnError: true,
  });
  await list.load();
  query.mockRejectedValueOnce(new Error('cancelled'));
  const pending = list.refresh();
  list.cancelRefresh();
  await pending;
  expect(list.failure.value).toBeUndefined();
  const cause = new Error('unavailable');
  query.mockRejectedValueOnce(cause);
  await list.refresh();
  expect(list.failure.value).toEqual({ cause });
  expect(list.items.value).toEqual(['第一版']);
  query.mockResolvedValueOnce({ ...page, results: ['第二版'] });
  await list.refresh();
  expect(list.failure.value).toBeUndefined();
  expect(list.items.value).toEqual(['第二版']);
  const other = useLatestList(query);
  query.mockRejectedValueOnce(cause);
  await other.refresh();
  expect(other.failure.value).toBeUndefined();
});
