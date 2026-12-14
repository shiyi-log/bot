<script setup lang="ts">
import type { CommerceRecharge } from '#/api/commerce-recharges';

import {
  computed,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  shallowRef,
  watch,
} from 'vue';

import { useDocumentVisibility } from '@vueuse/core';
import {
  Alert,
  Button,
  Descriptions,
  DescriptionsItem,
  Modal,
  Spin,
} from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';
import { getRechargeApi } from '#/api/commerce-recharges';

import { formatCommerceTime as formatTime } from './commerce-display';
import CommerceLedger from './commerce-ledger.vue';
import { noticeLabel } from './recharge-display';
import RechargeReview from './recharge-review.vue';

const props = defineProps<{ target: CommerceRecharge }>();
const emit = defineEmits<{ close: []; updated: [] }>();
const detail = shallowRef<CommerceRecharge>();
const loading = shallowRef(false);
const reviewBusy = shallowRef(false);
const error = shallowRef('');
const lifetime = new AbortController();
let awaitingReviewResult = false;

const visibility = useDocumentVisibility();
const polling = computed(() => {
  const order = detail.value;
  if (!order?.is_automatic || error.value || visibility.value !== 'visible')
    return false;
  const notice = order.notification?.status;
  return (
    order.status === 'pending' ||
    (order.status === 'credited' &&
      (notice === 'pending' || notice === 'sending'))
  );
});

// 每次读取完成后才安排下一次，手动刷新和页面隐藏都会清除等待中的定时器。
watch([polling, loading], ([enabled, busy], _, onCleanup) => {
  if (!enabled || busy || lifetime.signal.aborted) return;
  const timer = setTimeout(refresh, 10_000);
  onCleanup(() => clearTimeout(timer));
});

function onReviewed() {
  if (lifetime.signal.aborted) return;
  // 提交已成功，列表立即刷新。重读失败或返回旧数据时，禁止再次审核。
  awaitingReviewResult = true;
  emit('updated');
  void refresh();
}

async function refresh() {
  if (reviewBusy.value || loading.value || lifetime.signal.aborted) return;
  loading.value = true;
  if (awaitingReviewResult || error.value) detail.value = undefined;
  error.value = '';
  try {
    const order = await getRechargeApi(props.target, lifetime.signal);
    if (lifetime.signal.aborted) return;
    if (
      order.order_number !== props.target.order_number ||
      order.bot !== props.target.bot ||
      order.is_automatic !== props.target.is_automatic ||
      order.telegram_user_id !== props.target.telegram_user_id ||
      order.telegram_bot_id !== props.target.telegram_bot_id
    ) {
      error.value = '充值单与所选记录不一致，请关闭详情并刷新列表。';
      return;
    }
    if (awaitingReviewResult && order.status === 'pending') {
      error.value = '审核已提交，暂未读到处理结果，请刷新进度核对。';
      return;
    }
    const previous = detail.value ?? props.target;
    if (
      !awaitingReviewResult &&
      (previous.status !== order.status ||
        noticeLabel(previous.notification) !== noticeLabel(order.notification))
    )
      emit('updated');
    awaitingReviewResult = false;
    detail.value = order;
  } catch (error_) {
    if (!lifetime.signal.aborted)
      error.value = awaitingReviewResult
        ? '审核已提交，暂时无法读取最新状态，请刷新进度核对。'
        : botApiErrorMessage(error_, '充值详情加载失败，请重试。');
  } finally {
    loading.value = false;
  }
}

function close() {
  if (lifetime.signal.aborted) return;
  lifetime.abort();
  emit('close');
}

onMounted(refresh);
onDeactivated(close);
onBeforeUnmount(() => lifetime.abort());
</script>

