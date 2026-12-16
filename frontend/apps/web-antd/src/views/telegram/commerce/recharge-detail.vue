<script setup lang="ts">
import type { OrderHandlingState } from '#/api/commerce';
import type { CommerceRecharge } from '#/api/commerce-recharges';

import {
  computed,
  onBeforeUnmount,
  onDeactivated,
  onMounted,
  shallowRef,
  watch,
} from 'vue';

import {
  CalendarClock,
  CircleCheckBig,
  CircleX,
  Inbox,
  RotateCw,
} from '@vben/icons';

import { useDocumentVisibility } from '@vueuse/core';
import { Alert, Button, Modal, Spin } from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';
import { getRechargeApi } from '#/api/commerce-recharges';

import { formatCommerceTime as formatTime } from './commerce-display';
import CommerceLedger from './commerce-ledger.vue';
import OrderHandling from './order-handling.vue';
import { noticeLabel } from './recharge-display';
import RechargeReference from './recharge-reference.vue';
import RechargeReview from './recharge-review.vue';

const props = defineProps<{ target: CommerceRecharge }>();
const emit = defineEmits<{ close: []; updated: [] }>();
const detail = shallowRef<CommerceRecharge>();
const loading = shallowRef(false);
const reviewBusy = shallowRef(false);
const error = shallowRef('');
const handlingBusy = shallowRef(false);
const locked = computed(() => reviewBusy.value || handlingBusy.value);
const lifetime = new AbortController();

function onHandled(state: OrderHandlingState) {
  if (!detail.value || lifetime.signal.aborted) return;
  detail.value = { ...detail.value, ...state };
  emit('updated');
}

