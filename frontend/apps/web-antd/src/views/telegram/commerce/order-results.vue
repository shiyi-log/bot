<script lang="ts" setup>
import type { CommerceQuery, CommerceSummary } from '#/api/commerce';
import type { CommerceOrder } from '#/api/commerce-orders';
import type { CommerceRecharge } from '#/api/commerce-recharges';

import { onActivated, onDeactivated, shallowRef, watch } from 'vue';
import { RouterLink } from 'vue-router';

import { ChevronRight, PackageSearch, ShoppingCart } from '@vben/icons';

import { Alert, Button, Empty, Pagination, Spin, Tag } from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { getCommerceOrdersApi } from '#/api/commerce-orders';
import { getRechargesApi } from '#/api/commerce-recharges';

import { useLatestList } from '../use-latest-list';
import { formatCommerceTime } from './commerce-display';
import OrderDetail from './order-detail.vue';
import RechargeDetail from './recharge-detail.vue';

type RecordItem = CommerceOrder | CommerceRecharge;

const props = defineProps<{
  kind: 'recharge' | 'shop';
  query: CommerceQuery & { bot?: number; pending: boolean };
  refresh: number;
}>();
const emit = defineEmits<{ count: [value: string] }>();
const shop = props.kind === 'shop';
const title = shop ? '商城订单' : '充值订单';
const target = shallowRef<RecordItem>();
const { clear, failure, items, load, loading, pagination, summary } =
  useLatestList<RecordItem, CommerceSummary>(
    async (page, signal) => {
      const { pending, ...filters } = props.query;
      const params = { ...filters, ...page };
      const result = shop
        ? await getCommerceOrdersApi(
            { ...params, status: pending ? 'paid' : undefined },
            signal,
          )
        : await getRechargesApi(
            { ...params, status: pending ? 'pending' : undefined },
            signal,
          );
      if (
        filters.bot &&
        result.results.some((row) => row.bot !== filters.bot)
      ) {
        throw new BotApiError(undefined, '订单与所选机器人不一致，请重试。');
      }
      if (
        !result.summary &&
        (filters.created_from || filters.created_to || filters.currency)
      ) {
        throw new BotApiError(
          undefined,
          '当前服务不支持币种或日期汇总，请重置筛选。',
        );
      }
      return result;
    },
    {
      isInvalidPage: (error) =>
        error instanceof BotApiError && error.status === 404,
    },
  );
pagination.pageSize = 5;

function changePage(page: number) {
  pagination.page = page;
  return load();
}

function orderId(row: RecordItem) {
  return 'public_id' in row ? row.public_id : row.order_number;
}

function statusLabel(row: RecordItem) {
  if ('display_status' in row) return row.display_status;
  return row.status === 'paid' ? '待交付' : '已交付';
}

function amount(row: RecordItem) {
  if ('total' in row) return `${row.total} ${row.currency}`;
  if (row.amount) return `${row.amount} ${row.currency}`;
  return row.expected_amount
    ? `应到账 ${row.expected_amount} ${row.currency}`
    : '—';
}

watch(
  () => props.query,
  () => {
    target.value = undefined;
    clear();
    void changePage(1);
  },
  { immediate: true },
);
watch(() => props.refresh, load);
watch(
  [loading, failure, () => pagination.total],
  () => {
    if (loading.value) emit('count', '…');
    else if (failure.value) emit('count', '异常');
    else emit('count', String(pagination.total));
  },
  { immediate: true },
);
let inactive = false;
onDeactivated(() => {
  inactive = true;
  target.value = undefined;
  clear();
});
onActivated(() => {
  if (inactive) void load();
  inactive = false;
});
</script>

