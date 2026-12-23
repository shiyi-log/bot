import { afterEach, describe, expect, it, vi } from 'vitest';

import { useAppConfig } from './use-app-config';

afterEach(() => vi.unstubAllGlobals());

describe('运行配置', () => {
  it.each([undefined, null, {}])('生产配置为 %j 时保留应用默认值', (config) => {
    vi.stubGlobal('_VBEN_ADMIN_PRO_APP_CONF_', config);
    expect(useAppConfig({ VITE_GLOB_API_URL: '/dev' }, true)).toEqual({
      apiURL: '',
      auth: {},
    });
  });

  it('生产使用注入值，开发使用开发配置', () => {
    vi.stubGlobal('_VBEN_ADMIN_PRO_APP_CONF_', {
      VITE_GLOB_API_URL: '/gateway/api',
      VITE_GLOB_AUTH_DINGDING_CLIENT_ID: 'test-client',
      VITE_GLOB_AUTH_DINGDING_CORP_ID: 'test-corp',
    });
    const env = { VITE_GLOB_API_URL: '/dev' };
    expect(useAppConfig(env, true)).toEqual({
      apiURL: '/gateway/api',
      auth: { dingding: { clientId: 'test-client', corpId: 'test-corp' } },
    });
    expect(useAppConfig(env, false)).toEqual({ apiURL: '/dev', auth: {} });
  });
});
