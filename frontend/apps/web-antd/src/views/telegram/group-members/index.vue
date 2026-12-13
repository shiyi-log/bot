<script lang="ts" setup>
import type { TableColumnsType } from 'ant-design-vue';

import type { TelegramGroupMember } from '#/api/telegram-directory';

import dayjs from 'dayjs';

import { getTelegramGroupMembersApi } from '#/api/telegram-directory';

import ManagementPage from '../components/management-page.vue';
import DirectoryTable from '../directory-table.vue';

const columns: TableColumnsType<TelegramGroupMember> = [
  {
    title: '机器人',
    dataIndex: 'bot_name',
    key: 'bot_name',
    fixed: 'left',
    width: 180,
  },
  { title: '群组', dataIndex: 'group_title', key: 'group_title', width: 220 },
  {
    title: '群组 ID',
    dataIndex: 'group_telegram_id',
    key: 'group_telegram_id',
    width: 190,
  },
  {
    title: '用户 ID',
    dataIndex: 'telegram_user_id',
    key: 'telegram_user_id',
    width: 180,
  },
  { title: '用户名', dataIndex: 'username', key: 'username', width: 180 },
  { title: '姓名', key: 'name', width: 180 },
  {
    title: '发言数',
    dataIndex: 'message_count',
    key: 'message_count',
    width: 100,
  },
  {
    title: '首次发言',
    dataIndex: 'first_spoke_at',
    key: 'first_spoke_at',
    width: 180,
  },
  {
    title: '最后发言',
    dataIndex: 'last_spoke_at',
    key: 'last_spoke_at',
    width: 180,
  },
];

function formatDate(value: string) {
  return dayjs(value).format('YYYY-MM-DD HH:mm:ss');
}
</script>

<template>
  <ManagementPage
    description="查看当前机器人记录的群组发言成员，资料随下一次发言更新。"
    title="群组成员"
  >
    <DirectoryTable
      v-slot="{ column, record }"
      :columns="columns"
      :query="getTelegramGroupMembersApi"
      :width="1590"
      label="搜索群组成员"
      placeholder="搜索群组、用户 ID、用户名或姓名"
      route-name="TelegramGroupMembers"
      title="发言成员"
    >
      <template v-if="column.key === 'bot_name'">
        {{ record.bot_name }}
      </template>
      <template v-else-if="column.key === 'group_title'">
        {{ record.group_title || record.group_telegram_id }}
      </template>
      <template v-else-if="column.key === 'username'">
        {{ record.username ? `@${record.username}` : '-' }}
      </template>
      <template v-else-if="column.key === 'name'">
        {{
          [record.first_name, record.last_name].filter(Boolean).join(' ') || '-'
        }}
      </template>
      <template
        v-else-if="
          column.key === 'first_spoke_at' || column.key === 'last_spoke_at'
        "
      >
        {{ formatDate(record[column.key]) }}
      </template>
    </DirectoryTable>
  </ManagementPage>
</template>
