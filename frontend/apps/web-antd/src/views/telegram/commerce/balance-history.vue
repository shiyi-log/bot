<script setup lang="ts">
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import type { BalanceAdjustment, BalanceOwner } from '#/api/commerce-balances';
import type { TelegramUser } from '#/api/telegram-directory';

import { onBeforeUnmount, onMounted } from 'vue';

import { Alert, Button, Modal, Table } from 'ant-design-vue';

import { getBalanceAdjustmentsApi } from '#/api/commerce-balances';

import { useLatestList } from '../use-latest-list';
import { formatCommerceTime } from './commerce-display';

const props = defineProps<{ owner: BalanceOwner; user: TelegramUser }>();
const emit = defineEmits<{ close: [] }>();
const lifetime = new AbortController();
const { clear, failure, items, load, loading, pagination } = useLatestList(
  (page) => getBalanceAdjustmentsApi(props.owner, page, lifetime.signal),
);
const columns: TableColumnsType<BalanceAdjustment> = [
  { title: '调账单号 / 时间', key: 'order', width: 205 },
  { title: '调整金额', key: 'amount', align: 'right', width: 210 },
  { title: '调整前 → 调整后', key: 'balances', align: 'right', width: 200 },
  { title: '操作员 / 原因', key: 'operator', width: 230 },
];

function changePage(next: TablePaginationConfig) {
  pagination.page = next.current ?? 1;
  pagination.pageSize = next.pageSize ?? 20;
  void load();
}

onMounted(load);
onBeforeUnmount(() => {
  clear();
  lifetime.abort();
});
</script>

<template>
  <Modal
    open
    title="调账记录"
    :width="950"
    :footer="null"
    @cancel="emit('close')"
  >
    <p class="my-4 break-all">
      {{ user.bot_name }} · #{{ owner.bot }} · Telegram 用户
      {{ owner.telegram_user_id }}
    </p>
    <Alert
      v-if="failure"
      type="error"
      show-icon
      message="无法加载调账记录，请重试。"
    >
      <template #action>
        <Button :loading="loading" @click="load">重试</Button>
      </template>
    </Alert>
    <Table
      v-else
      row-key="public_id"
      :data-source="items"
      :loading="loading"
      :columns="columns"
      :locale="{ emptyText: '暂无调账记录' }"
      :scroll="{ x: 845 }"
      :pagination="{
        current: pagination.page,
        pageSize: pagination.pageSize,
        total: pagination.total,
        showSizeChanger: true,
        showTotal: (total: number) => `共 ${total} 条`,
      }"
      @change="changePage"
    >
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'order'">
          <div class="break-all">{{ record.public_id }}</div>
          <span class="text-muted-foreground text-xs">
            {{ formatCommerceTime(record.created_at) }}
          </span>
        </template>
        <template v-else-if="column.key === 'amount'">
          <strong class="tabular-nums">
            {{ record.amount.startsWith('-') ? '' : '+' }}{{ record.amount }}
            {{ record.currency }}
          </strong>
        </template>
        <template v-else-if="column.key === 'balances'">
          <div class="text-muted-foreground tabular-nums">
            {{ record.balance_before }}
          </div>
          <div class="tabular-nums">→ {{ record.balance_after }}</div>
        </template>
        <template v-else-if="column.key === 'operator'">
          <div class="break-all font-medium">{{ record.operator }}</div>
          <div class="text-muted-foreground break-all">{{ record.reason }}</div>
        </template>
      </template>
    </Table>
  </Modal>
</template>
