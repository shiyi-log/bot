<script lang="ts" setup>
import type { CommerceCurrency } from '#/api/commerce';
import type {
  CommerceCdkKind,
  ProductCdkGeneration,
  RechargeCdkGeneration,
} from '#/api/commerce-cdks';
import type { CommerceProduct } from '#/api/commerce-products';

import { computed, onBeforeUnmount, reactive, shallowRef, watch } from 'vue';

import { Alert, Button, Input, message, Modal, Select } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import {
  generateProductCdksApi,
  generateRechargeCdksApi,
} from '#/api/commerce-cdks';
import { useAuthStore } from '#/store';

import CdkCodeList from './cdk-code-list.vue';
import { isCommerceAmount } from './commerce-amount';
import { createRequestId } from './commerce-request-id';

const props = defineProps<{
  bot: number;
  telegramBotId: null | string;
  kind: CommerceCdkKind;
  product?: Pick<CommerceProduct, 'bot' | 'id' | 'name'>;
}>();
const emit = defineEmits<{
  close: [];
}>();

const auth = useAuthStore();
const viewer = auth.session?.user?.id;
const target = {
  bot: props.bot,
  telegramBotId: props.telegramBotId,
  kind: props.kind,
  product: props.product?.id,
};
let active = true;
const allowed = computed(
  () =>
    auth.session?.user?.id === viewer &&
    auth.can(
      props.kind === 'product' ? 'commerce.products.manage' : 'commerce.orders',
    ),
);
const current = computed(
  () =>
    active &&
    allowed.value &&
    props.bot === target.bot &&
    props.telegramBotId === target.telegramBotId &&
    props.kind === target.kind &&
    props.product?.id === target.product,
);
const draft = reactive({
  amount: '',
  count: '1',
  currency: 'USDT' as CommerceCurrency,
  expiresAt: '',
});
const loading = shallowRef(false);
const error = shallowRef('');
const uncertain = shallowRef(false);
const conflict = shallowRef(false);
const checked = shallowRef<number>();
const canRetry = computed(
  () =>
    uncertain.value &&
    auth.can('commerce.orders.read') &&
    !conflict.value &&
    checked.value === 0,
);
const submitted = shallowRef<ProductCdkGeneration | RechargeCdkGeneration>();
const batch = shallowRef<number>();
const locked = computed(() => loading.value || uncertain.value);
const codes = shallowRef<string[]>([]);
const validation = computed(() => {
  if (!current.value) return '当前账号无权生成兑换码。';
  if (!props.telegramBotId) return '请先绑定机器人身份。';
  if (!/^[1-9]\d{0,2}$/.test(draft.count) || Number(draft.count) > 500) {
    return '生成数量应为 1 至 500 的整数。';
  }
  if (props.kind === 'product' && props.product?.bot !== props.bot)
    return '未选择商品。';
  if (props.kind === 'recharge' && !isCommerceAmount(draft.amount.trim())) {
    return '充值金额须大于零且不超过 9223372036854.775807，最多保留六位小数。';
  }
  if (draft.expiresAt) {
    const expiry = new Date(draft.expiresAt).getTime();
    if (!Number.isFinite(expiry) || expiry <= Date.now()) {
      return '过期时间须晚于当前时间。';
    }
  }
  return '';
});
const title = computed(() =>
  props.kind === 'product' ? '生成商品码' : '生成充值码',
);

function close() {
  if (!loading.value) emit('close');
}

async function generate() {
  if (!active || !current.value || locked.value || codes.value.length) return;
  if (validation.value || !props.telegramBotId) {
    error.value = validation.value;
    return;
  }
  const common = {
    bot: props.bot,
    telegram_bot_id: props.telegramBotId,
    count: Number(draft.count),
    request_id: createRequestId(),
    ...(draft.expiresAt
      ? { expires_at: new Date(draft.expiresAt).toISOString() }
      : {}),
  };
  submitted.value =
    props.kind === 'product'
      ? { ...common, product: props.product!.id }
      : { ...common, amount: draft.amount.trim(), currency: draft.currency };
  await submit();
}

async function submit() {
  const payload = submitted.value;
  if (
    !active ||
    !current.value ||
    loading.value ||
    !payload ||
    codes.value.length
  )
    return;
  // 超时后只能在原请求的掩码列表为空时重放。不改变请求号、期限、金额或目标。
  if (uncertain.value && !canRetry.value) return;
  error.value = '';
  loading.value = true;
  checked.value = undefined;
  try {
    const issued =
      'product' in payload
        ? await generateProductCdksApi(payload)
        : await generateRechargeCdksApi(payload);
    if (!active || !current.value) return;
    if (
      issued.kind !== props.kind ||
      issued.count !== payload.count ||
      !Array.isArray(issued.codes) ||
      issued.codes.length !== issued.count ||
      !issued.codes.every((code) => /^BOT-[0-9A-F]{48}$/.test(code))
    )
      throw new Error('生成结果与请求不一致');
    codes.value = issued.codes;
    batch.value = issued.batch;
    uncertain.value = false;
  } catch (cause) {
    if (!active || !current.value) return;
    const status = cause instanceof BotApiError ? cause.status : undefined;
    if (!uncertain.value && [400, 403, 404].includes(status ?? 0)) {
      error.value = botApiErrorMessage(cause, '生成被拒绝，请核对参数及权限。');
      submitted.value = undefined;
      return;
    }
    conflict.value = [400, 403, 404, 409].includes(status ?? 0);
    uncertain.value = true;
    error.value = botApiErrorMessage(
      cause,
      '生成结果暂时无法确认。请先核对当前请求，避免重复生成。',
    );
  } finally {
    loading.value = false;
  }
}

