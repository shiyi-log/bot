<script setup lang="ts">
import { useId } from 'vue';

import { Check, RotateCw } from '@vben/icons';

import { Alert, Button, Input, Modal } from 'ant-design-vue';

import { useAccountLogin } from './use-account-login';

const { onAccountChanged, ready } = defineProps<{
  onAccountChanged: () => Promise<void>;
  ready: boolean;
}>();
const emit = defineEmits<{ runtimeUnavailable: [] }>();
const {
  closeLoginModal,
  loginError,
  loginForm,
  loginStep,
  modalOpen,
  openLogin,
  previousLoginStep,
  resendCode,
  saving,
  submitLoginStep,
} = useAccountLogin(
  onAccountChanged,
  () => ready,
  () => emit('runtimeUnavailable'),
);
defineExpose({ openLogin });
const inputId = useId();
const loginSteps = ['手机号', '验证码', '二级密码'];
</script>

<template>
  <Modal
    :open="modalOpen"
    :closable="!saving"
    :keyboard="!saving"
    :mask-closable="!saving"
    title="登录 Telegram 账号"
    @cancel="closeLoginModal"
  >
    <ol aria-label="登录步骤" class="login-steps">
      <li
        v-for="(title, index) in loginSteps"
        :key="title"
        :aria-current="index === loginStep ? 'step' : undefined"
        :class="{ 'login-step-complete': index < loginStep }"
      >
        <span class="login-step-marker" aria-hidden="true">
          <Check v-if="index < loginStep" :size="13" />
          <template v-else>{{ index + 1 }}</template>
        </span>
        <span class="login-step-title">{{ title }}</span>
      </li>
    </ol>

    <Alert
      v-if="!ready"
      message="登录暂不可用。请关闭弹窗，在账号页检查登录开关和 API 配置。"
      class="mb-4"
      show-icon
      type="warning"
    />
    <Alert
      v-else-if="loginError"
      :message="loginError"
      class="mb-4"
      show-icon
      type="error"
    />

    <div v-if="loginStep === 0" class="login-fields">
      <div>
        <label :for="`${inputId}-label`" class="mb-1 block">
          账号标签（可选）
        </label>
        <Input
          :id="`${inputId}-label`"
          :disabled="saving"
          v-model:value="loginForm.label"
          :maxlength="128"
          placeholder="例如：客服主账号"
          @press-enter="submitLoginStep"
        />
      </div>
      <div>
        <label :for="`${inputId}-phone`" class="mb-1 block">
          国际格式手机号
        </label>
        <Input
          :id="`${inputId}-phone`"
          :disabled="saving"
          v-model:value="loginForm.phone"
          :aria-describedby="`${inputId}-phone-hint`"
          autocomplete="tel"
          inputmode="tel"
          placeholder="例如 +8613812345678"
          @press-enter="submitLoginStep"
        />
        <div :id="`${inputId}-phone-hint`" class="login-field-hint">
          必须包含国家或地区代码，并以 + 开头。
        </div>
      </div>
    </div>

    <div v-else-if="loginStep === 1" class="login-fields">
      <div>
        <label :for="`${inputId}-code`" class="mb-1 block">
          Telegram 验证码
        </label>
        <Input
          :id="`${inputId}-code`"
          :disabled="saving"
          v-model:value="loginForm.code"
          :aria-describedby="`${inputId}-code-hint`"
          autocomplete="one-time-code"
          inputmode="numeric"
          placeholder="请输入 Telegram 收到的验证码"
          @press-enter="submitLoginStep"
        />
        <div :id="`${inputId}-code-hint`" class="login-field-hint">
          验证码已发送至 {{ loginForm.phone }}。
        </div>
      </div>
      <Button
        class="login-resend"
        :disabled="saving || !ready"
        type="link"
        @click="resendCode"
      >
        <template #icon><RotateCw :size="13" aria-hidden="true" /></template>
        重新发送
      </Button>
    </div>

    <div v-else>
      <label :for="`${inputId}-password`" class="mb-1 block">
        Telegram 二级密码
      </label>
      <Input.Password
        :id="`${inputId}-password`"
        :disabled="saving"
        v-model:value="loginForm.password"
        :visibility-toggle="false"
        autocomplete="current-password"
        placeholder="请输入该账号的二级密码"
        @press-enter="submitLoginStep"
      />
    </div>

    <template #footer>
      <div class="login-actions">
        <Button
          v-if="loginStep > 0"
          class="login-previous"
          :disabled="saving"
          @click="previousLoginStep"
        >
          上一步
        </Button>
        <Button :disabled="saving" @click="closeLoginModal">取消</Button>
        <Button
          :disabled="!ready"
          :loading="saving"
          type="primary"
          @click="submitLoginStep"
        >
          {{
            loginStep === 0 ? '发送验证码' : loginStep === 1 ? '验证' : '登录'
          }}
        </Button>
      </div>
    </template>
  </Modal>
</template>

<style scoped>
.login-steps {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.5rem;
  padding: 0;
  margin: 0 0 1.125rem;
  list-style: none;
}

.login-steps > li {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 0.4rem;
  align-items: center;
  padding: 0.6rem 0.3rem;
  color: var(--bot-muted, var(--muted-foreground));
  border-block: 1px solid var(--bot-border, var(--border));
}

.login-step-title {
  overflow-wrap: anywhere;
}

.login-step-marker {
  display: grid;
  place-items: center;
  width: 1.375rem;
  height: 1.375rem;
  font-size: 0.75rem;
  font-weight: 650;
  background: var(--bot-canvas, transparent);
  border: 1px solid var(--bot-border, var(--border));
  border-radius: 50%;
}

.login-steps > :where([aria-current='step'], .login-step-complete) {
  color: var(--bot-ink, inherit);
}

.login-steps > [aria-current='step'] {
  font-weight: 650;
  border-block-start-color: var(--bot-accent, currentcolor);
}

.login-steps > [aria-current='step'] .login-step-marker {
  color: var(--bot-accent-ink);
  background: var(--bot-accent);
  border-color: var(--bot-accent);
}

.login-fields {
  display: grid;
  gap: 0.875rem;
}

.login-field-hint {
  margin-block-start: 0.45rem;
  font-size: 0.8125rem;
  color: var(--bot-muted, var(--muted-foreground));
  overflow-wrap: anywhere;
}

.login-resend {
  justify-self: start;
  padding-inline: 0;
}

.login-resend :deep(.lucide) {
  display: inline-block;
  vertical-align: -0.14em;
}

.login-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  justify-content: end;
}

.login-actions :deep(.ant-btn:not(.login-previous)) {
  margin: 0;
}

.login-actions :deep(.ant-btn.login-previous) {
  margin: 0 auto 0 0;
}
</style>
