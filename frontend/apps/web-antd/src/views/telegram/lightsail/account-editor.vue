<script setup lang="ts">
import type { LightsailAccount } from '#/api/lightsail';

import { computed, onBeforeUnmount, reactive, shallowRef } from 'vue';

import { Alert, Button, Input, Modal, Select, Switch } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import {
  addLightsailAccount,
  editLightsailAccount,
  isUncertainWrite,
  removeLightsailAccount,
} from '#/api/lightsail';

import { changedFields } from '../changed-fields';

const props = defineProps<{
  account?: LightsailAccount;
  regions: string[];
}>();
const emit = defineEmits<{
  cancel: [];
  changed: [account?: LightsailAccount];
  refresh: [reason: string];
}>();

const original = props.account;
const initial = {
  enabled: original?.enabled ?? true,
  name: original?.name ?? '',
  region:
    original?.region ??
    (props.regions.includes('ap-southeast-1') ? 'ap-southeast-1' : ''),
};
const draft = reactive({ ...initial, accessKey: '', secretKey: '' });
const saving = shallowRef(false);
const removing = shallowRef(false);
const error = shallowRef('');
const title = computed(() => {
  if (removing.value) return '移除本地账号';
  return original ? '编辑 AWS 账号' : '添加 AWS 账号';
});
let closed = false;

function cancel() {
  if (saving.value) return;
  if (removing.value) {
    removing.value = false;
    error.value = '';
  } else {
    emit('cancel');
  }
}

async function save() {
  if (saving.value || closed) return;
  error.value = '';
  const fields = {
    enabled: draft.enabled,
    name: draft.name.trim(),
    region: draft.region,
  };
  const accessKey = draft.accessKey.trim();
  const secretKey = draft.secretKey.trim();
  if (!removing.value) {
    if (!fields.name) {
      error.value = '请填写账号名称。';
      return;
    }
    if (!props.regions.includes(fields.region)) {
      error.value = '请选择默认区域。';
      return;
    }
    if ((!original || accessKey || secretKey) && !(accessKey && secretKey)) {
      error.value = '请同时填写 Access Key ID 和 Secret Access Key。';
      return;
    }
    if (
      accessKey &&
      (!/^[a-zA-Z0-9]{16,128}$/u.test(accessKey) || /^ASIA/iu.test(accessKey))
    ) {
      error.value = '请填写长期 IAM 访问密钥 ID，暂不支持临时会话密钥。';
      return;
    }
    if (secretKey && !/^[a-zA-Z0-9/+=]{16,128}$/u.test(secretKey)) {
      error.value = '请检查 Secret Access Key 格式。';
      return;
    }
  }
  saving.value = true;
  try {
    if (original && removing.value) {
      await removeLightsailAccount(original);
      emit('changed');
      return;
    }
    const keys = { access_key_id: accessKey, secret_access_key: secretKey };
    const changes = changedFields(initial, fields);
    if (original && !accessKey && Object.keys(changes).length === 0) {
      emit('cancel');
      return;
    }
    const result = original
      ? await editLightsailAccount(
          original,
          accessKey ? { ...changes, ...keys } : changes,
        )
      : await addLightsailAccount({ ...fields, ...keys });
    if (
      !result?.id ||
      !result.version ||
      (original && result.id !== original.id)
    ) {
      throw new Error('账号保存响应与所选账号不一致');
    }
    emit('changed', result);
  } catch (error_) {
    if (
      isUncertainWrite(error_) ||
      (original &&
        error_ instanceof BotApiError &&
        [404, 409].includes(error_.status ?? 0))
    ) {
      emit(
        'refresh',
        botApiErrorMessage(
          error_,
          '未能确认账号变更结果，请先核对最新账号列表。',
        ),
      );
      return;
    }
    error.value = botApiErrorMessage(error_, '操作失败，请核对账号和密钥。');
  } finally {
    saving.value = false;
  }
}

onBeforeUnmount(() => {
  closed = true;
  draft.accessKey = '';
  draft.secretKey = '';
});
</script>

<template>
  <Modal
    open
    :title="title"
    :closable="!saving"
    :keyboard="!saving"
    :mask-closable="false"
    @cancel="cancel"
  >
    <div v-if="removing && original" class="space-y-3 py-3">
      <strong class="break-all">{{ original.name }} · {{ original.access_key_hint }}</strong>
      <p>
        仅移除此后台保存的账号和密钥。AWS
        访问密钥仍然有效，云端实例会继续运行和计费。
      </p>
    </div>
    <div v-else class="grid gap-4 py-4">
      <label class="grid gap-1">
        账号名称
        <Input
          v-model:value="draft.name"
          aria-label="账号名称"
          :maxlength="80"
          :disabled="saving"
          placeholder="例如 生产环境"
          autocomplete="off"
        />
      </label>
      <div class="grid gap-1">
        <label for="lightsail-default-region">默认区域</label>
        <Select
          id="lightsail-default-region"
          v-model:value="draft.region"
          show-search
          aria-label="默认区域"
          :options="regions.map((value) => ({ value }))"
          :disabled="saving"
          placeholder="选择 AWS 区域"
        />
      </div>
      <label class="grid gap-1">
        Access Key ID
        <Input.Password
          v-model:value="draft.accessKey"
          :maxlength="128"
          autocomplete="new-password"
          :disabled="saving"
          aria-label="Access Key ID"
          :placeholder="original?.access_key_hint || '填写 IAM 访问密钥 ID'"
        />
      </label>
      <label class="grid gap-1">
        Secret Access Key
        <Input.Password
          v-model:value="draft.secretKey"
          :maxlength="128"
          autocomplete="new-password"
          :disabled="saving"
          aria-label="Secret Access Key"
          :placeholder="
            original ? '留空保留已保存的密钥' : '填写对应的秘密访问密钥'
          "
        />
      </label>
      <p class="hint">
        {{
          original
            ? '更换密钥时需同时填写两项，留空保留原密钥。'
            : '请使用仅获所需 Lightsail 权限的 IAM 用户密钥。'
        }}
        密钥加密保存，保存后无法查看原文。
      </p>
      <div class="flex items-center gap-2">
        <Switch
          v-model:checked="draft.enabled"
          aria-label="启用账号"
          :disabled="saving"
        />
        启用账号
      </div>
      <p v-if="!draft.enabled" class="hint">
        停用后暂停此账号的 AWS 调用，已创建的实例仍会计费。
      </p>
    </div>
    <Alert v-if="error" show-icon type="error" :message="error" />
    <template #footer>
      <div class="flex flex-wrap justify-end gap-2">
        <Button
          v-if="original && !removing"
          class="mr-auto"
          type="text"
          danger
          :disabled="saving"
          @click="
            removing = true;
            error = '';
          "
        >
          移除本地账号
        </Button>
        <Button :disabled="saving" @click="cancel">
          {{ removing ? '返回' : '取消' }}
        </Button>
        <Button
          :danger="removing"
          type="primary"
          :loading="saving"
          @click="save"
        >
          {{ removing ? '确认移除' : '保存账号' }}
        </Button>
      </div>
    </template>
  </Modal>
</template>

<style scoped>
.hint {
  color: var(--bot-muted);
  font-size: 0.8125rem;
  margin-top: -0.5rem;
}
</style>
