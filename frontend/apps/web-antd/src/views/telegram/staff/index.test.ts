import { createApp } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';

import { afterEach, expect, it, vi } from 'vitest';

import { click } from '../commerce/commerce-test-helpers';
import StaffPage from './index.vue';

const request = vi.hoisted(() => vi.fn());
const session = { local_access: true };
vi.mock('#/api/request', () => ({ requestClient: { instance: { request } } }));
vi.mock('#/store', () => ({
  useAuthStore: () => ({
    can: (key: string) => key === 'staff.manage',
    session,
  }),
}));

const command = 'uv run --locked python manage.py createsuperuser';
const employee = {
  id: 1,
  username: 'test-staff',
  is_active: true,
  is_superuser: false,
  roles: [],
};
const admin = {
  ...employee,
  id: 2,
  username: 'test-admin',
  is_superuser: true,
};
let unmount: () => void;

async function mount() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/admin/staff', component: StaffPage },
      { path: LOGIN_PATH, component: { render: () => null } },
    ],
  });
  await router.push('/admin/staff');
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(StaffPage).use(router);
  app.mount(host);
  unmount = () => app.unmount();
  return host;
}

afterEach(() => {
  unmount();
  document.body.replaceChildren();
  request.mockReset();
  session.local_access = true;
});

it(
  '本地已有普通员工但没有有效超管时展示初始化命令，新增员工只提供普通角色',
  { timeout: 15_000 },
  async () => {
    request.mockResolvedValueOnce({
      data: { has_active_superuser: false, results: [employee] },
    });
    const host = await mount();
    await vi.waitFor(() => expect(host.textContent).toContain(command));
    await click('新增员工');
    const selector = await vi.waitFor(() => {
      const el = document.querySelector('.ant-select-selector');
      if (!el) throw new Error('未显示角色选择框');
      return el;
    });
    selector.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    await vi.waitFor(() => {
      const options = [...document.querySelectorAll('.ant-select-item-option')];
      expect(options.map((item) => item.textContent?.trim())).toEqual([
        'Bot 只读',
        'Bot 运营',
        'Bot 商城审核',
      ]);
    });
  },
);

it('本地开发身份可编辑普通员工，但只能查看超级管理员，登录后跳转网络调用', async () => {
  request.mockResolvedValueOnce({
    data: { has_active_superuser: true, results: [admin, employee] },
  });
  const host = await mount();
  await vi.waitFor(() => expect(host.textContent).toContain(admin.username));
  const adminRow = host.querySelector(`tr[data-row-key="${admin.id}"]`);
  const staffRow = host.querySelector(`tr[data-row-key="${employee.id}"]`);
  expect(adminRow?.textContent).toContain('超级管理员');
  expect(adminRow?.textContent).not.toContain('未分配');
  expect(adminRow?.querySelector('button')).toBeNull();
  expect(staffRow?.textContent).toContain('未分配');
  expect(staffRow?.textContent).toMatch(/编\s*辑/u);
  expect(host.textContent).not.toContain(command);
  const login = host.querySelector('a');
  expect(login?.pathname).toBe(LOGIN_PATH);
  expect(new URLSearchParams(login?.search).get('redirect')).toBe(
    '/admin/settings?tab=network',
  );
});

it('具名超管可编辑超管，身份标识与普通角色可同时展示', async () => {
  session.local_access = false;
  request.mockResolvedValueOnce({
    data: {
      has_active_superuser: true,
      results: [{ ...admin, roles: ['Bot 运营'] }],
    },
  });
  const host = await mount();
  await vi.waitFor(() => expect(host.textContent).toContain(admin.username));
  expect(host.textContent).toContain('超级管理员');
  expect(host.textContent).toContain('Bot 运营');
  expect(host.textContent).toMatch(/编\s*辑/u);
  expect(host.querySelector('a')).toBeNull();
});

it('旧版接口未提供超管状态时不根据当前页误报', async () => {
  request.mockResolvedValueOnce({ data: { results: [employee] } });
  const host = await mount();
  await vi.waitFor(() => expect(host.textContent).toContain(employee.username));
  expect(host.textContent).not.toContain(command);
});

it('读取员工列表失败时不提示创建首个超管', async () => {
  request.mockRejectedValueOnce(new Error('offline'));
  const host = await mount();
  await vi.waitFor(() =>
    expect(host.textContent).toContain('无法读取员工列表'),
  );
  expect(host.textContent).not.toContain(command);
});
