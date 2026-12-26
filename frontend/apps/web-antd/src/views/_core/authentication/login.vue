<script lang="ts" setup>
import { reactive, shallowRef } from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { Alert, Button, Card, Input, InputPassword } from 'ant-design-vue';

import { loginDestination } from '#/router/access';
import { useAuthStore } from '#/store';

const authStore = useAuthStore();
const route = useRoute();
const router = useRouter();
const errorMessage = shallowRef('');
const form = reactive({ password: '', username: '' });

async function handleLogin() {
  if (authStore.loginLoading) return;
  errorMessage.value = '';
  const username = form.username.trim();
  const password = form.password;
  if (!username || !password) {
    errorMessage.value = '请输入用户名和密码。';
    return;
  }

  form.password = '';
  try {
    await authStore.authLogin({ password, username });
    if (authStore.canEnter) {
      await router.replace(loginDestination(route.query.redirect));
    }
  } catch (error) {
    errorMessage.value =
      error instanceof Error && error.message
        ? error.message
        : '登录失败，请重试。';
  }
}
</script>

<template>
  <Card class="password-login-card" :bordered="false">
    <form class="password-login-content" @submit.prevent="handleLogin">
      <h2 class="password-login-title">后台登录</h2>

      <Alert
        v-if="errorMessage || authStore.sessionError"
        show-icon
        type="error"
        :message="errorMessage || authStore.sessionError"
      />

      <Input
        v-model:value="form.username"
        aria-label="用户名"
        autocomplete="username"
        name="username"
        placeholder="用户名"
        size="large"
      />
      <InputPassword
        v-model:value="form.password"
        aria-label="密码"
        autocomplete="current-password"
        name="password"
        placeholder="密码"
        size="large"
      />

      <Button
        block
        html-type="submit"
        size="large"
        type="primary"
        :loading="authStore.loginLoading"
      >
        登录
      </Button>
    </form>
  </Card>
</template>

<style scoped>
.password-login-card {
  width: 100%;
}

.password-login-content {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  row-gap: 16px;
  text-align: center;
}

.password-login-title {
  margin: 0 0 8px;
  font-size: 24px;
  font-weight: 600;
}
</style>
