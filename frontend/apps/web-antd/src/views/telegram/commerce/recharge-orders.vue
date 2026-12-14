<script lang="ts" setup>
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import type {
  CommerceRecharge,
  RechargeCurrency,
  RechargeStatus,
} from '#/api/commerce-recharges';

import { onMounted, shallowRef } from 'vue';

import { Alert, Button, Card, Select, Table, Tag } from 'ant-design-vue';
import dayjs from 'dayjs';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { getRechargesApi } from '#/api/commerce-recharges';

import { useBotListAutoRefresh } from '../bots/use-bot-list-auto-refresh';
import ListSearchToolbar from '../components/list-search-toolbar.vue';
import { useLatestList } from '../use-latest-list';
import RechargeDetail from './recharge-detail.vue';
import { noticeLabel } from './recharge-display';

const props = defineProps<{ bot: number }>();
const keyword = shallowRef('');
const appliedKeyword = shallowRef('');
const status = shallowRef<RechargeStatus>();
const currency = shallowRef<RechargeCurrency>();
const target = shallowRef<CommerceRecharge>();

const {
  cancelRefresh,
  clear,
  failure,
  items,
  load,
  loading,
  pagination,
  refresh,
} = useLatestList(
  async (params, signal) => {
    const result = await getRechargesApi(
      {
        ...params,
        bot: props.bot,
        currency: currency.value,
        search: appliedKeyword.value || undefined,
        status: status.value,
      },
      signal,
    );
    if (result.results.some((row) => row.bot !== props.bot)) {
      throw new Error('充值单与所选机器人不一致');
    }
    return result;
  },
  {
    isInvalidPage: (error) =>
      error instanceof BotApiError && error.status === 404,
  },
);

const columns: TableColumnsType<CommerceRecharge> = [
  { key: 'order', title: '充值订单号 / 用户 ID', width: 235 },
  { align: 'right', key: 'expected_amount', title: '应到账金额', width: 175 },
  { align: 'right', key: 'amount', title: '已入账金额', width: 175 },
  { key: 'status', title: '订单状态', width: 120 },
  { key: 'notice', title: '到账通知', width: 112 },
  { key: 'created_at', title: '下单时间', width: 128 },
  { fixed: 'right', key: 'action', title: '操作', width: 78 },
];

function search() {
  clear();
  appliedKeyword.value = keyword.value.trim();
  pagination.page = 1;
  return load();
}

function reset() {
  keyword.value = '';
  status.value = undefined;
  currency.value = undefined;
  return search();
}

function changePage(next: TablePaginationConfig) {
  pagination.page = next.current ?? 1;
  pagination.pageSize = next.pageSize ?? 20;
  return load();
}

function showDetail(id: string) {
  target.value = items.value.find((item) => item.order_number === id);
}

onMounted(load);
useBotListAutoRefresh(refresh, cancelRefresh);
</script>

<template>
  <Card>
    <template #title>
      <div class="management-toolbar">
        <div class="management-toolbar-actions">
          <h2 class="mr-2 text-base font-semibold">充值订单</h2>
          <Select
            v-model:value="currency"
            allow-clear
            aria-label="充值币种"
            class="w-28"
            :options="[{ value: 'TRX' }, { value: 'USDT' }]"
            placeholder="全部币种"
            @change="search"
          />
          <Select
            v-model:value="status"
            allow-clear
            aria-label="订单状态"
            class="w-32"
            :options="[
              { label: '待处理', value: 'pending' },
              { label: '已入账', value: 'credited' },
              { label: '已过期', value: 'expired' },
              { label: '已拒绝', value: 'rejected' },
            ]"
            placeholder="全部状态"
            @change="search"
          />
        </div>
        <ListSearchToolbar
          v-model="keyword"
          label="搜索充值订单"
          placeholder="订单号、用户 ID、交易哈希或收款地址"
          @refresh="load"
          @reset="reset"
          @search="search"
        />
      </div>
    </template>
    <Alert
      v-if="failure"
      :message="botApiErrorMessage(failure.cause, '充值订单加载失败，请重试。')"
      show-icon
      type="error"
    >
      <template #action>
        <Button size="small" :loading="loading" @click="load">重试</Button>
      </template>
    </Alert>
    <Table
      v-else
      :columns="columns"
      :data-source="items"
      :loading="loading"
      :locale="{
        emptyText:
          currency || status || appliedKeyword
            ? '未找到符合条件的充值订单'
            : '当前机器人暂无充值订单',
      }"
      :pagination="{
        current: pagination.page,
        pageSize: pagination.pageSize,
        showSizeChanger: true,
        showTotal: (total: number) => `共 ${total} 笔`,
        total: pagination.total,
      }"
      row-key="order_number"
      :scroll="{ x: 1023 }"
      @change="changePage"
    >
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'order'">
          <div class="break-all font-mono">{{ record.order_number }}</div>
          <div class="text-muted-foreground break-all text-xs">
            {{ record.telegram_user_id }}
          </div>
        </template>
        <template
          v-else-if="
            column.key === 'expected_amount' || column.key === 'amount'
          "
        >
          <span v-if="record[column.key]" class="break-all">
            {{ record[column.key] }} {{ record.currency }}
          </span>
          <span v-else>—</span>
        </template>
        <template v-else-if="column.key === 'status'">
          <Tag
            :color="
              record.status === 'credited'
                ? 'success'
                : record.status === 'pending'
                  ? 'processing'
                  : 'default'
            "
          >
            {{ record.display_status }}
          </Tag>
          <div
            v-if="!record.is_automatic"
            class="text-muted-foreground text-xs"
          >
            历史申请
          </div>
        </template>
        <template v-else-if="column.key === 'notice'">
          {{ noticeLabel(record.notification) }}
        </template>
        <template v-else-if="column.key === 'created_at'">
          {{ dayjs(record.created_at).format('YYYY-MM-DD') }}
          <div class="text-muted-foreground text-xs">
            {{ dayjs(record.created_at).format('HH:mm:ss') }}
          </div>
        </template>
        <template v-else-if="column.key === 'action'">
          <Button
            size="small"
            type="link"
            :disabled="loading"
            @click="showDetail(record.order_number)"
          >
            详情
          </Button>
        </template>
      </template>
    </Table>
    <RechargeDetail
      v-if="target"
      :key="target.order_number"
      :target="target"
      @close="target = undefined"
      @updated="load"
    />
  </Card>
</template>
