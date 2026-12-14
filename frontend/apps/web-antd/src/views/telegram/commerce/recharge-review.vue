<script setup lang="ts">
import type {
  ReviewChoice,
  ReviewOptions,
} from '#/api/commerce-recharge-review';
import type { CommerceRecharge } from '#/api/commerce-recharges';

import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';

import {
  Alert,
  Button,
  Checkbox,
  Input,
  Radio,
  RadioGroup,
} from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';
import {
  getReviewOptionsApi,
  submitReviewApi,
} from '#/api/commerce-recharge-review';
import { useAuthStore } from '#/store';

import { formatCommerceTime } from './commerce-display';

const props = defineProps<{ record: CommerceRecharge }>();
const emit = defineEmits<{ busyChange: [boolean]; reviewed: [] }>();
const auth = useAuthStore();
const eligible = computed(
  () =>
    auth.can('commerce.recharges') &&
    auth.can('commerce.review') &&
    props.record.is_automatic === false &&
    props.record.status === 'pending' &&
    Boolean(props.record.tx_id),
);
const options = shallowRef<ReviewOptions>();
const index = shallowRef('');
const receipts = computed(
  () =>
    options.value?.receipts.filter(
      (event) =>
        !options.value?.historical_lookup ||
        String(event.event_index) === index.value,
    ) ?? [],
);
const selection = shallowRef<string>();
const selected = computed(() =>
  receipts.value.find(
    (event) => selection.value && event.snapshot === selection.value,
  ),
);
const validIndex = computed(
  () =>
    /^(?:0|[1-9]\d{0,9})$/.test(index.value) &&
    Number(index.value) <= 2_147_483_647,
);
const choice = shallowRef<ReviewChoice>();
const verified = shallowRef(false);
const saving = shallowRef(false);
const loading = shallowRef(false);
const error = shallowRef('');
const submitted = shallowRef(false);
const lifetime = new AbortController();

function matchesOrder(data: ReviewOptions) {
  const target = props.record;
  return (
    data.bot === target.bot &&
    data.order_number === target.order_number &&
    data.telegram_bot_id === target.telegram_bot_id &&
    data.telegram_user_id === target.telegram_user_id &&
    data.tx_id === target.tx_id &&
    data.receiving_address === target.receiving_address &&
    data.receipts.every(
      (receipt) => receipt.to_address === target.receiving_address,
    )
  );
}

async function load(eventIndex?: number) {
  if (!eligible.value || loading.value || choice.value || submitted.value)
    return;
  loading.value = true;
  error.value = '';
  selection.value = undefined;
  try {
    const data = await getReviewOptionsApi(
      props.record,
      lifetime.signal,
      eventIndex,
    );
    if (lifetime.signal.aborted) return;
    if (
      !matchesOrder(data) ||
      data.receipts.some(
        (row) => eventIndex !== undefined && eventIndex !== row.event_index,
      )
    ) {
      error.value = '凭证与当前申请不一致，请刷新进度后核对。';
      options.value = undefined;
      return;
    }
    options.value = data;
  } catch (error_) {
    if (lifetime.signal.aborted) return;
    options.value = undefined;
    error.value = botApiErrorMessage(
      error_,
      '扫块凭证加载失败，请稍后重新核验。',
    );
  } finally {
    loading.value = false;
  }
}

function stage(decision?: ReviewChoice['decision']) {
  if (saving.value || loading.value) return;
  const receipt = selected.value;
  if (decision === 'confirm' && receipt) {
    choice.value = {
      decision,
      event_index: receipt.event_index,
      snapshot: receipt.snapshot,
    };
  } else if (decision === 'reject' && options.value) {
    choice.value = { decision, snapshot: options.value.snapshot };
  } else {
    choice.value = undefined;
  }
  verified.value = false;
  emit('busyChange', Boolean(choice.value));
}

