import type { LightsailCatalog, LightsailScope } from '#/api/lightsail';

import { createApp, h, nextTick, shallowRef } from 'vue';

import { afterEach, expect, it, vi } from 'vitest';

import {
  button,
  choose,
  click,
  input,
} from '../commerce/commerce-test-helpers';
import CreateInstanceModal from './create-instance-modal.vue';
import { pendingResponse } from './pending-response';

const request = vi.hoisted(() => vi.fn());
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));

const account = {
  access_key_hint: '****',
  enabled: true,
  id: 4,
  name: '演示账号',
  region: 'us-east-1',
  updated_at: '',
  version: 8,
};
const bundle = {
  cpu: 2,
  disk_gb: 40,
  id: 'small',
  platforms: ['LINUX_UNIX'],
  power: 100,
  price: 7,
  ram_gb: 1,
  transfer_gb: 2048,
};
const catalog: LightsailCatalog = {
  blueprints: [
    {
      id: 'linux',
      min_power: 100,
      name: 'Linux',
      platform: 'LINUX_UNIX',
      version: '1',
    },
    {
      id: 'windows',
      min_power: 100,
      name: 'Windows',
      platform: 'WINDOWS',
      version: '2',
    },
  ],
  bundles: [
    bundle,
    { ...bundle, id: 'tiny', price: 5, power: 99 },
    { ...bundle, id: 'windows', price: 12, platforms: ['WINDOWS'] },
  ],
  zones: ['us-east-1a', 'us-east-1b'],
};
const submitted = vi.fn();
const uncertain = vi.fn();
let unmount: () => void;

function mountModal() {
  const scope = shallowRef<LightsailScope>({ account, region: 'us-east-1' });
  const app = createApp(() =>
    h(CreateInstanceModal, {
      onSubmitted: submitted,
      onUncertain: uncertain,
      scope: scope.value,
    }),
  );
  app.mount(document.createElement('div'));
  unmount = () => app.unmount();
  return scope;
}

afterEach(() => {
  unmount();
  vi.resetAllMocks();
  document.body.replaceChildren();
});

async function configure() {
  request.mockResolvedValueOnce({ data: catalog });
  mountModal();
  await vi.waitFor(() => expect(button('核对配置与费用')).toBeDefined());
  await input('实例名称', 'web-01');
  await choose('可用区', 'us-east-1b');
  await choose('镜像', 'Linux · 1 · linux');
  await choose('双栈套餐', '7 美元/月 · 2 vCPU · 1 GB 内存 · 40 GB 磁盘');
}

async function confirmCost() {
  await click('核对配置与费用');
  expect(button('确认创建')?.disabled).toBe(true);
  document.querySelector<HTMLInputElement>('input[type=checkbox]')!.click();
  await nextTick();
  expect(button('确认创建')?.disabled).toBe(false);
}

it(
  '仅展示平台、配置匹配的套餐，切换镜像时原选择失效',
  { timeout: 15_000 },
  async () => {
    await configure();
    expect(document.body.textContent).not.toMatch(/(?:5|12) 美元\/月/u);
    await input('实例名称', 'web-');
    expect(button('核对配置与费用')?.disabled).toBe(true);
    await input('实例名称', 'web-02');
    expect(button('核对配置与费用')?.disabled).toBe(false);
    await choose('镜像', 'Windows · 2 · windows');
    expect(button('核对配置与费用')?.disabled).toBe(true);
    await choose('双栈套餐', '12 美元/月 · 2 vCPU · 1 GB 内存 · 40 GB 磁盘');
    expect(button('核对配置与费用')?.disabled).toBe(false);
    expect(request).toHaveBeenCalledTimes(1);
  },
);

it(
  '确认费用前不提交，连续确认只按当前账号、区域、价格提交一次',
  { timeout: 15_000 },
  async () => {
    await configure();
    await confirmCost();
    const dialog = document.querySelector('[role=dialog]')!.textContent;
    for (const part of [
      '演示账号',
      'web-01',
      'us-east-1b',
      '7 美元/月',
      '停机仍会收费',
    ]) {
      expect(dialog).toContain(part);
    }
    expect(request).toHaveBeenCalledTimes(1);
    const pending = pendingResponse();
    request.mockReturnValueOnce(pending.promise);
    button('确认创建')!.click();
    button('确认创建')!.click();
    await nextTick();
    expect(request).toHaveBeenCalledTimes(2);
    expect(request.mock.calls[1]![0]).toMatchObject({
      url: '/lightsail/accounts/4/instances/',
      method: 'POST',
      data: {
        blueprint_id: 'linux',
        bundle_id: 'small',
        confirm: true,
        name: 'web-01',
        price: 7,
        region: 'us-east-1',
        request_id: expect.stringMatching(/^[\da-f-]{36}$/u),
        version: 8,
        zone: 'us-east-1b',
      },
    });
    const result = { operation_id: 'example', status: 'Started' };
    pending.resolve({ data: result });
    await vi.waitFor(() => expect(submitted).toHaveBeenCalledWith(result));
  },
);

it(
  '切换区域后忽略旧目录，空目录只允许重新读取',
  { timeout: 15_000 },
  async () => {
    const pending = pendingResponse();
    request
      .mockReturnValueOnce(pending.promise)
      .mockResolvedValueOnce({ data: { ...catalog, zones: [] } })
      .mockResolvedValueOnce({ data: { ...catalog, zones: ['us-east-2a'] } });
    const scope = mountModal();
    scope.value = { account, region: 'us-east-2' };
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('缺少可用区'),
    );
    expect(request.mock.calls[0]![0].signal.aborted).toBe(true);
    pending.resolve({ data: catalog });
    await click('重新加载');
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('us-east-2a'),
    );
    expect(document.body.textContent).not.toContain('us-east-1a');
  },
);

it(
  '写入结果未知时提示人工核对并避免自动重试',
  { timeout: 15_000 },
  async () => {
    await configure();
    await confirmCost();
    request.mockRejectedValueOnce(new Error('timeout'));
    await click('确认创建');
    await vi.waitFor(() =>
      expect(uncertain).toHaveBeenCalledWith(
        expect.stringContaining('刷新实例列表'),
      ),
    );
    button('确认创建')?.click();
    expect(request).toHaveBeenCalledTimes(2);
    expect(submitted).not.toHaveBeenCalled();
  },
);

it(
  '账号或价格冲突时停止使用旧目录，重新读取后需要再次确认',
  { timeout: 15_000 },
  async () => {
    await configure();
    await confirmCost();
    request.mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 409, data: { detail: '套餐价格已变化' } },
    });
    await click('确认创建');
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('套餐价格已变化'),
    );
    expect(button('确认创建')).toBeUndefined();
    request.mockResolvedValueOnce({ data: catalog });
    await click('重新加载');
    await vi.waitFor(() =>
      expect(button('核对配置与费用')?.disabled).toBe(true),
    );
    expect(uncertain).not.toHaveBeenCalled();
    expect(submitted).not.toHaveBeenCalled();
  },
);
