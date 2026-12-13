<script lang="ts" setup>
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import type { EntityOption } from '../use-entity-options';

import type { CommerceOrder, OrderStatus } from '#/api/commerce-orders';

import { onActivated, onDeactivated, onMounted, shallowRef } from 'vue';

import { Alert, Button, Card, Select, Table, Tag } from 'ant-design-vue';
import dayjs from 'dayjs';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { getCommerceOrdersApi } from '#/api/commerce-orders';
import { getTelegramBotsApi } from '#/api/telegram-bots';

import ListSearchToolbar from '../components/list-search-toolbar.vue';
import ManagementPage from '../components/management-page.vue';
import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';
import { useLatestList } from '../use-latest-list';
import OrderDetail from './order-detail.vue';

const keyword = shallowRef('');
const appliedKeyword = shallowRef('');
const status = shallowRef<OrderStatus>();
const target = shallowRef<CommerceOrder>();
const {
  hasMore,
  listLoading,
  loadMore,
  options,
  search: searchBots,
  select,
  selected,
} = useEntityOptions({
  label: (bot) => `${bot.name} · #${bot.id}`,
  list: getTelegramBotsApi,
});

const { failure, items, load, loading, pagination } = useLatestList(
  (params) =>
    getCommerceOrdersApi({
      ...params,
      bot: selected.value?.value,
      search: appliedKeyword.value || undefined,
      status: status.value,
    }),
  {
    isInvalidPage: (error) =>
      error instanceof BotApiError && error.status === 404,
  },
);
const columns: TableColumnsType<CommerceOrder> = [
  { key: 'product', title: '商品与订单号' },
  { key: 'bot', title: '机器人', width: 152 },
  { dataIndex: 'telegram_user_id', title: '用户 ID', width: 184 },
  { align: 'right', key: 'total', title: '订单金额', width: 155 },
  { key: 'status', title: '状态', width: 96 },
  { key: 'created_at', title: '下单时间', width: 124 },
  { fixed: 'right', key: 'action', title: '操作', width: 82 },
];

function search() {
  appliedKeyword.value = keyword.value.trim();
  pagination.page = 1;
  return load();
}

function selectBot(option?: EntityOption) {
  select(option);
  return search();
}

function reset() {
  keyword.value = '';
  status.value = undefined;
  return selectBot();
}

function changePage(next: TablePaginationConfig) {
  pagination.page = next.current ?? 1;
  pagination.pageSize = next.pageSize ?? 20;
  return load();
}

function showDetail(id: string) {
  target.value = items.value.find((item) => item.public_id === id);
}

onMounted(load);
onActivated(() => {
  if (!loading.value) load();
});
onDeactivated(() => {
  target.value = undefined;
});
</script>

<template>
  <ManagementPage
    title="商城订单"
    description="核对商品、付款人和订单金额。实际交付完成后，在订单详情中标记已交付。"
  >
    <Card>
      <template #title>
        <div class="management-toolbar">
          <div class="management-toolbar-actions">
            <EntitySelect
              allow-clear
              class="w-48"
              :has-more="hasMore"
              :loading="listLoading"
              :options="options"
              placeholder="筛选机器人"
              :value="selected?.value"
              @load-more="loadMore"
              @search="searchBots"
              @select="selectBot"
            />
            <Select
              v-model:value="status"
              allow-clear
              aria-label="订单状态"
              class="w-32"
              :options="[
                { label: '待交付', value: 'paid' },
                { label: '已交付', value: 'delivered' },
              ]"
              placeholder="全部状态"
              @change="search"
            />
          </div>
          <ListSearchToolbar
            v-model="keyword"
            label="搜索订单"
            placeholder="订单号、用户 ID 或商品名称"
            @refresh="load"
            @reset="reset"
            @search="search"
          />
        </div>
      </template>
      <Alert
        v-if="failure"
        :message="
          botApiErrorMessage(failure.cause, '订单加载失败，请刷新重试。')
        "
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
            selected || status || appliedKeyword
              ? '未找到符合条件的订单'
              : '暂无订单',
        }"
        :pagination="{
          current: pagination.page,
          pageSize: pagination.pageSize,
          showSizeChanger: true,
          showTotal: (total: number) => `共 ${total} 笔`,
          total: pagination.total,
        }"
        row-key="public_id"
        :scroll="{ x: 990 }"
        @change="changePage"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'product'">
            <div class="break-all font-medium">
              {{ record.product_name }} × {{ record.quantity }}
            </div>
            <div class="text-muted-foreground font-mono text-xs">
              {{ record.public_id }}
            </div>
          </template>
          <template v-else-if="column.key === 'bot'">
            <div class="break-all">{{ record.bot_name }}</div>
            <div class="text-muted-foreground break-all text-xs">
              {{ record.telegram_bot_id }}
            </div>
          </template>
          <template v-else-if="column.key === 'total'">
            <span class="break-all tabular-nums">{{ record.total }}</span>
            {{ record.currency }}
          </template>
          <template v-else-if="column.key === 'status'">
            <Tag v-if="record.status === 'paid'" color="processing">待交付</Tag>
            <Tag v-else color="success">已交付</Tag>
          </template>
          <template v-else-if="column.key === 'created_at'">
            {{ dayjs(record.created_at).format('YYYY-MM-DD') }}
            <div class="text-muted-foreground text-xs tabular-nums">
              {{ dayjs(record.created_at).format('HH:mm:ss') }}
            </div>
          </template>
          <template v-else-if="column.key === 'action'">
            <Button
              size="small"
              type="link"
              :disabled="loading"
              @click="showDetail(record.public_id)"
            >
              详情
            </Button>
          </template>
        </template>
      </Table>
    </Card>
    <OrderDetail
      v-if="target"
      :key="target.public_id"
      :target="target"
      @close="target = undefined"
      @updated="load"
    />
  </ManagementPage>
</template>