async function submit() {
  const decision = choice.value;
  const order = props.record;
  if (
    !eligible.value ||
    saving.value ||
    submitted.value ||
    !verified.value ||
    !decision ||
    !options.value ||
    !matchesOrder(options.value)
  )
    return;

  // 无论响应是否到达，提交后都要重新读取订单，避免继续使用原凭证。
  submitted.value = true;
  saving.value = true;
  try {
    const result = await submitReviewApi(order, decision);
    if (lifetime.signal.aborted) return;
    if (
      result.bot !== order.bot ||
      result.order_number !== order.order_number ||
      result.status !==
        (decision.decision === 'confirm' ? 'credited' : 'rejected')
    )
      throw new Error('审核响应与提交内容不一致');
  } catch (error_) {
    if (!lifetime.signal.aborted)
      error.value = botApiErrorMessage(
        error_,
        '未能确认审核结果，请刷新进度后核对。',
      );
  } finally {
    saving.value = false;
    if (!lifetime.signal.aborted) stage();
  }
  if (!lifetime.signal.aborted && !error.value) emit('reviewed');
}

watch(eligible, (allowed) => {
  if (!allowed) stage();
});
onBeforeUnmount(() => lifetime.abort());
</script>

<template>
  <section
    v-if="eligible"
    class="mt-4 space-y-3 border-t pt-4"
    aria-label="历史申请审核"
  >
    <Alert v-if="error" type="error" show-icon :message="error" />
    <template v-if="choice">
      <Alert
        type="warning"
        show-icon
        :message="
          choice.decision === 'confirm' && selected
            ? `将凭证索引 ${selected.event_index} 的 ${selected.amount} ${selected.currency} 记入用户 ${record.telegram_user_id} 的储值余额。`
            : `拒绝用户 ${record.telegram_user_id} 的申请，本单将结束审核，余额不变。`
        "
      />
      <Checkbox v-model:checked="verified" :disabled="saving">
        {{
          choice.decision === 'confirm'
            ? '我已核验链上实际到账及申请人归属'
            : '我已核对申请信息，确认拒绝本次申请'
        }}
      </Checkbox>
      <div class="flex flex-wrap gap-2">
        <Button :disabled="saving" @click="stage()">返回核对</Button>
        <Button
          type="primary"
          :danger="choice.decision === 'reject'"
          :disabled="!verified"
          :loading="saving"
          @click="submit"
        >
          {{ choice.decision === 'confirm' ? '确认入账' : '确认拒绝' }}
        </Button>
      </div>
    </template>
    <template v-else-if="!submitted">
      <Button v-if="!options" :loading="loading" @click="load()">
        审核到账申请
      </Button>
      <template v-else>
        <strong>扫块凭证</strong>
        <div v-if="options.historical_lookup" class="flex flex-wrap gap-2">
          <Input
            v-model:value="index"
            aria-label="历史合约索引"
            placeholder="输入历史合约索引"
            inputmode="numeric"
            class="w-44"
            :disabled="loading"
            @input="selection = undefined"
          />
          <Button
            :loading="loading"
            :disabled="!validIndex"
            @click="load(Number(index))"
          >
            查找凭证
          </Button>
        </div>
        <RadioGroup
          v-if="receipts.length > 0"
          v-model:value="selection"
          class="flex flex-col gap-3"
          :disabled="loading"
        >
          <Radio
            v-for="receipt in receipts"
            :key="receipt.snapshot"
            :value="receipt.snapshot"
            class="break-all"
          >
            <strong>{{ receipt.amount }} {{ receipt.currency }}</strong>
            · 索引 {{ receipt.event_index }} · 区块 {{ receipt.block_number }}
            <span v-if="receipt.block_timestamp">
              · {{ formatCommerceTime(receipt.block_timestamp) }}
            </span>
            <span class="block">付款地址 {{ receipt.from_address }}</span>
            <span class="block">收款地址 {{ receipt.to_address }}</span>
            <span v-if="receipt.contract_address" class="block">
              合约地址 {{ receipt.contract_address }}
            </span>
          </Radio>
        </RadioGroup>
        <p v-else class="text-muted-foreground">
          {{
            options.historical_lookup
              ? '请按已核验的历史合约索引查找转账。'
              : '暂无匹配的扫块凭证，无法确认入账。'
          }}
        </p>
        <div class="flex flex-wrap gap-2">
          <Button danger :disabled="loading" @click="stage('reject')">
            拒绝申请
          </Button>
          <Button
            type="primary"
            :disabled="!selected || loading"
            @click="stage('confirm')"
          >
            核对入账
          </Button>
        </div>
      </template>
    </template>
  </section>
</template>
