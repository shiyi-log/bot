<script lang="ts" setup>
import type { CommerceCurrency } from '#/api/commerce';
import type {
  CommerceCdkKind,
  ProductCdkGeneration,
  RechargeCdkGeneration,
} from '#/api/commerce-cdks';
import type { CommerceProduct } from '#/api/commerce-products';

import {
  computed,
  onBeforeUnmount,
  reactive,
  shallowRef,
  useTemplateRef,
  watch,
} from 'vue';

import {
  Alert,
  Button,
  Input,
  message,
  Modal,
  Popconfirm,
  Select,
  Spin,
} from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import {
  generateProductCdksApi,
  generateRechargeCdksApi,
} from '#/api/commerce-cdks';
import { useAuthStore } from '#/store';

import CdkCodeList from './cdk-code-list.vue';
import { pendingCdk } from './cdk-pending';
import { isCommerceAmount } from './commerce-amount';
import { createRequestId } from './commerce-request-id';

const props = defineProps<{
  bot: number;
  telegramBotId: null | string;
  kind: CommerceCdkKind;
  product?: Pick<CommerceProduct, 'bot' | 'id' | 'name'>;
  verifyOnly?: boolean;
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
const slot = pendingCdk(
  viewer,
  target.bot,
  target.telegramBotId,
  target.product,
);
const restored = slot.read();
const cannotSave =
  '无法保存或核实发码请求编号。请检查当前标签页的会话存储后重新打开。';
const storageError = shallowRef(
  restored === undefined
    ? cannotSave
    : props.verifyOnly && !restored
      ? '待核查编号已变化，请关闭并重新打开。'
      : '',
);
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
});
const expiryInput = useTemplateRef<HTMLInputElement>('expiryInput');
const loading = shallowRef(false);
const error = shallowRef('');
const uncertain = shallowRef(Boolean(restored));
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
const requestToCheck = computed(() => restored || submitted.value?.request_id);
const canAcknowledge = computed(
  () =>
    uncertain.value &&
    current.value &&
    auth.can('commerce.orders.read') &&
    checked.value !== undefined &&
    !slot.busy() &&
    !loading.value,
);
const batch = shallowRef<number>();
const locked = computed(
  () =>
    loading.value ||
    uncertain.value ||
    !!storageError.value ||
    props.verifyOnly,
);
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
  return '';
});
const title = computed(() =>
  restored
    ? '核对上次请求'
    : props.kind === 'product'
      ? '生成商品码'
      : '生成充值码',
);

function close() {
  if (!loading.value) emit('close');
}

function clearPending(id: string) {
  if (slot.clear(id)) return true;
  storageError.value = '未能清除待核查编号，请保留原编号，关闭并重新核对。';
  return false;
}

function acknowledge() {
  if (!active || !canAcknowledge.value || !requestToCheck.value) return;
  if (clearPending(requestToCheck.value)) close();
}

async function generate() {
  if (!active || !current.value || locked.value || codes.value.length) return;
  if (validation.value || !props.telegramBotId) {
    error.value = validation.value;
    return;
  }
  // 未填完日期时浏览器也会返回空字符串，只有原生校验通过的空值才表示永久有效。
  const input = expiryInput.value;
  if (!input || input.validity.badInput || !input.validity.valid) {
    error.value = '请填写完整的过期时间，或清空以生成永久码。';
    return;
  }
  const expiresAt = input.value ? new Date(input.value) : null;
  if (
    expiresAt &&
    (!Number.isFinite(expiresAt.getTime()) || expiresAt.getTime() <= Date.now())
  ) {
    error.value = '过期时间须晚于当前时间。';
    return;
  }
  const common = {
    bot: props.bot,
    telegram_bot_id: props.telegramBotId,
    count: Number(draft.count),
    request_id: createRequestId(),
    ...(expiresAt ? { expires_at: expiresAt.toISOString() } : {}),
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
  if (!slot.reserve(payload.request_id, uncertain.value)) {
    storageError.value = cannotSave;
    return;
  }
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
    clearPending(payload.request_id);
  } catch (cause) {
    if (!active || !current.value) return;
    const status = cause instanceof BotApiError ? cause.status : undefined;
    if (!uncertain.value && [400, 403, 404].includes(status ?? 0)) {
      clearPending(payload.request_id);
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
    slot.finish();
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
    <Alert
      v-if="storageError"
      class="mb-3"
      show-icon
      type="error"
      :message="storageError"
    />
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
    <div v-else-if="uncertain && requestToCheck" class="cdk-form">
      <Alert
        show-icon
        type="warning"
        :message="
          error ||
          (restored
            ? '上次发码结果待核查。此处只查询原批次，不会重新发码。'
            : '正在重试原请求…')
        "
      />
      <div>
        <template v-if="submitted">本次申请 {{ submitted.count }} 个</template>
        <template v-if="submitted && 'amount' in submitted">
          · 每个 {{ submitted.amount }} {{ submitted.currency }}</template
        >
        <span v-if="checked">
          · 已查到
          {{ checked }} 个。明文无法找回，重新生成前请先作废未发出的码。</span
        >
      </div>
      <Spin v-if="slot.busy()" tip="正在等待上次请求结束" />
      <CdkCodeList
        v-else-if="auth.can('commerce.orders.read')"
        :bot="bot"
        :telegram-bot-id="telegramBotId"
        :product-id="product?.id"
        :request-id="requestToCheck"
        @checked="checked = $event"
      />
      <p v-else class="break-all">请求编号 {{ requestToCheck }}</p>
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
          ref="expiryInput"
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
        codes.length ? '完成' : uncertain ? '稍后核对' : '取消'
      }}</Button>
      <Popconfirm
        v-if="canAcknowledge"
        :title="
          checked
            ? '清除本页标记不会作废兑换码。已核对原批次并处理未发出的码？'
            : '未查到记录时，原请求仍可能在处理中。已确认无需继续核查？'
        "
        ok-text="确认清除"
        cancel-text="取消"
        @confirm="acknowledge"
      >
        <Button>已核对</Button>
      </Popconfirm>
      <Button
        v-if="
          submitted && !storageError && (canRetry || (uncertain && loading))
        "
        :loading="loading"
        @click="submit"
        >重试原请求</Button
      >
      <Button
        v-else-if="!codes.length && !uncertain && !storageError && !verifyOnly"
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
