import { createApp, nextTick } from 'vue';

import { afterEach, describe, expect, it, vi } from 'vitest';

import RuntimeConnections from './runtime-connections.vue';

const connectionPath = '/api/runtime-connections/';
const statusPath = connectionPath + '?include_managed=1';
const mysqlLabel = 'MySQL 连接地址';
const redisLabel = 'TRON Redis 连接地址';
const unset = { configured: false, editable: true, source: 'default' };
const stored = { configured: true, editable: true, source: 'settings' };
const databaseOptions = {
  port: 3306,
  username_configured: true,
  password_configured: true,
};
const redisOptions = { ...databaseOptions, port: 6380, db: 2, tls: true };
const editable = {
  database: { ...stored, status: 'connected', options: databaseOptions },
  redis: { ...stored, status: 'disconnected', options: redisOptions },
  restart_required: false,
  csrf_token: 'initial',
};
const firstVersion = 'a'.repeat(32);
const secondVersion = 'b'.repeat(32);

function versioned(pending = false) {
  const checked_at = '2026-12-22T03:04:05Z';
  const lifecycle = {
    saved_version: firstVersion,
    effective_version: firstVersion,
    effective_at: '2026-12-22T03:00:00Z',
    next_start_version: firstVersion,
    pending_restart: false,
    fallback_used: false,
    fallback_source: null,
    check_reason: null,
  };
  return {
    ...editable,
    database: { ...editable.database, checked_at },
    redis: { ...editable.redis, checked_at },
    revision: pending ? secondVersion : firstVersion,
    restart_required: pending,
    lifecycle: {
      database: {
        ...lifecycle,
        pending_restart: pending,
        next_start_version: pending ? secondVersion : firstVersion,
        saved_version: pending ? secondVersion : firstVersion,
      },
      redis: {
        ...lifecycle,
        check_reason: 'redis_check_failed',
        saved_version: null,
        fallback_used: true,
        fallback_source: 'environment',
      },
    },
  };
}

const verifiedSave = {
  state: 'saved',
  verified: true,
  before_revision: firstVersion,
};
let unmount: (() => void) | undefined;

