<script lang="ts" setup>
import type { FormItemProps } from 'ant-design-vue';

import type { BotSettings, BotSettingsUpdate } from '#/api/bot-settings';

import { computed, onMounted, reactive, ref, shallowRef } from 'vue';

import { KeyRound, Settings2 } from '@vben/icons';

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

import { changedFields } from '../changed-fields';
import ManagementPage from '../components/management-page.vue';
import RuntimeConnections from './runtime-connections.vue';

interface BotSettingsForm extends BotSettings {
  telegram_api_hash: string;
  tron_api_key_append: string;
}

const defaultThresholds = {
  tron_default_bandwidth_threshold: '1',
  tron_default_energy_threshold: '1',
};
const thresholdFields = Object.keys(defaultThresholds) as Array<keyof typeof defaultThresholds>;
const maxThreshold = '9223372036854775807';
const thresholdRules: FormItemProps['rules'] = [
  { required: true, message: '请输入默认阈值' },
  {
    validator: async (_rule, value: string) => {
      if (!value) return;
      if (
        !/^(?:0|[1-9]\d{0,18})$/u.test(value) ||
        (value.length === maxThreshold.length && value > maxThreshold)
      ) {
        throw new Error(`请输入 0 至 ${maxThreshold} 之间的整数，不要加前导零`);
      }
    },
  },
];

const loading = ref(false);
const saving = ref(false);
const loaded = shallowRef<ReturnType<typeof editableSettings>>();
const loadError = ref(false);
const supportsThresholds = ref(false);
const saveStatus = ref<'error' | 'saved' | 'thresholdMismatch'>();
const telegramApiHashDirty = shallowRef(false);
const form = reactive<BotSettingsForm>({
  ...defaultThresholds,
  telegram_api_hash_configured: false,
  telegram_api_hash_preview: '',
  telegram_api_hash: '',
  telegram_api_id: '',
  tron_api_key_append: '',
  tron_api_key_configured: false,
  tron_api_key_env_var: 'TRONGRID_API_KEY',
  tron_api_key_preview: '',
  tron_api_key_previews: [],
  tron_api_key_source: null,
  tron_api_url: 'https://api.trongrid.io',
  tron_monitor_enabled: false,
  tron_poll_interval: 30,
  updated_at: null,
});
const apiKeyStatus = computed(() => {
  if (form.tron_api_key_source === 'environment') {
    return '来自环境变量的 TRON API Key';
  }
  if (form.tron_api_key_source === 'stored') {
    return '已保存的 TRON API Key';
  }
  return '未配置 TRON API Key';
});
const telegramApiHashInput = computed({
  get: () => form.telegram_api_hash ?? '',
  set: (value: string) => {
    form.telegram_api_hash = value;
    telegramApiHashDirty.value = true;
  },
});

function editableSettings(settings: BotSettings) {
  return {
    telegram_api_id: settings.telegram_api_id.trim(),
    tron_api_key_env_var: settings.tron_api_key_env_var.trim(),
    tron_api_url: settings.tron_api_url.trim().replace(/\/+$/, ''),
    tron_default_bandwidth_threshold: settings.tron_default_bandwidth_threshold,
    tron_default_energy_threshold: settings.tron_default_energy_threshold,
    tron_monitor_enabled: settings.tron_monitor_enabled,
    tron_poll_interval: settings.tron_poll_interval,
  };
}

function applySettings(settings: BotSettings) {
  supportsThresholds.value = thresholdFields.every(
    (field) => typeof settings[field] === 'string',
  );
  Object.assign(form, defaultThresholds, settings, {
    telegram_api_hash: '',
    tron_api_key_append: '',
  });
  loaded.value = editableSettings(form);
  telegramApiHashDirty.value = false;
}

const changes = computed<BotSettingsUpdate>(() => {
  if (!loaded.value) return {};
  const payload: BotSettingsUpdate = changedFields(
    loaded.value,
    editableSettings(form),
  );
  const newApiKeys = form.tron_api_key_append.trim();
  if (newApiKeys) payload.tron_api_key_append = newApiKeys;
  if (telegramApiHashDirty.value) {
    payload.telegram_api_hash = form.telegram_api_hash;
  }
  return payload;
});
const hasChanges = computed(() => Object.keys(changes.value).length > 0);

async function loadSettings() {
  if (loading.value || saving.value) return;
  loading.value = true;
  loadError.value = false;
  saveStatus.value = undefined;
  try {
    applySettings(await getBotSettingsApi());
  } catch {
    loadError.value = true;
  } finally {
    loading.value = false;
  }
}

