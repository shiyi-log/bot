import { beforeEach, expect, it, vi } from 'vitest';

import { getRuntimeStatusApi, telegramStatusConflict } from './runtime-status';

const request = vi.hoisted(() => vi.fn());
vi.mock('./bot-api-error', () => ({ requestBotApi: request }));

const worker = (key: string) => ({
  key,
  detail: '任务正常',
  heartbeat_at: '2026-12-20T12:00:00Z',
  label: key,
  state: 'running',
});

function snapshot() {
  return {
    active_recharges: 0,
    broadcast_ready: true,
    pending_messages: 2,
    recharge_ready: true,
    services: ['telegram', 'tron'].map((key) => ({
      key,
      detail: '运行中',
      label: key,
      state: 'running',
      workers: [],
    })),
    workers: [
      'run_bot',
      'process_private_messages',
      'scan_tron_blocks',
      'recharge',
    ].map(worker),
  };
}

beforeEach(() => {
  request.mockReset();
});

it('只读任务接口分别核对投递与充值，缺少核验心跳不会宣称可开单', async () => {
  const data = snapshot();
  data.workers.pop();
  request.mockResolvedValueOnce(data);
  const status = await getRuntimeStatusApi();
  expect(request).toHaveBeenCalledExactlyOnceWith('/runtime-status/', {
    signal: undefined,
    timeout: 10_000,
  });
  expect(status.broadcast_ready).toBe(true);
  expect(status.recharge_ready).toBeNull();
});

it.each(['missing', 'duplicate', 'invalid', 'stopped'])(
  '投递心跳 %s 时重新核对汇总状态',
  async (condition) => {
    const data = snapshot();
    const key = 'process_private_messages';
    if (condition === 'missing')
      data.workers = data.workers.filter((row) => row.key !== key);
    if (condition === 'duplicate') data.workers.push(worker(key));
    if (condition === 'invalid') data.workers[1]!.heartbeat_at = 'invalid';
    if (condition === 'stopped') data.workers[1]!.state = 'stopped';
    request.mockResolvedValueOnce(data);
    const status = await getRuntimeStatusApi();
    expect(status.broadcast_ready).toBeNull();
    expect(telegramStatusConflict(status, status.services[0]!)).toBe(true);
    expect(status.recharge_ready).toBe(true);
  },
);

it('轮询错误不阻断健康投递，投递任务自身异常时不能沿用旧的就绪状态', async () => {
  const data = snapshot();
  data.services[0]!.state = 'error';
  data.workers[0]!.state = 'error';
  request.mockResolvedValueOnce(data);
  expect((await getRuntimeStatusApi()).broadcast_ready).toBe(true);
  data.workers[1]!.state = 'error';
  request.mockResolvedValueOnce(data);
  expect((await getRuntimeStatusApi()).broadcast_ready).toBeNull();
});

it('投递队列按业务条件暂停时，轮询仍可单独运行', async () => {
  const data = snapshot();
  data.broadcast_ready = false;
  Object.assign(data.workers[1]!, {
    required: false,
    state: 'stopped',
    heartbeat_at: null,
  });
  request.mockResolvedValueOnce(data);
  const status = await getRuntimeStatusApi();
  expect(telegramStatusConflict(status, status.services[0]!)).toBe(false);
});

it('重复服务、不完整报表和错误统计均不得用于操作判断', async () => {
  for (const data of [
    { ...snapshot(), pending_messages: -1 },
    { ...snapshot(), services: [null] },
    {
      ...snapshot(),
      services: [...snapshot().services, ...snapshot().services],
    },
    { ...snapshot(), workers: undefined },
  ]) {
    request.mockResolvedValueOnce(data);
    await expect(getRuntimeStatusApi()).rejects.toThrow('运行状态响应不完整');
  }
});
