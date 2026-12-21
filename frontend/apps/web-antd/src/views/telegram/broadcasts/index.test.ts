import { createApp, nextTick, shallowRef } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { afterEach, expect, it, vi } from 'vitest';

import { createAccessMenus } from '#/router/access';
import { accessRoutes, routes } from '#/router/routes';

import { button, click } from '../commerce/commerce-test-helpers';
import BroadcastPage from './index.vue';

const request = vi.hoisted(() => vi.fn());
const allowed = shallowRef(true);
const canViewNetwork = shallowRef(false);
const network = vi.hoisted(() => vi.fn());
vi.mock('#/api/network-control', () => ({ getNetworkControlsApi: network }));
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/locales', () => ({ $t: (key: string) => key }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: (key: string) =>
      allowed.value &&
      (key === 'broadcasts.manage' ||
        (key === 'settings.manage' && canViewNetwork.value)),
    moduleEnabled: (key: string) => ['broadcasts', 'settings'].includes(key),
    session: { user: { id: '7' } },
  }),
}));

const path = '/admin/broadcasts';
const bot = {
  id: 101,
  name: '测试机器人',
  credential_configured: true,
  enabled: true,
  telegram_id: '9007199254740993',
};
const draft = { bot: bot.id, text: '第一行\n🌿 <b>纯文本</b>' };
const preview = {
  ...draft,
  bot_name: bot.name,
  telegram_bot_id: bot.telegram_id,
  confirmation: '同一份预览',
  total: 7,
};
const job = {
  ...draft,
  bot_name: bot.name,
  telegram_bot_id: bot.telegram_id,
  request_id: 'job1',
  total: 7,
  sent: 1,
  pending: 6,
  failed: 0,
  unknown: 0,
  cancelled: 0,
  sending: 0,
  created_at: '2026-12-17T12:30:00Z',
};
const page = (results: unknown[] = []) => ({
  data: { count: results.length, next: null, previous: null, results },
});
let dispose: (() => void) | undefined;

async function mount(id = '101') {
  // 页面单独挂载，只让内存路由维护查询参数，避免同时加载整套后台布局。
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path, name: 'TelegramBroadcasts', component: BroadcastPage },
      { path: '/admin/settings', component: { template: '<div />' } },
    ],
  });
  await router.push({ path, query: { bot: id } });
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(BroadcastPage).use(router);
  app.mount(host);
  dispose = () => app.unmount();
  return router;
}

function editor() {
  return document.querySelector<HTMLTextAreaElement>('#broadcast-text');
}

async function edit(value: string) {
  const area = await vi.waitFor(() => {
    const field = editor();
    if (!field) throw new Error('消息编辑器暂不可用');
    return field;
  });
  area.value = value;
  area.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();
}

afterEach(() => {
  dispose?.();
  dispose = undefined;
  allowed.value = true;
  canViewNetwork.value = false;
  network.mockReset();
  request.mockReset();
  document.body.replaceChildren();
});

it('菜单、直达和页面读取都按权限及开关限制', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes });
  const menus = (keys: string[], modules: string[] = []) =>
    createAccessMenus(accessRoutes, router, keys, modules).flatMap(
      (item) => item.children?.map((child) => child.path) ?? [],
    );
  expect(menus(['bots.read'])).not.toContain(path);
  expect(menus(['broadcasts.manage'])).toContain(path);
  expect(menus(['broadcasts.manage'], ['broadcasts'])).not.toContain(path);
  expect(router.resolve(path).meta).toMatchObject({
    moduleKey: 'broadcasts',
    authority: ['broadcasts.manage'],
  });
  allowed.value = false;
  await mount();
  expect(request).not.toHaveBeenCalled();
  expect(editor()).toBeNull();
});

