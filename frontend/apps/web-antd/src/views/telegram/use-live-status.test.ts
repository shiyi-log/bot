import {
  createApp,
  defineComponent,
  h,
  KeepAlive,
  nextTick,
  shallowRef,
} from 'vue';

import { afterEach, expect, it, vi } from 'vitest';

import { useLiveStatus } from './use-live-status';

const user = shallowRef('first');
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    get session() {
      return { user: { id: user.value } };
    },
  }),
}));

let unmount: (() => void) | undefined;
afterEach(() => {
  unmount?.();
  unmount = undefined;
  user.value = 'first';
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it('每轮读取结束后再计时，隐藏、缓存或撤权后不保留状态也不再轮询', async () => {
  vi.useFakeTimers();
  const visibility = vi
    .spyOn(document, 'visibilityState', 'get')
    .mockReturnValue('visible');
  const allowed = shallowRef(true);
  const active = shallowRef(true);
  const reads = vi
    .fn<(signal: AbortSignal) => Promise<string>>()
    .mockResolvedValue('正常');
  const page = defineComponent({
    setup() {
      const value = useLiveStatus(() => allowed.value, reads);
      return () => h('div', value.value ?? '无状态');
    },
  });
  const host = document.createElement('div');
  const app = createApp(() =>
    h(KeepAlive, null, () => (active.value ? h(page) : null)),
  );
  app.mount(host);
  unmount = () => app.unmount();
  await vi.advanceTimersByTimeAsync(0);
  expect(reads).toHaveBeenCalledTimes(1);
  expect(host.textContent).toBe('正常');

  reads.mockRejectedValueOnce(new Error('不应传播原始异常'));
  await vi.advanceTimersByTimeAsync(5000);
  expect(reads).toHaveBeenCalledTimes(2);
  expect(host.textContent).toBe('无状态');
  visibility.mockReturnValue('hidden');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.advanceTimersByTimeAsync(20000);
  expect(reads).toHaveBeenCalledTimes(2);

  visibility.mockReturnValue('visible');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.advanceTimersByTimeAsync(0);
  expect(reads).toHaveBeenCalledTimes(3);
  active.value = false;
  await nextTick();
  await vi.advanceTimersByTimeAsync(20000);
  expect(reads).toHaveBeenCalledTimes(3);
  active.value = true;
  await nextTick();
  await vi.advanceTimersByTimeAsync(0);
  expect(reads).toHaveBeenCalledTimes(4);
  allowed.value = false;
  await vi.advanceTimersByTimeAsync(10000);
  expect(host.textContent).toBe('无状态');
  expect(reads).toHaveBeenCalledTimes(4);
});

it('主动刷新、切换管理员和卸载会中止旧查询，迟到结果不会覆盖新状态', async () => {
  vi.useFakeTimers();
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  const refresh = shallowRef(0);
  const pending: { resolve: (value: string) => void; signal: AbortSignal }[] =
    [];
  const host = document.createElement('div');
  const app = createApp({
    setup() {
      const status = useLiveStatus(
        () => true,
        (signal) =>
          new Promise<string>((resolve) => pending.push({ resolve, signal })),
        () => refresh.value,
      );
      return () => h('div', status.value ?? '');
    },
  });
  app.mount(host);
  unmount = () => app.unmount();
  await vi.advanceTimersByTimeAsync(10000);
  expect(pending).toHaveLength(1);
  refresh.value++;
  user.value = 'second';
  expect(pending).toHaveLength(3);
  expect(pending[0]?.signal.aborted).toBe(true);
  expect(pending[1]?.signal.aborted).toBe(true);
  pending[2]?.resolve('新状态');
  pending[1]?.resolve('管理员切换前');
  pending[0]?.resolve('刷新前');
  await vi.advanceTimersByTimeAsync(0);
  expect(host.textContent).toBe('新状态');
  await vi.advanceTimersByTimeAsync(5000);
  expect(pending).toHaveLength(4);
  unmount();
  unmount = undefined;
  expect(pending[3]?.signal.aborted).toBe(true);
  pending[3]?.resolve('已卸载');
  await vi.advanceTimersByTimeAsync(15000);
  expect(pending).toHaveLength(4);
});