const milestones = computed(() => {
  const order = detail.value;
  if (!order) return [];
  return [
    { label: '下单时间', time: order.created_at },
    { label: '链上时间', time: order.block_timestamp },
    { label: '审核时间', time: order.reviewed_at },
    { label: '入账时间', time: order.credited_at },
  ].filter((step): step is { label: string; time: string } =>
    Boolean(step.time),
  );
});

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
watch([polling, loading, locked], ([enabled, busy, editing], _, onCleanup) => {
  if (!enabled || busy || editing || lifetime.signal.aborted) return;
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
  if (locked.value || loading.value || lifetime.signal.aborted) return;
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
        previous.handling_version !== order.handling_version ||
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
    centered
    wrap-class-name="recharge-receipt"
    :width="744"
    :closable="!locked"
    :mask-closable="!locked"
    :keyboard="!locked"
    @cancel="close"
  >
    <template #title>
      <span class="receipt-title">
        <Inbox aria-hidden="true" class="size-5" />
        充值详情
      </span>
    </template>
    <Spin v-if="loading && !detail" class="block py-8" />
    <Alert v-else-if="error" :message="error" show-icon type="error" />
    <div v-else-if="detail" class="receipt">
      <div class="settlement" :data-status="detail.status">
        <div class="amount">
          <div class="state-line">
            <span class="state">
              <CircleCheckBig
                v-if="detail.status === 'credited'"
                class="size-4"
                aria-hidden="true"
              />
              <CalendarClock
                v-else-if="detail.status === 'pending'"
                class="size-4"
                aria-hidden="true"
              />
              <CircleX v-else class="size-4" aria-hidden="true" />
              {{ detail.display_status }}
            </span>
            <span>{{ detail.is_automatic ? '自动入账' : '历史申请' }}</span>
          </div>
          <strong
            v-if="detail.amount || detail.expected_amount"
            aria-label="充值金额"
          >
            {{ detail.amount ?? detail.expected_amount }}
            <small>{{ detail.currency }}</small>
          </strong>
          <span v-if="detail.amount">已入账金额</span>
          <span v-else-if="detail.expected_amount">应到账金额</span>
        </div>
        <dl
          v-if="detail.requested_amount || detail.expires_at"
          class="breakdown"
        >
          <template v-if="detail.requested_amount">
            <dt>申请金额</dt>
            <dd>{{ detail.requested_amount }} {{ detail.currency }}</dd>
          </template>
          <template v-if="detail.amount && detail.expected_amount">
            <dt>应到账金额</dt>
            <dd>{{ detail.expected_amount }} {{ detail.currency }}</dd>
          </template>
          <template v-if="detail.expires_at">
            <dt>支付截止</dt>
            <dd>{{ formatTime(detail.expires_at, 'YYYY-MM-DD HH:mm:ss') }}</dd>
          </template>
        </dl>
      </div>
      <Alert
        v-if="detail.status === 'expired'"
        type="info"
        show-icon
        message="请勿继续付款。有效期内已上链的转账仍会在确认后自动入账。"
      />
      <OrderHandling
        v-if="detail.handling_status"
        class="handling"
        :record="detail"
        :disabled="loading || reviewBusy"
        @busy-change="handlingBusy = $event"
        @updated="onHandled"
      />
      <section>
        <h3>订单信息</h3>
        <RechargeReference label="充值订单号" :value="detail.order_number" />
        <dl class="identity">
          <div>
            <dt>机器人</dt>
            <dd>{{ detail.bot_name }} · #{{ detail.bot }}</dd>
          </div>
          <div>
            <dt>Telegram ID</dt>
            <dd>{{ detail.telegram_bot_id }}</dd>
          </div>
          <div>
            <dt>用户 ID</dt>
            <dd>{{ detail.telegram_user_id }}</dd>
          </div>
        </dl>
      </section>
      <section>
        <h3>链上信息</h3>
        <RechargeReference label="收款地址" :value="detail.receiving_address" />
        <RechargeReference
          v-if="detail.tx_id"
          label="交易哈希"
          :value="detail.tx_id"
          :href="`https://tronscan.org/#/transaction/${encodeURIComponent(detail.tx_id)}`"
        />
        <dl
          v-if="detail.block_number || detail.event_index !== null"
          class="block-info"
        >
          <div v-if="detail.block_number">
            <dt>区块高度</dt>
            <dd>{{ detail.block_number }}</dd>
          </div>
          <div v-if="detail.event_index !== null">
            <dt>事件索引</dt>
            <dd>{{ detail.event_index }}</dd>
          </div>
        </dl>
      </section>
      <section>
        <h3>处理时间</h3>
        <ol class="timeline">
          <li v-for="step in milestones" :key="step.label">
            <span>{{ step.label }}</span>
            <time :datetime="step.time">
              {{ formatTime(step.time) }}
            </time>
          </li>
        </ol>
      </section>
      <section
        v-if="
          (detail.status === 'credited' && detail.ledger !== undefined) ||
          detail.notification
        "
        class="posting"
      >
        <div
          v-if="detail.status === 'credited' && detail.ledger !== undefined"
          class="ledger"
        >
          <h3>余额流水</h3>
          <CommerceLedger :ledger="detail.ledger" />
        </div>
        <dl v-if="detail.notification" class="notice">
          <dt>入账后余额</dt>
          <dd>{{ detail.notification.balance }} {{ detail.currency }}</dd>
          <dt>到账通知</dt>
          <dd>
            {{ noticeLabel(detail.notification) }} · 已尝试
            {{ detail.notification.attempts }} 次
          </dd>
          <template v-if="detail.notification.sent_at">
            <dt>通知时间</dt>
            <dd>{{ formatTime(detail.notification.sent_at) }}</dd>
          </template>
          <template
            v-if="
              detail.notification.status === 'pending' &&
              detail.notification.next_attempt_at
            "
          >
            <dt>下次尝试</dt>
            <dd>
              {{ formatTime(detail.notification.next_attempt_at) }}
            </dd>
          </template>
          <template v-if="detail.notification.last_error">
            <dt>上次失败原因</dt>
            <dd class="last-error">
              {{ detail.notification.last_error }}
            </dd>
          </template>
        </dl>
      </section>
      <RechargeReview
        v-if="!loading && !detail.is_automatic && detail.status === 'pending'"
        :key="detail.order_number"
        :record="detail"
        @busy-change="reviewBusy = $event"
        @reviewed="onReviewed"
      />
    </div>
    <template #footer>
      <div class="receipt-footer">
        <span v-if="polling">每 10 秒自动刷新</span>
        <Button :disabled="locked" @click="close">关闭</Button>
        <Button
          type="primary"
          :loading="loading"
          :disabled="locked"
          @click="refresh"
        >
          <template #icon>
            <RotateCw v-if="!loading" aria-hidden="true" class="size-4" />
          </template>
          刷新进度
        </Button>
      </div>
    </template>
  </Modal>
</template>

<style>
html.dark .recharge-receipt {
  --receipt-success: #6de1b5;
}

.recharge-receipt .ant-modal-content {
  display: flex;
  flex-direction: column;
  max-height: calc(100dvh - 2rem);
  padding: 0;
  overflow: hidden;
  color: var(--bot-ink);
  background: var(--bot-surface);
  border: 1px solid var(--bot-border);
  border-radius: 18px;
}

.recharge-receipt .ant-modal-header {
  padding: 1rem 1.5rem;
  margin: 0;
  background: transparent;
}

.recharge-receipt .ant-modal-body {
  min-height: 0;
  padding: 0 1.5rem;
  overflow: auto;
  overscroll-behavior: contain;
}

.recharge-receipt .ant-modal-footer {
  padding: 0.875rem 1.5rem;
  margin: 0;
  border-top: 1px solid var(--bot-border);
}
@media (max-width: 540px) {
  .recharge-receipt :is(.ant-modal-header, .ant-modal-body, .ant-modal-footer) {
    padding-inline: 1rem;
  }
}
</style>

<style scoped>
.receipt-title,
.receipt-footer,
.state-line,
.state,
.ledger,
.handling {
  display: flex;
  gap: 0.625rem;
  align-items: center;
}
.receipt-title {
  color: var(--bot-ink);
  font-size: 1.0625rem;
  font-weight: 600;
}
.receipt-title svg {
  color: var(--bot-accent);
}
.receipt-footer {
  justify-content: flex-end;
  gap: 0.5rem;
}
.receipt-footer > span {
  margin-inline-end: auto;
  font-size: 0.75rem;
  color: var(--bot-muted);
}
.receipt-footer :deep(.ant-btn) {
  display: inline-flex;
  gap: 0.4rem;
  align-items: center;
  justify-content: center;
  min-height: 2.25rem;
  margin: 0;
  border-radius: 0.5rem;
}

.receipt {
  --receipt-ok: var(--receipt-success, #087855);
  min-width: 0;
  padding-bottom: 1rem;
  font: 0.875rem/1.55 var(--bot-font);
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}

.receipt :is(dl, dt, dd, h3, ol, li) {
  margin: 0;
  padding: 0;
}
.receipt :is(dt, .state-line, .amount > span, .timeline li > span) {
  font-size: 0.8125rem;
  color: var(--bot-muted);
}
.receipt dd {
  font-weight: 500;
}
.receipt h3 {
  display: flex;
  gap: 0.5rem;
  align-items: baseline;
  font-size: 0.875rem;
  font-weight: 600;
  color: var(--bot-ink);
}
.receipt h3 span {
  font-size: 0.75rem;
  font-weight: 400;
  color: var(--bot-muted);
}
.receipt > section {
  padding-block: 0.875rem;
}
.receipt > section + section,
.handling + section {
  border-top: 1px solid var(--bot-border);
}
.receipt > section:last-child {
  padding-bottom: 0;
}
.receipt > :deep(.ant-alert) {
  margin-top: 0.75rem;
}

.settlement {
  --tone: var(--bot-muted);
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 1rem;
  align-items: center;
  padding: 1.125rem 1.25rem;
  background: color-mix(in srgb, var(--tone) 6%, var(--bot-canvas));
  border: 1px solid color-mix(in srgb, var(--tone) 18%, transparent);
  border-radius: 0.8125rem;
}
.settlement[data-status='credited'] {
  --tone: var(--receipt-ok);
}
.settlement[data-status='pending'] {
  --tone: var(--bot-accent);
}
.settlement[data-status='rejected'] {
  --tone: var(--bot-danger);
}
.state {
  gap: 0.375rem;
  font-size: 0.875rem;
  font-weight: 600;
  color: var(--tone);
}
.amount strong {
  display: block;
  margin: 0.375rem 0 0.125rem;
  font-size: clamp(1.625rem, 4vw, 2rem);
  font-weight: 650;
  line-height: 1.2;
  letter-spacing: -0.025em;
}
.amount small {
  font-size: 1rem;
  font-weight: 550;
  letter-spacing: normal;
}
.breakdown,
.notice {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 0.45rem 1.25rem;
  align-items: baseline;
  font-size: 0.8125rem;
}
.breakdown {
  min-width: 16.25rem;
  padding-left: 1.25rem !important;
  border-left: 1px solid var(--bot-border);
}
.breakdown dd,
.notice dd {
  text-align: right;
}
.handling {
  justify-content: space-between;
  padding: 0.8125rem 0;
  font-size: 0.8125rem;
  font-weight: 500;
}
.handling :deep(.ant-segmented) {
  background: var(--bot-raised);
}
.handling :deep(.ant-segmented-item-selected) {
  color: var(--bot-accent);
  background: var(--bot-surface);
}
.identity,
.block-info {
  display: flex;
  gap: 0.5rem 1.75rem;
  flex-wrap: wrap;
  font-size: 0.8125rem;
}
.identity {
  justify-content: space-between;
}
.identity div,
.block-info div {
  display: flex;
  gap: 0.5rem;
  align-items: baseline;
}
.identity div:first-child dt,
.block-info div:first-child dt {
  width: 5.75rem;
  flex-shrink: 0;
}
.timeline {
  display: flex;
  list-style: none;
  gap: 0.5rem;
}
.timeline li {
  position: relative;
  flex: 1;
  min-width: 0;
  padding-top: 1.375rem;
  display: grid;
  gap: 0.125rem;
}
.timeline li::before,
.timeline li:not(:last-child)::after {
  position: absolute;
  top: 0.6875rem;
  left: 0;
  content: '';
}
.timeline li::before {
  width: 0.5rem;
  height: 0.5rem;
  background: var(--bot-accent);
  border-radius: 50%;
}
.timeline li:not(:last-child)::after {
  width: calc(100% - 0.875rem);
  height: 1px;
  top: 0.9rem;
  left: 1rem;
  background: var(--bot-border);
}
.timeline time {
  font-size: 0.8125rem;
}
.ledger {
  justify-content: space-between;
}
.ledger :deep(.tabular-nums) {
  display: flex;
  flex-wrap: wrap-reverse;
  align-items: baseline;
  justify-content: end;
  gap: 0.25rem 1rem;
}
.ledger :deep(strong) {
  order: 1;
  color: var(--receipt-ok);
}
.ledger h3 {
  flex-shrink: 0;
}
.ledger + .notice {
  margin-top: 0.625rem;
}
.last-error {
  color: var(--bot-danger);
}
@media (max-width: 660px) {
  .settlement {
    grid-template-columns: minmax(0, 1fr);
    gap: 0.75rem;
    padding: 0.875rem;
  }
  .breakdown {
    min-width: 0;
    padding-left: 0 !important;
    border: 0;
  }
  .identity {
    flex-direction: column;
    gap: 0.25rem;
  }
  .identity dt {
    width: 5.75rem;
    flex-shrink: 0;
  }
  .timeline {
    display: grid;
    gap: 0.375rem;
    margin-top: 0.5rem !important;
  }
  .timeline li {
    display: flex;
    justify-content: space-between;
    gap: 0.5rem;
    flex-wrap: wrap;
    padding: 0 0 0 1rem;
  }
  .timeline li::before {
    top: 0.45rem;
    width: 0.375rem;
    height: 0.375rem;
  }
  .timeline li:not(:last-child)::after {
    top: 1rem;
    left: 0.15625rem;
    width: 1px;
    height: calc(100% - 0.375rem);
  }
  .receipt-footer {
    flex-wrap: wrap;
  }
  .receipt-footer > span {
    font-size: 0.6875rem;
  }
}
</style>