it('精确选择第 101 台机器人，超时重试保留确认凭证，成功后刷新并取消剩余发送', async () => {
  const cancelled = {
    ...job,
    cancelled_at: '2026-12-17T12:31:00Z',
    cancelled: 6,
    pending: 0,
  };
  request
    .mockResolvedValueOnce({ data: bot })
    .mockResolvedValueOnce(page())
    .mockResolvedValueOnce({ data: preview })
    .mockRejectedValueOnce(new Error('连接中断'))
    .mockResolvedValueOnce({ data: job })
    .mockResolvedValueOnce(page([job]))
    .mockResolvedValueOnce({ data: cancelled })
    .mockResolvedValueOnce(page([cancelled]));
  await mount();
  await edit(' ');
  expect(button('预览群发')?.disabled).toBe(true);
  await edit('😀'.repeat(2048));
  expect(document.body.textContent).toContain('4096 / 4096');
  expect(button('预览群发')?.disabled).toBe(false);
  await edit('😀'.repeat(4096));
  expect(document.body.textContent).toContain('8192 / 4096');
  expect(button('预览群发')?.disabled).toBe(true);
  await edit(draft.text);
  expect(request.mock.calls[0]?.[0].url).toBe('/bots/101/');
  expect(request.mock.calls[1]?.[0].params.bot).toBe(101);
  await click('预览群发');
  await vi.waitFor(() =>
    expect(document.querySelector('.ant-modal')?.textContent).toContain(
      '7 位私聊用户',
    ),
  );
  expect(document.querySelector('.preview')?.textContent).toBe(draft.text);
  expect(document.querySelector('.preview b')).toBeNull();
  expect(request).toHaveBeenCalledTimes(3);
  expect(request.mock.calls[2]?.[0]).toMatchObject({
    url: '/broadcasts/preview/',
    data: draft,
  });
  await click('确认发送');
  await click('重试原请求');
  await vi.waitFor(() => expect(editor()?.value).toBe(''));
  for (const index of [3, 4]) {
    expect(request.mock.calls[index]?.[0]).toMatchObject({
      url: '/broadcasts/',
      method: 'POST',
      data: { ...draft, confirmation: preview.confirmation },
    });
  }
  await click('取消剩余');
  await click('确认取消');
  await vi.waitFor(() => expect(button('取消剩余')).toBeUndefined());
  expect(request.mock.calls[6]?.[0]).toMatchObject({
    url: '/broadcasts/job1/cancel/',
    method: 'POST',
    data: { bot: 101 },
  });
  expect(document.querySelector('tbody')?.textContent).toContain('已取消');
});

it('投递任务未就绪时保留正文和取消入口，恢复后允许重新预览', async () => {
  canViewNetwork.value = true;
  network.mockResolvedValue({ broadcast_ready: false });
  request
    .mockResolvedValueOnce({ data: bot })
    .mockResolvedValueOnce(page([job]));
  await mount();
  await edit(draft.text);
  await vi.waitFor(() => expect(button('预览群发')?.disabled).toBe(true));
  expect(button('取消剩余')).toBeDefined();
  expect(document.body.textContent).toContain('消息投递未就绪');
  expect(
    document.querySelector('a[href="/admin/settings?tab=network"]'),
  ).not.toBeNull();
  expect(request).toHaveBeenCalledTimes(2);
  network.mockResolvedValue({ broadcast_ready: true });
  await click('刷新运行状态');
  await vi.waitFor(() => expect(button('预览群发')?.disabled).toBe(false));
  expect(editor()?.value).toBe(draft.text);
});

it('修改正文后忽略迟到的预览，零人和名单变化均保留草稿', async () => {
  let resolve!: (response: unknown) => void;
  request
    .mockResolvedValueOnce({ data: bot })
    .mockResolvedValueOnce(page())
    .mockReturnValueOnce(
      new Promise((accept) => {
        resolve = accept;
      }),
    )
    .mockResolvedValueOnce({
      data: { ...preview, total: 0, confirmation: null },
    })
    .mockResolvedValueOnce({ data: preview })
    .mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 409, data: { detail: '名单已变化，请重新预览。' } },
    });
  await mount();
  await edit('原草稿');
  await click('预览群发');
  await edit(draft.text);
  resolve({ data: { ...preview, text: '原草稿' } });
  await nextTick();
  expect(button('确认发送')).toBeUndefined();
  await click('预览群发');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('暂无可确认的私聊用户'),
  );
  await click('预览群发');
  await click('确认发送');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('名单已变化'),
  );
  expect(editor()?.value).toBe(draft.text);
});

it('切换机器人后旧响应不能覆盖新选择，无效链接不能回落到其他机器人', async () => {
  let resolve!: (response: unknown) => void;
  request
    .mockReturnValueOnce(
      new Promise((accept) => {
        resolve = accept;
      }),
    )
    .mockResolvedValueOnce({
      data: { ...bot, id: 4, name: '目标机器人', enabled: false },
    })
    .mockResolvedValueOnce(page());
  const router = await mount();
  await router.replace({ path, query: { bot: '4' } });
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('请先启用机器人'),
  );
  resolve({ data: bot });
  await nextTick();
  expect(editor()).toBeNull();
  expect(request.mock.calls[2]?.[0].params.bot).toBe(4);
  await router.replace({ path, query: { bot: 'bad' } });
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('机器人不存在'),
  );
  expect(request).toHaveBeenCalledTimes(3);
});

it('历史读取失败可单独刷新，撤销权限会清空草稿和列表', async () => {
  request
    .mockResolvedValueOnce({ data: bot })
    .mockRejectedValueOnce(new Error('原始请求信息'))
    .mockResolvedValueOnce(page([job]));
  await mount();
  await edit('未提交草稿');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('无法获取发送记录'),
  );
  await click('刷新记录');
  await vi.waitFor(() =>
    expect(document.querySelector('tbody')?.textContent).toContain('发送中'),
  );
  expect(editor()?.value).toBe('未提交草稿');
  allowed.value = false;
  await nextTick();
  expect(editor()).toBeNull();
  expect(document.body.textContent).not.toContain(job.text);
});