async function copyCodes() {
  if (!current.value || !codes.value.length) return;
  try {
    await navigator.clipboard.writeText(codes.value.join('\n'));
    message.success('兑换码已复制');
  } catch {
    error.value = '复制失败，请手动选中并保存兑换码。';
  }
}

watch(current, (valid) => {
  if (!valid) {
    active = false;
    codes.value = [];
    emit('close');
  }
});
onBeforeUnmount(() => {
  active = false;
  codes.value = [];
});
</script>

<template>
  <Modal
    v-if="current"
    open
    :title="title"
    :width="uncertain ? 980 : 560"
    :closable="!loading"
    :keyboard="!loading"
    :mask-closable="false"
    @cancel="close"
  >
    <p class="mb-3 break-all">
      机器人 #{{ bot }} · Telegram ID {{ telegramBotId ?? '未绑定' }}
      <template v-if="kind === 'product'">
        · {{ product?.name }} #{{ product?.id }}</template
      >
    </p>
    <div v-if="codes.length" class="cdk-result">
      <Alert
        show-icon
        type="warning"
        message="明文兑换码只显示这一次，请先复制并妥善保存。关闭后无法再次查看。"
      />
      <p class="break-all">
        批次 #{{ batch }} · 请求编号 {{ submitted?.request_id }}
      </p>
      <Alert v-if="error" show-icon type="warning" :message="error" />
      <label class="cdk-label" for="issued-codes">一次性兑换码</label>
      <textarea
        id="issued-codes"
        class="cdk-codes"
        aria-label="一次性兑换码"
        readonly
        :value="codes.join('\n')"
        rows="12"
      />
      <Button @click="copyCodes">复制全部</Button>
    </div>
    <div v-else-if="uncertain && submitted" class="cdk-form">
      <Alert show-icon type="warning" :message="error || '正在重试原请求…'" />
      <div>
        本次申请 {{ submitted.count }} 个
        <template v-if="'amount' in submitted">
          · 每个 {{ submitted.amount }} {{ submitted.currency }}</template
        >
        <span v-if="checked">
          · 已查到
          {{ checked }} 个。明文无法找回，重新生成前请先作废未发出的码。</span
        >
      </div>
      <CdkCodeList
        v-if="!loading && auth.can('commerce.orders.read')"
        :bot="bot"
        :telegram-bot-id="telegramBotId"
        :product-id="product?.id"
        :request-id="submitted.request_id"
        @checked="checked = $event"
      />
      <p v-else class="break-all">请求编号 {{ submitted.request_id }}</p>
    </div>
    <div v-else class="cdk-form">
      <div class="cdk-field">
        <label for="cdk-count">生成数量</label>
        <Input
          id="cdk-count"
          v-model:value="draft.count"
          :disabled="locked"
          aria-label="生成数量"
          inputmode="numeric"
          class="w-full"
        />
        <span class="cdk-hint">每次最多生成 500 个</span>
      </div>
      <template v-if="kind === 'recharge'">
        <div class="cdk-field">
          <label for="cdk-currency">充值币种</label>
          <Select
            :disabled="locked"
            id="cdk-currency"
            v-model:value="draft.currency"
            aria-label="充值币种"
            :options="[
              { label: 'USDT', value: 'USDT' },
              { label: 'TRX', value: 'TRX' },
            ]"
          />
        </div>
        <div class="cdk-field">
          <label for="cdk-amount">单个充值金额</label>
          <Input
            :disabled="locked"
            id="cdk-amount"
            v-model:value="draft.amount"
            aria-label="单个充值金额"
            inputmode="decimal"
            placeholder="例如 20.50"
          />
        </div>
      </template>
      <div class="cdk-field">
        <label for="cdk-expiry">过期时间</label>
        <input
          :disabled="locked"
          id="cdk-expiry"
          v-model="draft.expiresAt"
          aria-label="过期时间"
          class="cdk-date"
          type="datetime-local"
        />
        <span class="cdk-hint">按设备本地时间填写，留空表示永不过期</span>
      </div>
      <Alert
        v-if="error"
        class="mt-4"
        show-icon
        type="warning"
        :message="error"
      />
    </div>
    <template #footer>
      <Button :disabled="loading" @click="close">{{
        codes.length ? '完成' : '取消'
      }}</Button>
      <Button
        v-if="canRetry || (uncertain && loading)"
        :loading="loading"
        @click="submit"
        >重试原请求</Button
      >
      <Button
        v-else-if="!codes.length && !uncertain"
        type="primary"
        :disabled="!allowed || !telegramBotId"
        :loading="loading"
        @click="generate"
      >
        生成并显示一次
      </Button>
    </template>
  </Modal>
</template>

<style scoped>
.cdk-form {
  display: grid;
  gap: 1rem;
}

.cdk-form p {
  margin: 0;
}

.cdk-field {
  display: grid;
  gap: 0.375rem;
}

.cdk-field label,
.cdk-label {
  font-weight: 600;
}

.cdk-hint {
  color: var(--bot-muted);
  font-size: 0.8125rem;
}

.cdk-date {
  min-height: 2rem;
  padding-inline: 0.5rem;
  border: 1px solid var(--bot-border);
  border-radius: 0.375rem;
  background: var(--bot-background);
  color: inherit;
}

.cdk-result {
  display: grid;
  gap: 1rem;
}

.cdk-codes {
  width: 100%;
  resize: vertical;
  padding: 0.75rem;
  border: 1px solid var(--bot-border);
  border-radius: 0.375rem;
  background: var(--bot-raised);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  overflow-wrap: anywhere;
}
</style>