<template>
  <Modal
    open
    title="充值详情"
    :width="620"
    :closable="!reviewBusy"
    :mask-closable="!reviewBusy"
    :keyboard="!reviewBusy"
    @cancel="close"
  >
    <Spin v-if="loading && !detail" class="block py-8" />
    <Alert v-else-if="error" :message="error" show-icon type="error" />
    <template v-else-if="detail">
      <Descriptions :column="1" class="mt-4 break-all" size="small">
        <DescriptionsItem label="充值订单号">
          {{ detail.order_number }}
        </DescriptionsItem>
        <DescriptionsItem label="订单状态">
          {{ detail.display_status }} ·
          {{ detail.is_automatic ? '自动入账' : '历史申请' }}
          <span v-if="polling" class="ml-2 text-muted-foreground text-xs">
            每 10 秒自动刷新
          </span>
        </DescriptionsItem>
        <DescriptionsItem label="机器人">
          {{ detail.bot_name }} · #{{ detail.bot }} · Telegram ID
          {{ detail.telegram_bot_id }}
        </DescriptionsItem>
        <DescriptionsItem label="用户 ID">
          {{ detail.telegram_user_id }}
        </DescriptionsItem>
        <DescriptionsItem label="下单时间">
          {{ formatTime(detail.created_at) }}
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.expires_at" label="支付截止">
          {{ formatTime(detail.expires_at) }}
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.requested_amount" label="申请金额">
          {{ detail.requested_amount }} {{ detail.currency }}
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.expected_amount" label="应到账金额">
          <strong>{{ detail.expected_amount }} {{ detail.currency }}</strong>
        </DescriptionsItem>
        <DescriptionsItem label="收款地址">
          <code>{{ detail.receiving_address }}</code>
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.tx_id" label="交易哈希">
          <a
            :href="`https://tronscan.org/#/transaction/${encodeURIComponent(detail.tx_id)}`"
            rel="noopener noreferrer"
            target="_blank"
          >
            <code>{{ detail.tx_id }}</code>
          </a>
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.block_number" label="区块高度">
          {{ detail.block_number }}
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.event_index !== null" label="事件索引">
          {{ detail.event_index }}
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.block_timestamp" label="链上时间">
          {{ formatTime(detail.block_timestamp) }}
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.amount" label="已入账金额">
          <strong>{{ detail.amount }} {{ detail.currency }}</strong>
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.credited_at" label="入账时间">
          {{ formatTime(detail.credited_at) }}
        </DescriptionsItem>
        <DescriptionsItem
          v-if="detail.status === 'credited' && detail.ledger !== undefined"
          label="余额流水"
        >
          <CommerceLedger :ledger="detail.ledger" />
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.reviewed_at" label="审核时间">
          {{ formatTime(detail.reviewed_at) }}
        </DescriptionsItem>
        <template v-if="detail.notification">
          <DescriptionsItem label="入账后余额">
            {{ detail.notification.balance }}
            {{ detail.currency }}
          </DescriptionsItem>
          <DescriptionsItem label="到账通知">
            {{ noticeLabel(detail.notification) }} · 已尝试
            {{ detail.notification.attempts }} 次
          </DescriptionsItem>
          <DescriptionsItem v-if="detail.notification.sent_at" label="通知时间">
            {{ formatTime(detail.notification.sent_at) }}
          </DescriptionsItem>
          <DescriptionsItem
            v-if="
              detail.notification.status === 'pending' &&
              detail.notification.next_attempt_at
            "
            label="下次尝试"
          >
            {{ formatTime(detail.notification.next_attempt_at) }}
          </DescriptionsItem>
          <DescriptionsItem
            v-if="detail.notification.last_error"
            label="上次失败原因"
          >
            {{ detail.notification.last_error }}
          </DescriptionsItem>
        </template>
      </Descriptions>
      <Alert
        v-if="detail.status === 'expired'"
        type="info"
        show-icon
        message="请勿继续付款。有效期内已上链的转账仍会在确认后自动入账。"
      />
      <RechargeReview
        v-if="!loading && !detail.is_automatic && detail.status === 'pending'"
        :key="detail.order_number"
        :record="detail"
        @busy-change="reviewBusy = $event"
        @reviewed="onReviewed"
      />
    </template>
    <template #footer>
      <Button :disabled="reviewBusy" @click="close">关闭</Button>
      <Button
        type="primary"
        :loading="loading"
        :disabled="reviewBusy"
        @click="refresh"
      >
        刷新进度
      </Button>
    </template>
  </Modal>
</template>
