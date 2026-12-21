<script lang="ts" setup>
import type { TableColumnsType } from 'ant-design-vue';

import type { TelegramUser } from '#/api/telegram-directory';

import { Tag } from 'ant-design-vue';
import dayjs from 'dayjs';

import { getTelegramUsersApi } from '#/api/telegram-directory';

import ManagementPage from '../components/management-page.vue';
import DirectoryTable from '../directory-table.vue';

const columns: TableColumnsType<TelegramUser> = [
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
];

function formatDate(value: null | string) {
  return value ? dayjs(value).format('YYYY-MM-DD HH:mm:ss') : '-';
}
</script>

<template>
  <ManagementPage
    description="查看当前机器人收到过消息的用户及其消息数。"
    title="Telegram 用户"
  >
    <DirectoryTable
      v-slot="{ column, record }"
      :columns="columns"
      :query="getTelegramUsersApi"
      :width="1420"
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
      <template v-else-if="column.key === 'is_active'">
        <Tag :color="record.is_active ? 'success' : 'default'">
          {{ record.is_active ? '活跃' : '停用' }}
        </Tag>
        <Tag v-if="record.is_bot" color="blue">Bot</Tag>
      </template>
      <template
        v-else-if="
          column.key === 'first_seen_at' || column.key === 'last_seen_at'
        "
      >
        {{ formatDate(record[column.key]) }}
      </template>
    </DirectoryTable>
  </ManagementPage>
</template>
