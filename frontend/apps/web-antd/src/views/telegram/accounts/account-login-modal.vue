<script setup lang="ts">
import { useId } from 'vue';

import { Alert, Button, Input, Modal, Space, Steps } from 'ant-design-vue';

import { useAccountLogin } from './use-account-login';

const { onAccountChanged } = defineProps<{
  onAccountChanged: () => Promise<void>;
}>();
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
} = useAccountLogin(onAccountChanged);
defineExpose({ openLogin });
const inputId = useId();
const loginSteps = [
  { title: '手机号' },
  { title: '验证码' },
  { title: '二级密码' },
];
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
    <Steps
      :current="loginStep"
      :items="loginSteps"
      class="mb-5"
      size="small"
      :responsive="true"
    />

    <Alert
      v-if="loginError"
      :message="loginError"
      class="mb-4"
      show-icon
      type="error"
    />

    <div v-if="loginStep === 0" class="space-y-4">
      <div>
        <label :for="`${inputId}-label`" class="mb-1 block"
          >账号标签（可选）</label
        >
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
        <label :for="`${inputId}-phone`" class="mb-1 block"
          >国际格式手机号</label
        >
        <Input
          :id="`${inputId}-phone`"
          :disabled="saving"
          v-model:value="loginForm.phone"
          autocomplete="tel"
          inputmode="tel"
          placeholder="例如 +8613812345678"
          @press-enter="submitLoginStep"
        />
        <div class="mt-1 text-sm text-muted-foreground">
          必须包含国家或地区代码，并以 + 开头。
        </div>
      </div>
    </div>

    <div v-else-if="loginStep === 1">
      <label :for="`${inputId}-code`" class="mb-1 block">Telegram 验证码</label>
      <Input
        :id="`${inputId}-code`"
        :disabled="saving"
        v-model:value="loginForm.code"
        autocomplete="one-time-code"
        inputmode="numeric"
        placeholder="请输入 Telegram 收到的验证码"
        @press-enter="submitLoginStep"
      />
      <div class="mt-2 text-sm text-muted-foreground">
        验证码已发送至 {{ loginForm.phone }}。未收到时可重新发送。
      </div>
    </div>

    <div v-else>
      <label :for="`${inputId}-password`" class="mb-1 block"
        >Telegram 二级密码</label
      >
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
      <Space wrap>
        <Button :disabled="saving" @click="closeLoginModal">取消</Button>
        <Button
          v-if="loginStep > 0"
          :disabled="saving"
          @click="previousLoginStep"
        >
          上一步
        </Button>
        <Button v-if="loginStep === 1" :disabled="saving" @click="resendCode">
          重新发送
        </Button>
        <Button :loading="saving" type="primary" @click="submitLoginStep">
          {{
            loginStep === 0 ? '发送验证码' : loginStep === 1 ? '验证' : '登录'
          }}
        </Button>
      </Space>
    </template>
  </Modal>
</template>