afterEach(() => {
  unmount?.();
  unmount = undefined;
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

function mountSettings() {
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(RuntimeConnections);
  app.mount(host);
  unmount = () => app.unmount();
}

function jsonResponse(value: Record<string, unknown>, status = 200) {
  return Response.json(value, { status });
}

function input(label: string) {
  const element = document.querySelector<HTMLInputElement>(
    `input[aria-label="${label}"]`,
  );
  if (!element) throw new Error(`找不到输入框 ${label}`);
  return element;
}

function button(label: string) {
  const element = [
    ...document.querySelectorAll<HTMLButtonElement>('button'),
  ].find((item) => item.textContent?.replaceAll(/\s+/gu, '') === label);
  if (!element) throw new Error(`找不到按钮 ${label}`);
  return element;
}

async function type(label: string, value: string) {
  const element = input(label);
  element.value = value;
  element.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();
}

describe('运行设置的数据库连接', () => {
  it('保存绑定版本，显示当前、待重启和备用来源，可按项撤销待应用改动', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(versioned()))
      .mockResolvedValueOnce(
        jsonResponse({ ...versioned(true), save_result: verifiedSave }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          ...versioned(),
          save_result: { ...verifiedSave, before_revision: secondVersion },
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();
    await vi.waitFor(() => expect(input('MySQL 数据库名')).toBeDefined());
    expect(document.body.textContent).toContain('redis_check_failed');
    expect(document.body.textContent).toContain('链上充值核验和提醒投递');
    expect(document.body.textContent).toContain('密码已设置');
    expect(document.body.textContent).toContain('REDIS_URL');
    await type('MySQL 数据库名', 'new_db');
    button('保存连接设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('待重启'),
    );
    expect(document.body.textContent).toContain('当前版本 ' + firstVersion);
    expect(document.body.textContent).toContain('本进程载入时间');
    expect(document.body.textContent).toContain('保存版本 ' + secondVersion);
    expect(document.body.textContent).toContain('下次启动 ' + secondVersion);
    expect(document.body.textContent).toContain('待启地址尚未验证');
    expect(JSON.parse(String(fetcher.mock.calls[1]?.[1]?.body))).toEqual({
      database: { name: 'new_db' },
      expected_revision: firstVersion,
    });
    button('撤销MySQL待重启更改').click();
    await nextTick();
    expect(fetcher).toHaveBeenCalledTimes(2);
    button('确认撤销MySQL').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('已撤销'),
    );
    expect(JSON.parse(String(fetcher.mock.calls[2]?.[1]?.body))).toEqual({
      restore_startup: ['database'],
      expected_revision: secondVersion,
    });
    expect(document.body.textContent).not.toContain('待重启');
  });

  it.each([
    'missing',
    'mismatch',
    'unverified',
    'conflict',
    'unknown',
    'wrong-target',
    'unchanged-target',
  ])('拒绝不可靠回执 %s，刷新前禁止重提', async (kind) => {
    const invalid = {
      ...versioned(true),
      save_result:
        kind === 'missing'
          ? undefined
          : {
              ...verifiedSave,
              before_revision:
                kind === 'mismatch' ? secondVersion : firstVersion,
              verified: kind !== 'unverified',
            },
    };
    if (kind === 'wrong-target')
      Object.assign(invalid.lifecycle.redis, { saved_version: secondVersion });
    if (kind === 'unchanged-target')
      Object.assign(invalid, versioned(), { revision: secondVersion });
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(versioned()));
    if (kind === 'unknown')
      fetcher.mockRejectedValueOnce(new Error('synthetic-secret'));
    else if (kind === 'conflict')
      fetcher.mockResolvedValueOnce(
        jsonResponse({ code: 'runtime_connections_conflict' }, 409),
      );
    else fetcher.mockResolvedValueOnce(jsonResponse(invalid));
    fetcher.mockResolvedValueOnce(jsonResponse(versioned(true)));
    vi.stubGlobal('fetch', fetcher);
    mountSettings();
    await vi.waitFor(() => expect(input('MySQL 数据库名')).toBeDefined());
    await type('MySQL 密码', 'synthetic-secret');
    button('保存连接设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('请先刷新核对配置'),
    );
    expect(document.body.textContent).not.toContain('已保存');
    expect(document.body.textContent).not.toContain('synthetic-secret');
    expect(input('MySQL 密码').value).toBe('');
    await type('MySQL 数据库名', 'another');
    expect(button('保存连接设置').disabled).toBe(true);
    button('刷新连接状态').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('待重启'),
    );
    expect(input('MySQL 数据库名').value).toBe('');
    expect(fetcher).toHaveBeenCalledTimes(3);
  });

  it.each([
    ['runtime_connections_storage_failed', 503, '核对文件格式和权限'],
    ['runtime_connections_read_only', 409, '联系部署者核对启动配置'],
  ] as const)(
    '按原因码给出处理路径并锁住重试 %s',
    async (code, status, action) => {
      const fetcher = vi
        .fn<typeof fetch>()
        .mockResolvedValueOnce(jsonResponse(versioned()))
        .mockResolvedValueOnce(
          jsonResponse({ code, detail: 'synthetic-secret' }, status),
        );
      vi.stubGlobal('fetch', fetcher);
      mountSettings();
      await vi.waitFor(() => expect(input('MySQL 密码')).toBeDefined());
      await type('MySQL 密码', 'synthetic-secret');
      button('保存连接设置').click();
      await vi.waitFor(() =>
        expect(document.body.textContent).toContain(action),
      );
      expect(document.body.textContent).toContain(code);
      expect(document.body.textContent).not.toContain('synthetic-secret');
      expect(input('MySQL 密码').value).toBe('');
      expect(button('保存连接设置').disabled).toBe(true);
      expect(button('刷新连接状态').disabled).toBe(false);
    },
  );

  it('刷新发现版本变化即丢弃过期草稿，不向新目标沿用原密码', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(versioned()))
      .mockResolvedValueOnce(jsonResponse(versioned(true)));
    vi.stubGlobal('fetch', fetcher);
    mountSettings();
    await vi.waitFor(() => expect(input('MySQL 密码')).toBeDefined());
    await type('MySQL 密码', 'synthetic-secret');
    button('刷新连接状态').click();
    await vi.waitFor(() => expect(document.body.textContent).toContain('草稿'));
    expect(input('MySQL 密码').value).toBe('');
    expect(button('保存连接设置').disabled).toBe(true);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('拒绝不符合版本格式的敏感文本和重启状态矛盾的响应', async () => {
    const invalid = versioned();
    invalid.lifecycle.database.effective_version = 'synthetic-secret';
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(invalid))
      .mockResolvedValueOnce(
        jsonResponse({ ...versioned(), restart_required: true }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('无法加载'),
    );
    expect(document.body.innerHTML).not.toContain('synthetic-secret');
    button('重试').click();
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('无法加载'),
    );
    expect(document.querySelector('input')).toBeNull();
  });

  it('首次配置 MySQL 后仍显示当前进程正在使用的 SQLite', async () => {
    const database = {
      ...unset,
      engine: 'sqlite',
      status: 'connected',
      options: {
        ...databaseOptions,
        username_configured: false,
        password_configured: false,
      },
    };
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse({ ...editable, database }))
      .mockResolvedValueOnce(
        jsonResponse({
          ...editable,
          restart_required: true,
          database: { ...editable.database, engine: 'sqlite' },
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();
    await vi.waitFor(() => expect(input('MySQL 主机')).toBeDefined());
    await type('MySQL 主机', 'db.example.test');
    await type('MySQL 用户名', 'fixture-user');
    await type('MySQL 数据库名', 'fixture-name');
    await type('MySQL 密码', 'fixture-password');
    button('保存连接设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('重启服务后生效'),
    );
    expect(JSON.parse(String(fetcher.mock.calls[1]?.[1]?.body))).toEqual({
      database: {
        host: 'db.example.test',
        username: 'fixture-user',
        name: 'fixture-name',
        password: 'fixture-password',
      },
    });
    expect(
      document.querySelector('[aria-live="polite"]')?.textContent,
    ).toContain('SQLite 数据库');
    expect(document.querySelector('section')?.textContent).not.toContain(
      'SQLite',
    );
    expect(input('MySQL 密码').value).toBe('');
  });

  it('仅提交已改字段，空密码保留原值，刷新后仍能提交草稿', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          ...editable,
          database: {
            ...editable.database,
            engine: 'mysql',
            options: {
              ...databaseOptions,
              host: 'synthetic-host',
              name: 'synthetic-name',
              username: 'synthetic-user',
              password: 'synthetic-secret',
            },
          },
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({ ...editable, csrf_token: 'refreshed' }),
      )
      .mockResolvedValueOnce(
        jsonResponse({ ...editable, restart_required: true }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();
    await vi.waitFor(() => expect(input('MySQL 密码').type).toBe('password'));
    expect(input('TRON Redis 密码').type).toBe('password');
    expect(document.body.innerHTML).not.toContain('synthetic-');
    for (const label of [
      'MySQL 主机',
      'MySQL 数据库名',
      'MySQL 用户名',
      'MySQL 密码',
    ]) {
      expect(input(label).value).toBe('');
    }
    expect(document.body.textContent).toContain('密码留空');
    await type('MySQL 密码', '  ');
    await type('TRON Redis 密码', '');
    expect(button('保存连接设置').disabled).toBe(true);
    await type('MySQL 数据库名', 'new_db');
    await type('TRON Redis 库号', '0');
    button('刷新连接状态').click();
    await nextTick();
    await vi.waitFor(() => expect(button('保存连接设置').disabled).toBe(false));
    expect(input('MySQL 数据库名').value).toBe('new_db');
    expect(input('TRON Redis 库号').value).toBe('0');
    button('保存连接设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('重启服务后生效'),
    );
    expect(fetcher.mock.calls[1]?.[0]).toBe(statusPath);
    expect(fetcher.mock.calls[1]?.[1]?.body).toBeUndefined();
    const [path, request] = fetcher.mock.calls[2] ?? [];
    expect(path).toBe(connectionPath);
    expect(new Headers(request?.headers).get('X-CSRFToken')).toBe('refreshed');
    expect(JSON.parse(String(request?.body))).toEqual({
      database: { name: 'new_db' },
      redis: { db: 0 },
    });
    expect(input('MySQL 数据库名').value).toBe('');
    expect(input('MySQL 密码').value).toBe('');
  });

  it('支持分项配置和 TLS，保存失败不保留密码或渲染服务端原始错误', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(jsonResponse(editable))
      .mockResolvedValueOnce(
        jsonResponse(
          {
            detail: 'synthetic-secret',
            field_errors: { redis: 'synthetic-secret' },
          },
          400,
        ),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();
    await vi.waitFor(() => expect(input('TRON Redis 密码')).toBeDefined());
    await type('TRON Redis 端口', '65536');
    button('保存连接设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('65535'),
    );
    expect(fetcher).toHaveBeenCalledTimes(1);
    await type('TRON Redis 端口', '6379');
    await type('TRON Redis 主机', 'redis.example.test');
    await type('TRON Redis 用户名', 'test');
    await type('TRON Redis 密码', ' test#@:/% ');
    const tls = input('TRON Redis TLS');
    expect(tls.checked).toBe(true);
    tls.click();
    await nextTick();
    button('保存连接设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('请检查'),
    );
    expect(JSON.parse(String(fetcher.mock.calls[1]?.[1]?.body))).toEqual({
      redis: {
        host: 'redis.example.test',
        username: 'test',
        password: ' test#@:/% ',
        port: 6379,
        tls: false,
      },
    });
    expect(input('TRON Redis 密码').value).toBe('');
    expect(document.body.innerHTML).not.toContain('synthetic-secret');
  });

  it('托管部署可刷新真实状态，不提供写入入口', async () => {
    const managed = {
      ...editable,
      managed: true,
      database: { ...stored, editable: false, status: 'connected' },
      redis: { ...unset, editable: false, status: 'not_configured' },
    };
    const fetcher = vi
      .fn<typeof fetch>()
      .mockImplementation(async () => jsonResponse(managed));
    vi.stubGlobal('fetch', fetcher);
    mountSettings();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('已连接'),
    );
    expect(document.body.textContent).toContain('未配置');
    expect(document.body.textContent).toContain('当前部署通过服务端配置');
    expect(document.body.textContent).not.toContain('保存连接设置');
    expect(document.querySelector('input')).toBeNull();
    button('刷新连接状态').click();
    await vi.waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2));
    expect(
      fetcher.mock.calls.map(([path, init]) => [path, init?.method]),
    ).toEqual([
      [statusPath, 'GET'],
      [statusPath, 'GET'],
    ]);
  });

  it('刷新期间暂停编辑，权限失效时移除连接表单并丢弃敏感草稿', async () => {
    let finishRefresh!: (response: Response) => void;
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'initial',
          database: { ...stored, status: 'connected' },
          redis: unset,
          restart_required: false,
        }),
      )
      .mockReturnValueOnce(
        new Promise<Response>((resolve) => {
          finishRefresh = resolve;
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'renewed',
          database: stored,
          redis: unset,
          restart_required: false,
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();
    await vi.waitFor(() => expect(input(redisLabel).disabled).toBe(false));
    await type(redisLabel, 'redis://:synthetic-pass@redis.example.test:6379/3');
    button('刷新连接状态').click();
    await nextTick();
    expect(input(redisLabel).disabled).toBe(true);
    expect(button('保存连接设置').disabled).toBe(true);
    finishRefresh(jsonResponse({ detail: 'synthetic-secret' }, 403));
    await vi.waitFor(() => expect(document.querySelector('input')).toBeNull());
    expect(document.body.textContent).not.toContain('synthetic-secret');
    expect(document.body.textContent).not.toContain('已连接');
    button('重试').click();
    await vi.waitFor(() => expect(input(redisLabel).value).toBe(''));
    expect(button('保存连接设置').disabled).toBe(true);
  });

  it('刷新失败时不再展示旧的成功状态，同一时间只发一次请求', async () => {
    const active = jsonResponse({
      csrf_token: 'initial',
      database: { ...unset, status: 'connected' },
      redis: { ...stored, status: 'connected' },
      restart_required: false,
    });
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(active.clone())
      .mockResolvedValueOnce(jsonResponse({ detail: 'synthetic-secret' }, 503))
      .mockResolvedValueOnce(active);
    vi.stubGlobal('fetch', fetcher);
    mountSettings();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('已连接'),
    );
    const refresh = button('刷新连接状态');
    refresh.click();
    refresh.click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('无法加载'),
    );
    expect(document.body.textContent).not.toContain('已连接');
    expect(document.body.textContent).not.toContain('synthetic-secret');
    expect(fetcher).toHaveBeenCalledTimes(2);
    button('刷新连接状态').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('已连接'),
    );
    expect(fetcher).toHaveBeenCalledTimes(3);
  });

  it('显示当前进程的真实连接状态，刷新不提交或丢弃未保存的地址', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'before-refresh',
          database: {
            ...unset,
            checked_at: '2026-12-22T03:04:05Z',
            status: 'connected',
          },
          redis: {
            ...stored,
            checked_at: '2026-12-22T03:04:05Z',
            status: 'disconnected',
          },
          restart_required: true,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'after-refresh',
          database: { ...unset, status: 'connected' },
          redis: { ...stored, status: 'connected' },
          restart_required: true,
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();

    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('连接失败'),
    );
    expect(document.body.textContent).toContain('已连接');
    expect(document.body.textContent).toContain('最近检查');
    expect(document.body.textContent).toContain('使用默认 SQLite 数据库');
    expect(document.body.textContent).toContain('重启服务后生效');
    expect(input(redisLabel).value).toBe('');

    await type(redisLabel, 'redis://:synthetic-pass@redis.example.test:6379/3');
    button('刷新连接状态').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).not.toContain('连接失败'),
    );
    expect(input(redisLabel).value).toBe(
      'redis://:synthetic-pass@redis.example.test:6379/3',
    );
    expect(document.body.textContent).not.toContain('synthetic-pass');
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(fetcher.mock.calls[1]?.[1]?.method).toBe('GET');
    expect(fetcher.mock.calls[1]?.[1]?.body).toBeUndefined();
  });

  it('未配置与旧后端未检测状态不伪装成已连接，忽略意外返回的敏感字段', async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(
      jsonResponse({
        csrf_token: 'status',
        database: {
          ...stored,
          database_url: 'mysql://synthetic-secret@database.example.test/db',
          password: 'synthetic-secret',
        },
        redis: {
          ...unset,
          checked_at: null,
          error: 'redis://synthetic-secret@cache.example.test/3',
          status: 'not_configured',
        },
        restart_required: false,
      }),
    );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();

    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('未检测'),
    );
    expect(document.body.textContent).toContain('未配置');
    expect(document.body.textContent).not.toContain('已连接');
    expect(document.body.textContent).not.toContain('synthetic-secret');
    expect(document.body.textContent).not.toContain('example.test');
    expect(input(mysqlLabel).value).toBe('');
    expect(input(redisLabel).value).toBe('');
    await type(mysqlLabel, '   ');
    expect(button('保存连接设置').disabled).toBe(true);
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it('仅提交已填写的连接地址，并在保存后清空输入框', async () => {
    const database = {
      configured: true,
      editable: false,
      source: 'environment',
    };
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'before-save',
          database,
          redis: unset,
          restart_required: false,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'after-save',
          database,
          redis: stored,
          restart_required: true,
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();

    await vi.waitFor(() => expect(input(mysqlLabel).disabled).toBe(true));
    expect(document.body.textContent).not.toContain('重新加载连接');
    expect(input(mysqlLabel).value).toBe('');
    expect(input(redisLabel).type).toBe('password');
    expect(button('保存连接设置').disabled).toBe(true);

    await type(redisLabel, 'redis://:synthetic-pass@redis.example.test:6379/3');
    button('保存连接设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('重启服务后生效'),
    );

    expect(input(redisLabel).value).toBe('');
    const [path, request] = fetcher.mock.calls[1] ?? [];
    expect(path).toBe(connectionPath);
    expect(request).toMatchObject({
      cache: 'no-store',
      credentials: 'same-origin',
      method: 'PATCH',
      mode: 'same-origin',
      redirect: 'error',
    });
    expect(new Headers(request?.headers).get('X-CSRFToken')).toBe(
      'before-save',
    );
    expect(request?.body).toBe(
      JSON.stringify({
        tron_redis_url: 'redis://:synthetic-pass@redis.example.test:6379/3',
      }),
    );
  });

  it('选择清除后提交空值，其他连接项继续保留', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'clear-token',
          database: stored,
          redis: stored,
          restart_required: false,
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'clear-token',
          database: unset,
          redis: stored,
          restart_required: true,
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();

    await vi.waitFor(() => expect(input(mysqlLabel).value).toBe(''));
    expect(button('保存连接设置').disabled).toBe(true);
    const clear = [...document.querySelectorAll('label')]
      .find((label) => label.textContent?.trim() === `清除${mysqlLabel}`)
      ?.querySelector<HTMLInputElement>('input[type="checkbox"]');
    if (!clear) throw new Error('找不到清除地址的选项');
    clear.click();
    await nextTick();
    expect(input(mysqlLabel).disabled).toBe(true);
    button('保存连接设置').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('重启服务后生效'),
    );
    expect(document.body.textContent).toContain('使用默认 SQLite 数据库');
    expect(fetcher.mock.calls[1]?.[1]?.body).toBe(
      JSON.stringify({ database_url: '' }),
    );
  });

  it('要求管理员登录时沿用同源 Django 会话', async () => {
    const sessionPath = '/api/private-support/session/';
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({ code: 'runtime_connections_forbidden' }, 403),
      )
      .mockResolvedValueOnce(
        jsonResponse({ authenticated: false, csrf_token: 'before-login' }),
      )
      .mockResolvedValueOnce(
        jsonResponse({ authenticated: true, csrf_token: 'after-login' }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          csrf_token: 'active',
          database: unset,
          redis: unset,
          restart_required: false,
        }),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();

    await vi.waitFor(() => expect(input('管理员账号')).toBeDefined());
    await type('管理员账号', 'test-admin');
    await type('管理员密码', 'synthetic-password');
    button('管理员登录').click();
    await vi.waitFor(() => expect(input(mysqlLabel).disabled).toBe(false));

    expect(
      fetcher.mock.calls.map(([path, request]) => [path, request?.method]),
    ).toEqual([
      [statusPath, 'GET'],
      [sessionPath, 'GET'],
      [sessionPath, 'POST'],
      [statusPath, 'GET'],
    ]);
    expect(
      new Headers(fetcher.mock.calls[2]?.[1]?.headers).get('X-CSRFToken'),
    ).toBe('before-login');
    expect(document.body.textContent).not.toContain('管理员密码');
  });

  it('托管部署展示服务端配置状态并省略登录和编辑表单', async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        jsonResponse({ code: 'runtime_connections_unavailable' }, 403),
      );
    vi.stubGlobal('fetch', fetcher);
    mountSettings();

    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('当前部署通过服务端配置'),
    );
    expect(document.querySelector('input')).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(1);
  });
});
