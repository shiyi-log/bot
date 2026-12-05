import type { TelegramLoginAccount } from '../../../api/telegram-accounts';

import { beforeEach, describe, expect, it, vi } from 'vitest';

import { BotApiError } from '../../../api/bot-api-error';
import { useAccountLogin } from './use-account-login';

const { api, feedback } = vi.hoisted(() => ({
  api: { code: vi.fn(), password: vi.fn(), start: vi.fn() },
  feedback: { info: vi.fn(), success: vi.fn() },
}));

vi.mock('../../../api/request', () => ({ requestClient: {} }));
vi.mock('../../../api/telegram-accounts', () => ({
  startTelegramLoginApi: api.start,
  submitTelegramLoginCodeApi: api.code,
  submitTelegramLoginPasswordApi: api.password,
}));
vi.mock('ant-design-vue', () => ({ message: feedback }));

const account: TelegramLoginAccount = {
  created_at: '',
  first_name: '',
  has_session: true,
  id: 17,
  label: '测试账号',
  last_checked_at: null,
  last_error: '',
  last_name: '',
  phone: '+12025550100',
  status: 'code_sent',
  telegram_id: null,
  updated_at: '',
  username: '',
};

describe('account login workflow', () => {
  beforeEach(() => vi.resetAllMocks());

  it('resumes a code challenge and completes its password step on the same account', async () => {
    api.code.mockResolvedValue({
      account_id: account.id,
      next_step: 'password',
    });
    const onChanged = vi.fn().mockResolvedValue(undefined);
    const login = useAccountLogin(onChanged);

    login.openLogin(account);
    expect(login.loginStep.value).toBe(1);
    login.loginForm.code = ' 12345 ';
    await login.submitLoginStep();
    expect(api.code).toHaveBeenCalledWith({
      account_id: account.id,
      code: '12345',
    });
    expect(login.loginStep.value).toBe(2);
    expect(login.loginForm.code).toBe('');

    login.loginForm.password = ' test-space ';
    await login.submitLoginStep();
    expect(api.password).toHaveBeenCalledWith({
      account_id: account.id,
      password: ' test-space ',
    });
    expect(api.start).not.toHaveBeenCalled();
    expect(login.modalOpen.value).toBe(false);
    expect(login.loginForm.password).toBe('');
    expect(onChanged).toHaveBeenCalledTimes(2);
  });

  it('opens a pending password challenge directly and retains it on a 409', async () => {
    api.password.mockRejectedValue(
      new BotApiError(409, '账号状态已更新，请刷新后重试。'),
    );
    const onChanged = vi.fn().mockResolvedValue(undefined);
    const login = useAccountLogin(onChanged);

    login.openLogin({ ...account, status: 'password_required' });
    login.loginForm.password = 'test-password';
    await login.submitLoginStep();

    expect(login.loginStep.value).toBe(2);
    expect(login.modalOpen.value).toBe(true);
    expect(login.saving.value).toBe(false);
    expect(onChanged).toHaveBeenCalledOnce();
    expect(login.loginError.value).toBe('账号状态已更新，请刷新后重试。');
    expect(api.code).not.toHaveBeenCalled();
    expect(api.start).not.toHaveBeenCalled();
  });

  it('resends a code without restarting another account and accepts direct completion', async () => {
    api.start.mockResolvedValue({
      account,
      account_id: account.id,
      next_step: 'code',
    });
    api.code.mockResolvedValue({
      account_id: account.id,
      next_step: 'complete',
    });
    const login = useAccountLogin(vi.fn().mockResolvedValue(undefined));

    login.openLogin(account);
    login.loginForm.code = 'old-code';
    await login.resendCode();
    expect(login.loginForm.code).toBe('');
    expect(api.start).toHaveBeenCalledExactlyOnceWith({
      label: account.label,
      phone: account.phone,
    });

    login.loginForm.code = 'new-code';
    await login.submitLoginStep();
    expect(api.code).toHaveBeenCalledExactlyOnceWith({
      account_id: account.id,
      code: 'new-code',
    });
    expect(login.modalOpen.value).toBe(false);
    expect(api.password).not.toHaveBeenCalled();
  });
});