<template>
  <section class="results" :aria-label="title" :aria-busy="loading">
    <header class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="flex items-center gap-2 text-base font-semibold">
        <component
          :is="shop ? PackageSearch : ShoppingCart"
          aria-hidden="true"
          class="size-5 text-primary"
        />
        {{ title }}
      </h2>
      <RouterLink
        class="inline-flex items-center text-sm text-primary"
        :to="{ name: shop ? 'CommerceOrders' : 'CommerceRechargeReview' }"
      >
        {{ shop ? '商城订单管理' : '充值管理' }}
        <ChevronRight aria-hidden="true" class="size-4" />
      </RouterLink>
    </header>
    <Alert
      v-if="failure"
      :message="botApiErrorMessage(failure.cause, `${title}加载失败，请重试。`)"
      show-icon
      type="error"
    >
      <template #action>
        <Button size="small" :loading="loading" @click="load">重试</Button>
      </template>
    </Alert>
    <Spin v-else-if="loading && items.length === 0" class="block py-12" />
    <template v-else>
      <div class="totals">
        <div>
          <div>共 {{ pagination.total }} 笔</div>
          <strong v-if="summary">
            {{ shop ? '待交付' : '待处理' }}
            {{ summary.status_counts[shop ? 'paid' : 'pending'] ?? 0 }}
          </strong>
        </div>
        <template v-if="summary">
          <div v-for="unit in ['TRX', 'USDT'] as const" :key="unit">
            <div>{{ shop ? '实付' : '已入账' }} · {{ unit }}</div>
            <strong>{{ summary.amounts[unit] }}</strong>
          </div>
        </template>
      </div>
      <Empty
        v-if="items.length === 0"
        :image="Empty.PRESENTED_IMAGE_SIMPLE"
        :description="`未找到符合条件的${title}`"
      />
      <ul v-else class="m-0 list-none p-0">
        <li v-for="row in items" :key="orderId(row)">
          <button
            class="order-row"
            :disabled="loading"
            type="button"
            @click="target = row"
          >
            <span class="flex flex-wrap items-center justify-between gap-1">
              <span class="flex min-w-0 flex-1 flex-wrap items-center gap-1">
                <Tag
                  :color="
                    ['paid', 'pending'].includes(row.status)
                      ? 'processing'
                      : ['delivered', 'credited'].includes(row.status)
                        ? 'success'
                        : 'default'
                  "
                >
                  {{ statusLabel(row) }}
                </Tag>
                <span class="font-medium">
                  <template v-if="'product_name' in row">
                    {{ row.product_name }} × {{ row.quantity }}
                  </template>
                  <template v-else>
                    {{ row.is_automatic ? '自动充值' : '历史申请' }}
                  </template>
                </span>
              </span>
              <strong>{{ amount(row) }}</strong>
            </span>
            <span class="flex flex-wrap justify-between gap-x-2 text-sm">
              <span>{{ row.bot_name }} · #{{ row.bot }}</span>
              <span>用户 {{ row.telegram_user_id }}</span>
            </span>
            <span
              class="flex flex-wrap justify-between gap-x-2 text-xs text-muted-foreground"
            >
              <span class="font-mono">{{ orderId(row) }}</span>
              <span>{{
                formatCommerceTime(row.created_at, 'YYYY-MM-DD HH:mm')
              }}</span>
            </span>
          </button>
        </li>
      </ul>
      <Pagination
        v-if="pagination.total > pagination.pageSize"
        class="flex flex-wrap justify-end gap-y-2 pt-4"
        :current="pagination.page"
        :disabled="loading"
        :page-size="pagination.pageSize"
        :show-size-changer="false"
        :total="pagination.total"
        size="small"
        @change="changePage"
      />
    </template>
    <OrderDetail
      v-if="target && 'public_id' in target"
      :key="target.public_id"
      :target="target"
      @close="target = undefined"
      @updated="load"
    />
    <RechargeDetail
      v-else-if="target"
      :key="target.order_number"
      :target="target"
      @close="target = undefined"
      @updated="load"
    />
  </section>
</template>

<style scoped>
.results {
  min-width: 0;
  padding: clamp(0.875rem, 2vw, 1.5rem);
  container-type: inline-size;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
  background: var(--bot-surface);
  border: 1px solid var(--bot-border);
  border-radius: 0.875rem;
}

.results > header {
  margin-bottom: 1rem;
}

.totals {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.75rem;
  padding: 0.875rem 1rem;
  font-size: 0.8125rem;
  color: var(--bot-muted);
  background: var(--bot-canvas);
  border-radius: 0.625rem;
}

.totals strong {
  display: block;
  margin-top: 0.3rem;
  font-size: 1rem;
  color: var(--bot-ink);
}

.order-row {
  display: grid;
  gap: 0.375rem;
  width: 100%;
  padding: 1rem 0.25rem;
  text-align: left;
  overflow-wrap: anywhere;
  border-bottom: 1px solid var(--bot-border);
}

.order-row:hover,
.order-row:focus-visible {
  background: var(--bot-accent-surface);
}

@container (max-width: 24rem) {
  .totals {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .totals > :first-child {
    display: flex;
    grid-column: 1 / -1;
    gap: 1rem;
    align-items: center;
  }

  .totals > :first-child strong {
    margin: 0;
  }
}
</style>
