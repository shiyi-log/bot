<script lang="ts" setup>
import type { BotSettings, BotSettingsUpdate } from '#/api/bot-settings';

import { computed, onMounted, reactive, ref } from 'vue';

import {
  Alert,
  Button,
  Card,
  Form,
  FormItem,
  Input,
  InputNumber,
  Space,
  Switch,
} from 'ant-design-vue';

import { getBotSettingsApi, updateBotSettingsApi } from '#/api/bot-settings';

import ManagementPage from '../components/management-page.vue';

interface BotSettingsForm extends BotSettings {
  telegram_api_hash: string;
}

const loading = ref(false);
const saving = ref(false);
const loaded = ref(false);
const loadError = ref(false);
const saveStatus = ref<'error' | 'saved'>();
const apiKeyDirty = ref(false);
const apiIdDirty = ref(false);
const telegramApiHashDirty = ref(false);
const form = reactive<BotSettingsForm>({
  telegram_api_hash_configured: false,
  telegram_api_hash_preview: '',
  telegram_api_hash: '',
  telegram_api_id: '',
  tron_api_key_configured: false,
  tron_api_key_env_var: 'TRONGRID_API_KEY',
  tron_api_key_preview: '',
  tron_api_key: '',
  tron_api_url: 'https://api.trongrid.io',
  tron_monitor_enabled: false,
  tron_poll_interval: 30,
  updated_at: null,
});
const apiKeyInput = computed({
  get: () => form.tron_api_key ?? '',
  set: (value: string) => {
    form.tron_api_key = value;
    apiKeyDirty.value = true;
  },
});
const telegramApiIdInput = computed({
  get: () => form.telegram_api_id,
  set: (value: string) => {
    form.telegram_api_id = value;
    apiIdDirty.value = true;
  },
});
const telegramApiHashInput = computed({
  get: () => form.telegram_api_hash ?? '',
  set: (value: string) => {
    form.telegram_api_hash = value;
    telegramApiHashDirty.value = true;
  },
});

async function loadSettings() {
  if (loading.value || saving.value) return;
  loading.value = true;
  loadError.value = false;
  saveStatus.value = undefined;
  try {
    Object.assign(form, await getBotSettingsApi());
    form.telegram_api_hash = '';
    form.tron_api_key = '';
    apiIdDirty.value = false;
    telegramApiHashDirty.value = false;
    apiKeyDirty.value = false;
    loaded.value = true;
  } catch {
    loadError.value = true;
  } finally {
    loading.value = false;
  }
}

async function saveSettings() {
  if (!loaded.value || loading.value || saving.value) return;
  saving.value = true;
  saveStatus.value = undefined;
  try {
    const payload: BotSettingsUpdate = {
      tron_api_key_env_var: form.tron_api_key_env_var.trim(),
      tron_api_url: form.tron_api_url.trim().replace(/\/$/, ''),
      tron_monitor_enabled: form.tron_monitor_enabled,
      tron_poll_interval: form.tron_poll_interval,
    };
    if (apiKeyDirty.value) {
      payload.tron_api_key = form.tron_api_key;
    }
    if (telegramApiHashDirty.value) {
      payload.telegram_api_hash = form.telegram_api_hash;
    }
    if (apiIdDirty.value) {
      payload.telegram_api_id = form.telegram_api_id.trim();
    }
    Object.assign(form, await updateBotSettingsApi(payload));
    form.telegram_api_hash = '';
    form.tron_api_key = '';
    apiIdDirty.value = false;
    telegramApiHashDirty.value = false;
    apiKeyDirty.value = false;
    saveStatus.value = 'saved';
  } catch {
    saveStatus.value = 'error';
  } finally {
    saving.value = false;
  }
}

onMounted(loadSettings);
</script>

