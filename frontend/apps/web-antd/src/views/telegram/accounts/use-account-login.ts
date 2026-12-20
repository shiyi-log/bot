import type { TelegramLoginAccount } from '../../../api/telegram-accounts';

import { reactive, readonly, shallowRef } from 'vue';

import { message } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '../../../api/bot-api-error';
import {
  startTelegramLoginApi,
  submitTelegramLoginCodeApi,
  submitTelegramLoginPasswordApi,
} from '../../../api/telegram-accounts';

export function useAccountLogin(
  onAccountChanged: () => Promise<void>,
  isReady: () => boolean,
  onRuntimeUnavailable: () => void,
) {
  const loginForm = reactive({ code: '', label: '', password: '', phone: '' });
  const loginStep = shallowRef<0 | 1 | 2>(0);
  const loginError = shallowRef('');
  const modalOpen = shallowRef(false);
  const saving = shallowRef(false);
  let accountId: number | undefined;

  function reset() {
    Object.assign(loginForm, { code: '', label: '', password: '', phone: '' });
    accountId = undefined;
    loginStep.value = 0;
    loginError.value = '';
  }

  function openLogin(account?: TelegramLoginAccount) {
    if (saving.value || !isReady()) {
      return;
    }
    reset();
    if (account) {
      loginForm.label = account.label;
      loginForm.phone = account.phone;
      if (
        account.status === 'code_sent' ||
        account.status === 'password_required'
      ) {
        accountId = account.id;
        loginStep.value = account.status === 'code_sent' ? 1 : 2;
      }
    }
    modalOpen.value = true;
  }

  function closeLoginModal() {
    if (!saving.value) {
      modalOpen.value = false;
      reset();
    }
  }

  function previousLoginStep() {
    if (saving.value || loginStep.value === 0) {
      return;
    }
    loginStep.value = 0;
    accountId = undefined;
    loginError.value = '';
    loginForm.code = '';
    loginForm.password = '';
  }

  async function finishLogin() {
    message.success('Telegram 账号登录成功');
    modalOpen.value = false;
    reset();
    await onAccountChanged();
  }

  async function runLoginAction(action: () => Promise<void>, fallback: string) {
    saving.value = true;
    loginError.value = '';
    try {
      await action();
    } catch (error) {
      if (error instanceof BotApiError && error.status === 409) {
        loginError.value = botApiErrorMessage(
          error,
          '账号状态已更新，请刷新后重试',
        );
        await onAccountChanged();
      } else {
        loginError.value = botApiErrorMessage(error, fallback);
        if (
          error instanceof BotApiError &&
          [403, 503].includes(error.status ?? 0)
        ) {
          onRuntimeUnavailable();
        }
      }
    } finally {
      saving.value = false;
    }
  }

  async function startLogin(resending: boolean) {
    const phone = loginForm.phone.trim();
    const digits = phone.replaceAll(/\D/g, '');
    if (
      !/^\+[\d\s()-]+$/.test(phone) ||
      digits.length < 8 ||
      digits.length > 15
    ) {
      loginError.value = '请输入以 + 开头的国际格式手机号，例如 +8613812345678';
      return;
    }
    await runLoginAction(
      async () => {
        const result = await startTelegramLoginApi({
          label: loginForm.label.trim() || undefined,
          phone,
        });
        accountId = result.account_id;
        loginForm.phone = result.account.phone;
        loginForm.code = '';
        loginStep.value = 1;
        message.success(resending ? '验证码已重新发送' : '验证码已发送');
        await onAccountChanged();
      },
      resending ? '重新发送验证码失败' : '发送验证码失败',
    );
  }

  async function submitCode(id: number) {
    const code = loginForm.code.trim();
    if (!code) {
      loginError.value = '请输入验证码';
      return;
    }
    await runLoginAction(async () => {
      const result = await submitTelegramLoginCodeApi({ account_id: id, code });
      accountId = result.account_id;
      loginForm.code = '';
      if (result.next_step === 'password') {
        loginStep.value = 2;
        message.info('该账号已启用二级密码，请继续输入');
        await onAccountChanged();
      } else {
        await finishLogin();
      }
    }, '验证码登录失败');
  }

  async function submitPassword(id: number) {
    const { password } = loginForm;
    if (!password) {
      loginError.value = '请输入二级密码';
      return;
    }
    await runLoginAction(async () => {
      await submitTelegramLoginPasswordApi({ account_id: id, password });
      await finishLogin();
    }, '二级密码登录失败');
  }

  async function submitLoginStep() {
    if (saving.value || !modalOpen.value || !isReady()) {
      return;
    }
    if (loginStep.value === 0) {
      await startLogin(false);
    } else if (!accountId) {
      loginError.value = '登录会话不存在，请返回手机号步骤重新开始';
    } else if (loginStep.value === 1) {
      await submitCode(accountId);
    } else {
      await submitPassword(accountId);
    }
  }

  async function resendCode() {
    if (
      !saving.value &&
      modalOpen.value &&
      loginStep.value === 1 &&
      isReady()
    ) {
      await startLogin(true);
    }
  }

  return {
    closeLoginModal,
    loginError: readonly(loginError),
    loginForm,
    loginStep: readonly(loginStep),
    modalOpen: readonly(modalOpen),
    openLogin,
    previousLoginStep,
    resendCode,
    saving: readonly(saving),
    submitLoginStep,
  };
}
