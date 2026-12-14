<script setup lang="ts">
import type { CommerceRecharge } from '#/api/commerce-recharges';

import { onBeforeUnmount, onMounted, shallowRef } from 'vue';

import {
  Alert,
  Button,
  Descriptions,
  DescriptionsItem,
  Modal,
  Spin,
} from 'ant-design-vue';
import dayjs from 'dayjs';

import { botApiErrorMessage } from '#/api/bot-api-error';
import { getRechargeApi } from '#/api/commerce-recharges';

import { noticeLabel } from './recharge-display';

const props = defineProps<{ target: CommerceRecharge }>();
const emit = defineEmits<{ close: []; updated: [] }>();
const detail = shallowRef<CommerceRecharge>();
const loading = shallowRef(false);
const error = shallowRef('');
const lifetime = new AbortController();

function formatTime(value: string) {
  return dayjs(value).format('YYYY-MM-DD HH:mm:ss Z');
}

async function refresh() {
  if (loading.value) return;
  loading.value = true;
  error.value = '';
  try {
    const order = await getRechargeApi(props.target, lifetime.signal);
    if (lifetime.signal.aborted) return;
    if (
      order.order_number !== props.target.order_number ||
      order.bot !== props.target.bot ||
      order.telegram_user_id !== props.target.telegram_user_id ||
      order.telegram_bot_id !== props.target.telegram_bot_id
    ) {
      error.value = '充值单与所选记录不一致，请关闭详情并刷新列表。';
      return;
    }
    const previous = detail.value ?? props.target;
    if (
      previous.status !== order.status ||
      noticeLabel(previous.notification) !== noticeLabel(order.notification)
    )
      emit('updated');
    detail.value = order;
  } catch (error_) {
    if (!lifetime.signal.aborted)
      error.value = botApiErrorMessage(error_, '充值详情加载失败，请重试。');
  } finally {
    loading.value = false;
  }
}

onMounted(refresh);
onBeforeUnmount(() => lifetime.abort());
</script>

<template>
  <Modal open title="充值详情" :width="620" @cancel="emit('close')">
    <Spin v-if="loading" class="block py-8" />
    <Alert v-else-if="error" :message="error" show-icon type="error" />
    <template v-else-if="detail">
      <Descriptions :column="1" class="mt-4 break-all" size="small">
        <DescriptionsItem label="充值订单号">
          {{ detail.order_number }}
        </DescriptionsItem>
        <DescriptionsItem label="订单状态">
          {{ detail.display_status }} ·
          {{ detail.is_automatic ? '自动入账' : '历史申请' }}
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
    </template>
    <template #footer>
      <Button
        v-if="
          !loading &&
          !error &&
          detail &&
          !detail.is_automatic &&
          detail.status === 'pending'
        "
        :href="`/admin/botcore/shoprechargerequest/?q=${encodeURIComponent(detail.order_number)}`"
      >
        查看历史申请
      </Button>
      <Button @click="emit('close')">关闭</Button>
      <Button type="primary" :loading="loading" @click="refresh">
        刷新进度
      </Button>
    </template>
  </Modal>
</template>