<template>
  <ManagementPage
    description="配置 Telegram 账号登录与 TRON 只读监控参数"
    title="运行设置"
  >
    <Alert
      v-if="loadError"
      class="mb-4"
      message="无法加载运行设置。请重新加载。"
      show-icon
      type="error"
    >
      <template #action>
        <Button :disabled="saving" @click="loadSettings">重新加载</Button>
      </template>
    </Alert>
    <Form
      :disabled="!loaded || loading || saving"
      :model="form"
      layout="vertical"
      @finish="saveSettings"
    >
      <div class="settings-sections">
        <Card :loading="loading">
          <template #title><h2>Telegram API</h2></template>
          <FormItem
            label="Telegram API ID"
            name="telegram_api_id"
            :rules="[
              {
                pattern: /^[1-9]\d*$/,
                message: 'API ID 必须是正整数，留空时使用环境变量',
              },
            ]"
          >
            <Input
              v-model:value="telegramApiIdInput"
              inputmode="numeric"
              placeholder="留空时使用 TELEGRAM_API_ID"
            />
          </FormItem>
          <FormItem label="Telegram API Hash" name="telegram_api_hash">
            <Input.Password
              v-model:value="telegramApiHashInput"
              :visibility-toggle="false"
              autocomplete="new-password"
              placeholder="仅写入；留空且未修改时保留现有配置"
            />
            <div class="settings-field-help">
              {{ form.telegram_api_hash_preview || '未配置 API Hash' }}
            </div>
          </FormItem>
          <p class="settings-field-help">
            留空使用服务器环境变量。真实账号登录还需在服务端开启
            <code>ENABLE_TELEGRAM_ACCOUNT_NETWORK</code>。
          </p>
        </Card>

        <Card :loading="loading">
          <template #title><h2>TRON 监控</h2></template>
          <FormItem label="启用 TRON 监控" name="tron_monitor_enabled">
            <Switch
              v-model:checked="form.tron_monitor_enabled"
              aria-label="启用 TRON 监控"
            />
          </FormItem>
          <FormItem
            label="TRON API 地址"
            name="tron_api_url"
            :rules="[
              { required: true, message: '请输入 TRON API 地址' },
              { type: 'url', message: '请输入完整的 http 或 https 地址' },
            ]"
          >
            <Input
              v-model:value="form.tron_api_url"
              placeholder="https://api.trongrid.io"
            />
          </FormItem>
          <FormItem
            label="API Key 环境变量"
            name="tron_api_key_env_var"
            :rules="[
              { required: true, message: '请输入 API Key 环境变量名' },
              {
                pattern: /^[A-Z][A-Z0-9_]{2,63}$/,
                message: '请输入大写环境变量名，例如 TRONGRID_API_KEY',
              },
            ]"
          >
            <Input
              v-model:value="form.tron_api_key_env_var"
              placeholder="TRONGRID_API_KEY"
            />
          </FormItem>
          <FormItem label="TRON API Key" name="tron_api_key">
            <Input.TextArea
              v-model:value="apiKeyInput"
              :auto-size="{ minRows: 3, maxRows: 6 }"
              placeholder="可选；多个 Key 请每行一个，或用逗号/分号分隔"
            />
            <div class="settings-field-help">
              {{
                form.tron_api_key_preview || '未配置 API Key'
              }}。数据库以明文保存，请保护数据库和备份。
            </div>
          </FormItem>
          <FormItem label="轮询间隔（秒）" name="tron_poll_interval">
            <InputNumber
              v-model:value="form.tron_poll_interval"
              :disabled="!form.tron_monitor_enabled"
              :min="5"
              :max="3600"
              :step="5"
              style="width: 180px"
            />
          </FormItem>
        </Card>
      </div>
      <div v-if="loaded" class="settings-actions">
        <Alert
          v-if="saveStatus === 'error'"
          message="设置保存失败。修改仍在表单中，请重试。"
          show-icon
          type="error"
        />
        <p v-else-if="saveStatus === 'saved'" role="status">设置已保存</p>
        <Space wrap v-if="!loadError">
          <Button html-type="submit" type="primary" :loading="saving"
            >保存设置</Button
          >
          <Button :disabled="saving" @click="loadSettings">重新加载</Button>
        </Space>
      </div>
    </Form>
  </ManagementPage>
</template>

<style scoped>
.settings-sections {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 25rem), 1fr));
  align-items: start;
  gap: 1rem;
}

.settings-sections h2 {
  margin: 0;
  font-weight: 650;
}

.settings-field-help {
  margin-block-start: 0.45rem;
  color: var(--management-secondary);
  overflow-wrap: anywhere;
}

.settings-actions {
  display: grid;
  justify-items: start;
  gap: 0.75rem;
  margin-block-start: 1rem;
}
</style>
