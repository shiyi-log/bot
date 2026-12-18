<script lang="ts" setup>
import type { TableColumnsType } from 'ant-design-vue';

import type { TelegramUser } from '#/api/telegram-directory';

import { computed, shallowRef, watch } from 'vue';
import { useRoute } from 'vue-router';

import { Button, Tag } from 'ant-design-vue';
import dayjs from 'dayjs';

import { getTelegramUsersApi } from '#/api/telegram-directory';
import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';
import DirectoryTable from '../directory-table.vue';
import NotificationSettings from './notification-settings.vue';

const auth = useAuthStore();
const route = useRoute();
const selectedUser = shallowRef<TelegramUser>();
const canManage = computed(
  () =>
    auth.can('directory.read') &&
    auth.can('settings.manage') &&
    auth.moduleEnabled('directory'),
);
watch([() => route.fullPath, () => auth.session?.user?.id, canManage], () => {
  selectedUser.value = undefined;
});
const showBalances = computed(
  () => auth.can('commerce.orders') && auth.moduleEnabled('commerce'),
);
const actions: TableColumnsType<TelegramUser> = [
  { title: '操作', key: 'notifications', fixed: 'right', width: 110 },
];
const balanceColumns: TableColumnsType<TelegramUser> = [
  {
    title: 'TRX 余额',
    dataIndex: 'trx_balance',
    key: 'trx_balance',
    align: 'right',
    width: 190,
  },
  {
    title: 'USDT 余额',
    dataIndex: 'usdt_balance',
    key: 'usdt_balance',
    align: 'right',
    width: 190,
  },
];
const columns = computed<TableColumnsType<TelegramUser>>(() => [
  {
    title: 'Telegram 用户 ID',
    dataIndex: 'telegram_id',
    key: 'telegram_id',
    fixed: 'left',
    width: 190,
  },
  { title: '机器人', dataIndex: 'bot_name', key: 'bot_name', width: 180 },
  { title: '用户名', dataIndex: 'username', key: 'username', width: 180 },
  { title: '姓名', key: 'name', width: 180 },
  ...(showBalances.value ? balanceColumns : []),
  {
    title: '语言',
    dataIndex: 'language_code',
    key: 'language_code',
    width: 100,
  },
  {
    title: '消息数',
    dataIndex: 'message_count',
    key: 'message_count',
    width: 100,
  },
  { title: '状态', dataIndex: 'is_active', key: 'is_active', width: 120 },
  {
    title: '首次出现',
    dataIndex: 'first_seen_at',
    key: 'first_seen_at',
    width: 180,
  },
  {
    title: '最近活跃',
    dataIndex: 'last_seen_at',
    key: 'last_seen_at',
    width: 180,
  },
  ...(canManage.value ? actions : []),
]);

function formatDate(value: null | string) {
  return value ? dayjs(value).format('YYYY-MM-DD HH:mm:ss') : '-';
}
</script>

<template>
  <ManagementPage
    :description="
      showBalances
        ? '查看当前机器人的用户、商城可用余额和消息数。'
        : '查看当前机器人收到过消息的用户及其消息数。'
    "
    title="Telegram 用户"
  >
    <DirectoryTable
      v-slot="{ column, record }"
      :columns="columns"
      :query="getTelegramUsersApi"
      :width="(showBalances ? 1800 : 1420) + (canManage ? 110 : 0)"
      label="搜索 Telegram 用户"
      placeholder="搜索 ID、用户名或姓名"
      route-name="TelegramUsers"
      title="用户列表"
    >
      <template v-if="column.key === 'username'">
        {{ record.username ? `@${record.username}` : '-' }}
      </template>
      <template v-else-if="column.key === 'name'">
        {{
          [record.first_name, record.last_name].filter(Boolean).join(' ') || '-'
        }}
      </template>
      <template
        v-else-if="
          column.key === 'trx_balance' || column.key === 'usdt_balance'
        "
      >
        <span class="tabular-nums">{{ record[column.key] ?? '—' }}</span>
      </template>
      <template v-else-if="column.key === 'is_active'">
        <Tag :color="record.is_active ? 'success' : 'default'">
          {{ record.is_active ? '活跃' : '停用' }}
        </Tag>
        <Tag v-if="record.is_bot" color="blue">Bot</Tag>
      </template>
      <template v-else-if="column.key === 'notifications' && canManage">
        <Button
          v-if="!record.is_bot"
          size="small"
          type="link"
          @click="selectedUser = record as TelegramUser"
        >
          通知参数
        </Button>
        <span v-else>－</span>
      </template>
      <template
        v-else-if="
          column.key === 'first_seen_at' || column.key === 'last_seen_at'
        "
      >
        {{ formatDate(record[column.key]) }}
      </template>
    </DirectoryTable>
    <NotificationSettings
      v-if="selectedUser && canManage"
      :key="`${selectedUser.bot}:${selectedUser.id}`"
      :user="selectedUser"
      @close="selectedUser = undefined"
    />
  </ManagementPage>
</template>
