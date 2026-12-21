import type { CommerceProduct } from '#/api/commerce-products';

import { createApp, nextTick, shallowRef } from 'vue';

import { afterEach, assert, expect, it, vi } from 'vitest';

import { button, choose, click, input } from './commerce-test-helpers';
import Products from './products.vue';

const request = vi.hoisted(() => vi.fn());
const permissions = shallowRef<string[]>([]);
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: (code: string) => permissions.value.includes(code),
    session: { user: { id: '6' } },
  }),
}));

const path = '/commerce/products/';
const product: CommerceProduct = {
  bot: 42,
  bot_name: '测试商城',
  cdk_enabled: false,
  telegram_bot_id: '9007199254740993',
  currency: 'USDT',
  description: '购买后自动开通',
  enabled: true,
  id: 7,
  name: '月度会员',
  position: 8,
  price: '9223372036854.775807',
  row: 2,
  sort_order: 0,
  stock: null,
  subscription_days: 30,
  version: 'version-A',
};
const hidden = { ...product, enabled: false, version: 'version-B' };
const page = <T>(results: T[], count = results.length) => ({
  data: { count, next: null, previous: null, results },
});
const rows = () =>
  document.querySelector('[aria-label="商品列表"] tbody')?.textContent;
const grants = ['commerce.products.manage', 'commerce.recharges'];
let unmount: () => void;

function mountPage(capabilities = grants) {
  permissions.value = capabilities;
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(Products);
  app.mount(host);
  unmount = () => app.unmount();
}

async function openRemovalConfirmation() {
  await click('下架');
  return vi.waitFor(() => {
    const confirm = button('确认下架');
    assert(confirm);
    expect(document.querySelector('.ant-popconfirm')?.textContent).toContain(
      product.name,
    );
    return confirm;
  });
}

afterEach(() => {
  unmount();
  document.body.replaceChildren();
  request.mockReset();
});

it('按接口顺序展示商品行号、列号，忽略旧排序值', async () => {
  const ordinary = {
    ...product,
    id: 8,
    name: '普通商品',
    position: 3,
    sort_order: 100,
    subscription_days: 0,
  };
  request.mockResolvedValue(page([ordinary, product]));
  mountPage();
  await vi.waitFor(() => expect(rows()).toContain(product.name));
  const table = document.querySelector('[aria-label="商品列表"]');
  const header = table?.querySelector('thead')?.textContent;
  expect(header).toMatch(/行号\s*列号/u);
  expect(header).not.toContain('排序');
  const items = table?.querySelectorAll('tbody tr');
  expect(items?.[0]?.textContent).toMatch(/普通商品.*行号\s*2\s*列号\s*3/u);
  expect(items?.[1]?.textContent).toMatch(/月度会员.*行号\s*2\s*列号\s*8/u);
});

it('仅有充值权限时不请求商品，撤权后旧确认按钮不能提交', async () => {
  request.mockResolvedValue(page([product]));
  mountPage(['commerce.recharges']);
  expect(request).not.toHaveBeenCalled();
  expect(button('添加商品')).toBeUndefined();
  permissions.value = grants;
  const confirm = await openRemovalConfirmation();
  permissions.value = ['commerce.recharges'];
  confirm.click();
  await nextTick();
  expect(request).toHaveBeenCalledTimes(1);
  expect(button('编辑')).toBeUndefined();
  expect(rows()).toBeUndefined();
});

it('每页 50 条，按机器人、类型、状态及关键词筛选，重置后忽略迟到结果', async () => {
  request.mockImplementation(({ url }) =>
    url === '/commerce/recharge-bots/'
      ? page([{ id: product.bot, name: product.bot_name }])
      : page([hidden], 51),
  );
  mountPage();
  await vi.waitFor(() => expect(rows()).toContain(product.name));
  expect(rows()).toContain(product.price);
  expect(rows()).toMatch(/30\s*天/u);
  expect(rows()).toContain('不限');
  expect(rows()).toContain('已下架');
  const second = document.querySelector<HTMLElement>('.ant-pagination-item-2');
  assert(second);
  second.click();
  await vi.waitFor(() =>
    expect(request.mock.lastCall?.[0].params).toEqual({
      page: 2,
      page_size: 50,
    }),
  );
  await choose('筛选机器人', '测试商城 · #42');
  await choose('商品类型', '订阅套餐');
  await choose('商品状态', '已下架');
  await input('搜索商品', '  会员  ');
  const stale =
    Promise.withResolvers<ReturnType<typeof page<CommerceProduct>>>();
  request.mockReturnValueOnce(stale.promise).mockResolvedValueOnce(page([]));
  await click('搜索');
  expect(request.mock.lastCall?.[0]).toMatchObject({
    url: path,
    params: {
      page: 1,
      page_size: 50,
      bot: 42,
      kind: 'subscription',
      enabled: false,
      search: '会员',
    },
  });
  await click('重置');
  expect(request.mock.lastCall?.[0].params).toEqual({ page: 1, page_size: 50 });
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('暂无商品'),
  );
  stale.resolve(page([hidden], 51));
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(document.body.textContent).toContain('暂无商品');
  expect(document.querySelector('.ant-pagination-item-2')).toBeNull();
});

