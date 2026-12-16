<script lang="ts" setup>
import type { CommerceOrder } from '#/api/commerce-orders';

import { computed, onBeforeUnmount, onMounted, shallowRef, watch } from 'vue';

import {
  Alert,
  Button,
  Descriptions,
  DescriptionsItem,
  Modal,
  Spin,
  Tag,
} from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';
import {
  deliverCommerceOrderApi,
  getCommerceOrderApi,
} from '#/api/commerce-orders';
import { useAuthStore } from '#/store';

import { formatCommerceTime } from './commerce-display';
import CommerceLedger from './commerce-ledger.vue';

const props = defineProps<{ target: CommerceOrder }>();
const emit = defineEmits<{ close: []; updated: [] }>();
const auth = useAuthStore();
const viewerId = auth.session?.user?.id;
const canDeliver = computed(() => auth.can('commerce.orders'));
const canRead = computed(
  () =>
    auth.session?.user?.id === viewerId &&
    (auth.can('commerce.orders.read') || canDeliver.value),
);
const detail = shallowRef<CommerceOrder>();
const loading = shallowRef(false);
const confirming = shallowRef(false);
const saving = shallowRef(false);
const error = shallowRef('');
const lifetime = new AbortController();

function matchesTarget(order: CommerceOrder) {
  return (
    order.public_id === props.target.public_id &&
    order.bot === props.target.bot &&
    order.telegram_bot_id === props.target.telegram_bot_id &&
    order.telegram_user_id === props.target.telegram_user_id
  );
}

async function refresh() {
  if (!canRead.value || saving.value || loading.value) return;
  loading.value = true;
  confirming.value = false;
  error.value = '';
  try {
    const order = await getCommerceOrderApi(
      props.target.public_id,
      lifetime.signal,
    );
    if (lifetime.signal.aborted) return;
    if (!matchesTarget(order)) {
      error.value = '订单或机器人与所选记录不一致，请关闭详情并刷新列表。';
      return;
    }
    if (order.status !== (detail.value ?? props.target).status) emit('updated');
    detail.value = order;
  } catch (error_) {
    if (lifetime.signal.aborted) return;
    error.value = botApiErrorMessage(error_, '订单详情加载失败，请重试。');
  } finally {
    loading.value = false;
  }
}

async function deliver() {
  const order = detail.value;
  if (
    !canRead.value ||
    !canDeliver.value ||
    !confirming.value ||
    saving.value ||
    loading.value ||
    order?.status !== 'paid'
  )
    return;
  saving.value = true;
  try {
    const result = await deliverCommerceOrderApi(order);
    if (lifetime.signal.aborted) return;
    if (!matchesTarget(result) || result.status !== 'delivered') {
      error.value = '未能确认交付结果，请刷新订单核对。';
      return;
    }
    detail.value = result;
    emit('updated');
  } catch (error_) {
    // 请求超时后，服务端可能已经提交，先刷新状态再允许重新确认。
    if (!lifetime.signal.aborted) {
      error.value = botApiErrorMessage(
        error_,
        '未能确认交付结果，请刷新订单核对。',
      );
    }
  } finally {
    saving.value = false;
    confirming.value = false;
  }
}

watch(canRead, (allowed) => {
  if (!allowed) {
    lifetime.abort();
    detail.value = undefined;
    emit('close');
  }
});
watch(canDeliver, () => {
  confirming.value = false;
});
onMounted(refresh);
onBeforeUnmount(() => lifetime.abort());
</script>

<template>
  <Modal
    v-if="canRead"
    open
    title="订单详情"
    :width="560"
    :closable="!saving"
    :keyboard="!saving"
    :mask-closable="!saving"
    @cancel="emit('close')"
  >
    <Spin v-if="loading" class="block py-8" />
    <Alert v-else-if="error" :message="error" show-icon type="error" />
    <template v-else-if="detail">
      <Descriptions :column="1" class="mt-4 break-all" size="small">
        <DescriptionsItem label="状态">
          <Tag v-if="detail.status === 'paid'" color="processing">待交付</Tag>
          <Tag v-else color="success">已交付</Tag>
        </DescriptionsItem>
        <DescriptionsItem label="订单号">
          {{ detail.public_id }}
        </DescriptionsItem>
        <DescriptionsItem label="机器人">
          {{ detail.bot_name }} · #{{ detail.bot }}
        </DescriptionsItem>
        <DescriptionsItem label="Telegram 机器人 ID">
          {{ detail.telegram_bot_id }}
        </DescriptionsItem>
        <DescriptionsItem label="用户 ID">
          {{ detail.telegram_user_id }}
        </DescriptionsItem>
        <DescriptionsItem label="商品">
          {{ detail.product_name }}
        </DescriptionsItem>
        <DescriptionsItem label="单价与数量">
          {{ detail.unit_price }} {{ detail.currency }} ×
          {{ detail.quantity }}
        </DescriptionsItem>
        <DescriptionsItem label="实付金额">
          <strong>{{ detail.total }} {{ detail.currency }}</strong>
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.ledger !== undefined" label="余额流水">
          <CommerceLedger :ledger="detail.ledger" />
        </DescriptionsItem>
        <DescriptionsItem label="下单时间">
          {{ formatCommerceTime(detail.created_at) }}
        </DescriptionsItem>
        <DescriptionsItem v-if="detail.delivered_at" label="交付时间">
          {{ formatCommerceTime(detail.delivered_at) }}
        </DescriptionsItem>
      </Descriptions>
      <Alert
        v-if="confirming && canDeliver"
        class="mt-3"
        show-icon
        type="warning"
        :message="`已向用户 ${detail.telegram_user_id} 交付「${detail.product_name}」× ${detail.quantity}？`"
        description="确认后将记录交付时间，无法撤销。此操作不会自动发货。"
      />
    </template>
    <template #footer>
      <template v-if="confirming && canDeliver">
        <Button :disabled="saving" @click="confirming = false">取消</Button>
        <Button type="primary" :loading="saving" @click="deliver">
          确认已交付
        </Button>
      </template>
      <template v-else>
        <Button @click="emit('close')">关闭</Button>
        <Button :loading="loading" @click="refresh">刷新订单</Button>
        <Button
          v-if="canDeliver && !error && !loading && detail?.status === 'paid'"
          type="primary"
          @click="confirming = true"
        >
          标记交付
        </Button>
      </template>
    </template>
  </Modal>
</template>
