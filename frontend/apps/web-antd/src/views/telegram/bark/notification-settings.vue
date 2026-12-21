<script lang="ts" setup>
import type {
  BarkContentMode,
  NotificationSettingsUpdate,
  TelegramUser,
  UserNotificationSettings,
} from '#/api/telegram-directory';

import { computed, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue';

import {
  Alert,
  Button,
  Input,
  message,
  Modal,
  Spin,
  Switch,
  Tag,
} from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import {
  getUserNotificationSettingsApi,
  updateUserNotificationSettingsApi,
} from '#/api/telegram-directory';
import { useAuthStore } from '#/store';

import { changedFields } from '../changed-fields';
import BarkContent from './bark-content.vue';

const props = defineProps<{ user: TelegramUser }>();
const emit = defineEmits<{ close: [] }>();

const categoryNames: Record<
  keyof UserNotificationSettings['switches'],
  string
> = {
  transfer: 'TRX / USDT 转账',
  trc10: 'TRC10 转账',
  resource: '能量与带宽',
  authorization: '合约授权与取消',
  permission: '账户权限变更',
  usdt_freeze: 'USDT 冻结预警与结果',
  private: '私聊第三方提醒',
};
const controls = {
  transfer_enabled: '转账监听',
  resource_enabled: '资源监听',
  incoming_only: '仅提醒入账',
};
const thresholds = [
  { key: 'trx_threshold', label: 'TRX 阈值', amount: true },
  { key: 'usdt_threshold', label: 'USDT 阈值', amount: true },
  { key: 'energy_threshold', label: '能量阈值', amount: false },
  { key: 'bandwidth_threshold', label: '带宽阈值', amount: false },
] as const;

const lifetime = new AbortController();
const auth = useAuthStore();
const initial = shallowRef<UserNotificationSettings>();
const draft = ref<UserNotificationSettings>();
const barkMode = shallowRef<BarkContentMode>('private');
const savedBark = computed(() =>
  auth.moduleEnabled('bark') && auth.moduleEnabled('accounts')
    ? initial.value?.bark_content
    : undefined,
);
const loading = shallowRef(false);
const saving = shallowRef(false);
const stale = shallowRef(false);
const error = shallowRef('');
const locked = computed(() => saving.value || loading.value || stale.value);

function thresholdError(raw: string, amount: boolean) {
  const value = raw.trim();
  const max = '9223372036854775807';
  if (!amount) {
    return /^\d{1,19}$/u.test(value) && value.padStart(19, '0') <= max
      ? ''
      : `请输入 0 至 ${max} 之间的整数。`;
  }
  if (
    !/^(?:\d{1,19}(?:\.\d{0,6})?|\.\d{1,6})$/u.test(value) ||
    !/[1-9]/u.test(value)
  ) {
    return '请输入正数，最多保留 6 位小数。';
  }
  // 换算为最小单位后按等长字符串比较，保留大额转账的六位小数。
  const [whole = '', fraction = ''] = value.split('.');
  return whole.padStart(19, '0') + fraction.padEnd(6, '0') <=
    max.padStart(25, '0')
    ? ''
    : '金额不能超过 9223372036854.775807。';
}

const invalid = computed(() =>
  draft.value?.subscriptions.some((row) =>
    thresholds.some(({ key, amount }) => thresholdError(row[key], amount)),
  ),
);

function editable(row: UserNotificationSettings['subscriptions'][number]) {
  return {
    transfer_enabled: row.transfer_enabled,
    resource_enabled: row.resource_enabled,
    incoming_only: row.incoming_only,
    trx_threshold: row.trx_threshold.trim(),
    usdt_threshold: row.usdt_threshold.trim(),
    energy_threshold: row.energy_threshold.trim(),
    bandwidth_threshold: row.bandwidth_threshold.trim(),
  };
}

const changes = computed<NotificationSettingsUpdate | undefined>(() => {
  const saved = initial.value;
  if (!saved || !draft.value) return;
  const switches = changedFields(saved.switches, draft.value.switches);
  const subscriptions = draft.value.subscriptions.flatMap((row) => {
    const original = saved.subscriptions.find((item) => item.id === row.id);
    if (!original) return [];
    const patch = changedFields(editable(original), editable(row));
    return Object.keys(patch).length > 0 ? [{ id: row.id, ...patch }] : [];
  });
  const changedSwitches = Object.keys(switches).length > 0;
  // 有待确认的选项时，选回当前模式并保存表示撤销申请。
  const bark = savedBark.value;
  const changedBark = bark && barkMode.value !== (bark.pending ?? bark.mode);
  if (!changedSwitches && !changedBark && subscriptions.length === 0) return;
  return {
    revision: saved.revision,
    ...(changedBark && { bark_content: barkMode.value }),
    ...(changedSwitches && { switches }),
    ...(subscriptions.length > 0 && { subscriptions }),
  };
});

async function load() {
  if (loading.value || saving.value) return;
  loading.value = true;
  error.value = '';
  try {
    const data = await getUserNotificationSettingsApi(
      props.user.id,
      props.user.bot,
      lifetime.signal,
    );
    if (lifetime.signal.aborted) return;
    initial.value = data;
    draft.value = structuredClone(data);
    barkMode.value =
      data.bark_content?.pending ?? data.bark_content?.mode ?? 'private';
    stale.value = false;
  } catch (error_) {
    error.value = botApiErrorMessage(error_, '通知参数加载失败，请重试。');
  } finally {
    loading.value = false;
  }
}

async function save() {
  if (locked.value || invalid.value || !changes.value) return;
  saving.value = true;
  error.value = '';
  try {
    const patch = changes.value;
    const updated = await updateUserNotificationSettingsApi(
      props.user.id,
      props.user.bot,
      patch,
    );
    if (lifetime.signal.aborted) return;
    message.success(
      patch.bark_content && updated.bark_content?.pending
        ? '推送内容已保存，等待本人在 /bark 确认'
        : '通知参数已保存',
    );
    emit('close');
  } catch (error_) {
    stale.value = error_ instanceof BotApiError && error_.status === 409;
    error.value = stale.value
      ? '通知设置或机器人身份已变化。重新加载会替换当前草稿，请核对后再修改。'
      : botApiErrorMessage(error_, '未能确认保存结果，请重试或重新打开核对。');
  } finally {
    saving.value = false;
  }
}

onMounted(load);
onBeforeUnmount(() => lifetime.abort());
</script>

<template>
  <Modal
    open
    centered
    title="通知参数"
    :width="660"
    :closable="!saving"
    :keyboard="!saving"
    :mask-closable="false"
    @cancel="emit('close')"
  >
    <p class="mb-4 break-words text-sm">
      {{ user.bot_name }} · 用户 {{ user.telegram_id }}
      {{ user.username ? `@${user.username}` : '' }}
    </p>
    <Spin v-if="loading" class="block py-12" />
    <div v-else-if="draft" class="max-h-[60dvh] overflow-y-auto pr-2">
      <h3 class="mb-3 font-semibold">通知类别</h3>
      <div class="grid gap-x-8 gap-y-3 sm:grid-cols-2">
        <div
          v-for="(label, key) in categoryNames"
          :key="key"
          class="flex items-center justify-between"
        >
          {{ label }}
          <Switch
            v-model:checked="draft.switches[key]"
            :disabled="locked"
            :aria-label="label"
          />
        </div>
      </div>
      <p class="my-4 text-sm text-muted-foreground">
        与机器人 /notifications
        同步。重新开启后只提醒新事件。私聊提醒仅使用用户已授权的渠道。
      </p>

      <BarkContent
        v-if="savedBark !== undefined"
        v-model="barkMode"
        :settings="savedBark"
        :disabled="locked"
      />

      <h3 class="border-t pt-4 font-semibold">
        地址监听（{{ draft.subscriptions.length }}）
      </h3>
      <p
        v-if="draft.subscriptions.length === 0"
        class="mt-2 text-muted-foreground"
      >
        该用户尚未在此机器人订阅地址，仍可设置通知类别。
      </p>
      <p v-else class="mt-2 text-sm text-muted-foreground">
        转账金额最多 6 位小数。能量、带宽按增减量提醒，设为 0
        时任何非零变化都会提醒。
      </p>
      <section
        v-for="(row, index) in draft.subscriptions"
        :key="row.id"
        class="mt-3 rounded-lg border p-4"
        :aria-label="row.address"
      >
        <h4 class="break-all font-mono text-sm">{{ row.address }}</h4>
        <Tag v-if="!row.address_enabled" class="mt-2" color="warning">
          地址已停用，暂时不能恢复监听
        </Tag>
        <div class="my-3 flex flex-wrap gap-x-6 gap-y-2">
          <div
            v-for="(label, key) in controls"
            :key="key"
            class="flex items-center gap-2"
          >
            {{ label }}
            <Switch
              v-model:checked="row[key]"
              :aria-label="label"
              :disabled="
                locked ||
                (!row.address_enabled &&
                  key !== 'incoming_only' &&
                  !initial?.subscriptions[index]?.[key])
              "
            />
          </div>
        </div>
        <div class="grid gap-3 sm:grid-cols-2">
          <label
            v-for="{ key, label, amount } in thresholds"
            :key="key"
            class="grid gap-1"
          >
            {{ label }}
            <Input
              v-model:value="row[key]"
              :aria-label="label"
              :inputmode="amount ? 'decimal' : 'numeric'"
              :disabled="locked"
              :status="thresholdError(row[key], amount) ? 'error' : undefined"
            />
            <span
              v-if="thresholdError(row[key], amount)"
              class="text-sm text-destructive"
              role="alert"
            >
              {{ thresholdError(row[key], amount) }}
            </span>
          </label>
        </div>
      </section>
    </div>
    <Alert v-if="error" class="mt-3" :message="error" show-icon type="error" />
    <template #footer>
      <Button :disabled="saving" @click="emit('close')">取消</Button>
      <Button
        v-if="stale || !draft"
        :loading="loading"
        type="primary"
        @click="load"
      >
        重新加载
      </Button>
      <Button
        v-else
        :disabled="loading || !changes || invalid"
        :loading="saving"
        type="primary"
        @click="save"
      >
        保存
      </Button>
    </template>
  </Modal>
</template>