async function saveSettings() {
  if (!hasChanges.value || loading.value || saving.value) return;
  saving.value = true;
  saveStatus.value = undefined;
  try {
    const payload = changes.value;
    const updated = await updateBotSettingsApi(payload);
    applySettings(updated);
    saveStatus.value = thresholdFields.some(
      (field) => payload[field] !== undefined && updated[field] !== payload[field],
    )
      ? 'thresholdMismatch'
      : 'saved';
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
    description="配置 Telegram 账号、TRON 只读监控与数据库连接"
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
        <Card :loading="loading" class="settings-section">
          <template #title>
            <div class="settings-section-heading">
              <span class="settings-section-icon">
                <KeyRound :size="19" aria-hidden="true" />
              </span>
              <div>
                <h2>Telegram API</h2>
                <p>用户账号登录凭据</p>
              </div>
            </div>
          </template>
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
              v-model:value="form.telegram_api_id"
              inputmode="numeric"
              placeholder="留空时使用 TELEGRAM_API_ID"
            />
          </FormItem>
          <FormItem label="Telegram API Hash" name="telegram_api_hash">
            <template #extra>
              {{ form.telegram_api_hash_preview || '未配置 API Hash' }}
            </template>
            <Input.Password
              v-model:value="telegramApiHashInput"
              :visibility-toggle="false"
              autocomplete="new-password"
              placeholder="仅写入；留空且未修改时保留现有配置"
            />
          </FormItem>
          <p class="settings-note">
            真实账号登录还需在服务端开启
            <code>ENABLE_TELEGRAM_ACCOUNT_NETWORK</code>。
          </p>
        </Card>

        <Card :loading="loading" class="settings-section">
          <template #title>
            <div class="settings-section-heading">
              <span class="settings-section-icon">
                <Settings2 :size="19" aria-hidden="true" />
              </span>
              <div>
                <h2>TRON 监控</h2>
                <p>轮询、资源阈值与数据来源</p>
              </div>
            </div>
          </template>
          <div class="settings-monitor-controls">
            <FormItem
              class="settings-monitor-toggle"
              label="启用 TRON 地址监控"
              name="tron_monitor_enabled"
            >
              <Switch
                v-model:checked="form.tron_monitor_enabled"
                aria-label="启用 TRON 地址监控"
              />
            </FormItem>
            <FormItem label="地址轮询间隔（秒）" name="tron_poll_interval">
              <InputNumber
                v-model:value="form.tron_poll_interval"
                :disabled="!form.tron_monitor_enabled"
                :min="5"
                :max="3600"
                :step="5"
                aria-label="地址轮询间隔（秒）"
                class="settings-interval"
              />
            </FormItem>
            <FormItem
              label="默认能量阈值"
              name="tron_default_energy_threshold"
              :rules="thresholdRules"
            >
              <Input
                v-model:value="form.tron_default_energy_threshold"
                :disabled="!supportsThresholds || loading || saving"
                inputmode="numeric"
              />
            </FormItem>
            <FormItem
              label="默认带宽阈值"
              name="tron_default_bandwidth_threshold"
              :rules="thresholdRules"
            >
              <Input
                v-model:value="form.tron_default_bandwidth_threshold"
                :disabled="!supportsThresholds || loading || saving"
                inputmode="numeric"
              />
            </FormItem>
            <p v-if="loaded && !supportsThresholds" class="settings-threshold-help">
              当前后端尚不支持默认资源阈值。请完成数据库迁移并重启新版后端，再刷新页面。
            </p>
            <p v-else class="settings-threshold-help">
              默认阈值仅用于新建地址订阅，不会覆盖已有订阅或用户自定义的阈值。可用量增减达到对应阈值时提醒，设为
              0 时任何非零变化都会触发提醒。
            </p>
          </div>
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
          <div v-if="loaded" class="settings-key-previews">
            <p class="settings-key-caption">{{ apiKeyStatus }}</p>
            <ul
              v-if="form.tron_api_key_previews.length > 0"
              class="settings-key-list"
            >
              <li
                v-for="(preview, index) in form.tron_api_key_previews"
                :key="`${preview}-${index}`"
              >
                <code>{{ preview }}</code>
              </li>
            </ul>
            <p
              v-if="form.tron_api_key_source === 'environment'"
              class="settings-key-caption"
            >
              首次保存新密钥后，监控将使用页面保存的密钥。
            </p>
          </div>
          <FormItem label="新增 TRON API Key" name="tron_api_key_append">
            <template #extra> 数据库以明文保存，请保护数据库和备份。 </template>
            <Input.TextArea
              v-model:value="form.tron_api_key_append"
              :auto-size="{ minRows: 3, maxRows: 6 }"
              placeholder="可选；多个 Key 请每行一个，或用逗号/分号分隔"
              spellcheck="false"
            />
          </FormItem>
        </Card>
      </div>
      <div v-if="loaded" class="settings-actions">
        <Alert
          v-if="saveStatus === 'thresholdMismatch'"
          class="settings-save-error"
          message="后端未确认新的资源阈值，请刷新后核对。"
          show-icon
          type="warning"
        />
        <Alert
          v-else-if="saveStatus === 'error'"
          class="settings-save-error"
          message="设置保存失败。修改仍在表单中，请重试。"
          show-icon
          type="error"
        />
        <p
          v-else-if="saveStatus === 'saved' && !hasChanges"
          class="settings-save-success"
          role="status"
        >
          设置已保存
        </p>
        <Space v-if="!loadError" class="settings-action-buttons" wrap>
          <Button :disabled="saving" @click="loadSettings">重新加载</Button>
          <Button
            html-type="submit"
            type="primary"
            :disabled="!hasChanges"
            :loading="saving"
          >
            保存设置
          </Button>
        </Space>
      </div>
    </Form>
    <RuntimeConnections />
  </ManagementPage>
</template>

<style scoped>
.settings-sections {
  display: grid;
  grid-template-columns: minmax(0, 4fr) minmax(0, 5fr);
  gap: clamp(0.75rem, 2vw, 1.4rem);
  align-items: start;
}

.settings-section-heading {
  display: flex;
  gap: 0.8rem;
  align-items: center;
}

.settings-section-heading h2 {
  margin: 0;
  font-size: 1rem;
  font-weight: 650;
  color: var(--bot-ink, inherit);
}

.settings-section-heading p {
  margin: 0.2rem 0 0;
  font-size: 0.8125rem;
  font-weight: 400;
  color: var(--bot-muted, var(--management-secondary));
}

.settings-section-icon {
  display: grid;
  flex: 0 0 2.35rem;
  place-items: center;
  width: 2.35rem;
  height: 2.35rem;
  color: var(--bot-accent, var(--management-focus));
  background: var(--bot-canvas, var(--management-canvas));
  border: 1px solid var(--bot-border, var(--management-divider));
  border-radius: 0.45rem;
}

.settings-section :deep(.ant-form-item) {
  margin-block-end: 1rem;
}

.settings-section :deep(.ant-form-item-extra) {
  margin-block-start: 0.36rem;
  color: var(--bot-muted, var(--management-secondary));
  overflow-wrap: anywhere;
}

.settings-key-previews {
  display: grid;
  gap: 0.36rem;
  margin-block-end: 0.8rem;
}

.settings-key-caption {
  margin: 0;
  color: var(--bot-muted, var(--management-secondary));
}

.settings-key-list {
  padding: 0.45rem 0.75rem;
  margin: 0;
  overflow-wrap: anywhere;
  list-style: disc inside;
  background: var(--bot-canvas, var(--management-canvas));
  border: 1px solid var(--bot-border, var(--management-divider));
  border-radius: 0.45rem;
}

.settings-note {
  padding: 0.8rem;
  margin: 0;
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--bot-muted, var(--management-secondary));
  overflow-wrap: anywhere;
  background: var(--bot-canvas, var(--management-canvas));
  border: 1px solid var(--bot-border, var(--management-divider));
  border-radius: 0.45rem;
}

.settings-monitor-controls {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0.8rem;
  padding-block-end: 0.9rem;
  margin-block-end: 1rem;
  border-block-end: 1px solid var(--bot-border, var(--management-divider));
}

.settings-monitor-controls :deep(.ant-form-item) {
  margin-block-end: 0;
}

.settings-threshold-help {
  grid-column: 1 / -1;
  margin: 0;
  color: var(--bot-muted, var(--management-secondary));
}

.settings-interval {
  width: 100%;
}

.settings-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: center;
  padding: 0.8rem 1rem;
  margin-block-start: 1.25rem;
  background: var(--bot-surface, var(--management-surface));
  border: 1px solid var(--bot-border, var(--management-divider));
  border-radius: 0.5rem;
}

.settings-save-error {
  min-width: 0;
}

.settings-save-success {
  margin: 0;
  color: var(--bot-accent, var(--management-focus));
}

.settings-action-buttons {
  margin-inline-start: auto;
}

@container (max-width: 48rem) {
  .settings-sections {
    grid-template-columns: minmax(0, 1fr);
  }
}

@container (max-width: 22rem) {
  .settings-monitor-controls {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