it('列表错误可重试，筛选无匹配时显示空结果', async () => {
  request.mockRejectedValueOnce(new Error()).mockResolvedValue(page([]));
  mountPage();
  await click('重试');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('暂无商品'),
  );
  await choose('商品类型', '普通商品');
  expect(request.mock.lastCall?.[0].params.kind).toBe('ordinary');
  await vi.waitFor(() =>
    expect(document.body.textContent).toContain('未找到符合条件的商品'),
  );
});

it('双击确认下架仅提交一次，绑定原机器人和版本，成功后刷新', async () => {
  const write = Promise.withResolvers<{ data: CommerceProduct }>();
  request
    .mockResolvedValueOnce(page([product]))
    .mockReturnValueOnce(write.promise)
    .mockResolvedValueOnce(page([hidden]));
  mountPage();
  const confirm = await openRemovalConfirmation();
  confirm.click();
  confirm.click();
  await nextTick();
  expect(request).toHaveBeenCalledTimes(2);
  expect(request.mock.lastCall?.[0]).toMatchObject({
    method: 'PATCH',
    url: `${path}${product.id}/`,
  });
  expect(request.mock.lastCall?.[0].data).toEqual({
    bot: product.bot,
    enabled: false,
    version: product.version,
  });
  write.resolve({ data: hidden });
  await vi.waitFor(() => expect(rows()).toContain('已下架'));
  expect(request).toHaveBeenCalledTimes(3);
  expect(request.mock.lastCall?.[0].url).toBe(path);
});

it('上架响应中断后重查列表，按服务端状态显示，避免重发', async () => {
  request
    .mockResolvedValueOnce(page([hidden]))
    .mockRejectedValueOnce(new Error('网络中断'))
    .mockResolvedValueOnce(page([product]));
  mountPage();
  await click('上架');
  await click('确认上架');
  await vi.waitFor(() => expect(rows()).toContain('已上架'));
  expect(document.body.textContent).toContain('未能确认上下架结果');
  const writes = request.mock.calls.filter(([item]) => item.method === 'PATCH');
  expect(writes).toHaveLength(1);
  expect(writes[0]?.[0].data).toEqual({
    bot: hidden.bot,
    enabled: true,
    version: hidden.version,
  });
});

it('下架末页最后一件商品后页码失效，保留上架筛选回到首页', async () => {
  const first = {
    ...product,
    id: 8,
    name: '普通商品示例',
    stock: 0,
    subscription_days: 0,
  };
  request
    .mockResolvedValueOnce(page([]))
    .mockResolvedValueOnce(page([first], 51))
    .mockResolvedValueOnce(page([product], 51))
    .mockResolvedValueOnce({ data: hidden })
    .mockRejectedValueOnce({ isAxiosError: true, response: { status: 404 } })
    .mockResolvedValueOnce(page([first], 50));
  mountPage();
  await choose('商品状态', '已上架');
  await vi.waitFor(() => expect(rows()).toContain(first.name));
  const second = document.querySelector<HTMLElement>('.ant-pagination-item-2');
  assert(second);
  second.click();
  await vi.waitFor(() => expect(rows()).toContain(product.name));
  await click('下架');
  await click('确认下架');
  await vi.waitFor(() => expect(rows()).toContain(first.name));
  expect(request.mock.calls.slice(-2).map(([item]) => item.params)).toEqual([
    { enabled: true, page: 2, page_size: 50 },
    { enabled: true, page: 1, page_size: 50 },
  ]);
  expect(rows()).toMatch(/库存\s*0/u);
  expect(document.querySelector('.ant-pagination-item-2')).toBeNull();
});
