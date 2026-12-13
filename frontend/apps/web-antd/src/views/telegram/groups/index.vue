<script lang="ts" setup>
import type { TableColumnsType } from 'ant-design-vue';

import type { TelegramGroup } from '#/api/telegram-directory';

import { useRouter } from 'vue-router';

import { Button, Tag } from 'ant-design-vue';
import dayjs from 'dayjs';

import { getTelegramGroupsApi } from '#/api/telegram-directory';

import ManagementPage from '../components/management-page.vue';
import DirectoryTable from '../directory-table.vue';

const router = useRouter();
const columns: TableColumnsType<TelegramGroup> = [
  {
    title: 'Telegram 群组 ID',
    dataIndex: 'telegram_id',
    key: 'telegram_id',
    fixed: 'left',
    width: 200,
  },
  { title: '机器人', dataIndex: 'bot_name', key: 'bot_name', width: 180 },
  { title: '群组名称', dataIndex: 'title', key: 'title', width: 240 },
  { title: '公开用户名', dataIndex: 'username', key: 'username', width: 180 },
  { title: '类型', dataIndex: 'group_type', key: 'group_type', width: 120 },
  {
    title: '消息数',
    dataIndex: 'message_count',
    key: 'message_count',
    width: 100,
  },
  { title: '状态', dataIndex: 'is_active', key: 'is_active', width: 100 },
  {
    title: '成员数',
    dataIndex: 'member_count',
    key: 'member_count',
    width: 100,
  },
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
  { title: '操作', key: 'action', fixed: 'right', width: 110 },
];

const groupTypeLabels: Record<string, string> = {
  channel: '频道',
  group: '群组',
  supergroup: '超级群组',
};

function formatDate(value: null | string) {
  return value ? dayjs(value).format('YYYY-MM-DD HH:mm:ss') : '-';
}

function viewMembers(group: TelegramGroup) {
  router.push({
    path: '/admin/telegram-group-members',
    query: { bot: String(group.bot), group: String(group.id) },
  });
}
</script>

<template>
  <ManagementPage
    description="查看当前机器人记录的群组、发言人数和消息数。"
    title="Telegram 群组"
  >
    <DirectoryTable
      v-slot="{ column, record }"
      :columns="columns"
      :query="getTelegramGroupsApi"
      :width="1700"
      label="搜索 Telegram 群组"
      placeholder="搜索群组 ID、名称或用户名"
      route-name="TelegramGroups"
      title="群组列表"
    >
      <template v-if="column.key === 'username'">
        {{ record.username ? `@${record.username}` : '-' }}
      </template>
      <template v-else-if="column.key === 'group_type'">
        <Tag color="blue">
          {{ groupTypeLabels[record.group_type] || record.group_type }}
        </Tag>
      </template>
      <template v-else-if="column.key === 'is_active'">
        <Tag :color="record.is_active ? 'success' : 'default'">
          {{ record.is_active ? '活跃' : '停用' }}
        </Tag>
      </template>
      <template v-else-if="column.key === 'action'">
        <Button
          v-if="record.group_type !== 'channel'"
          size="small"
          type="link"
          @click="viewMembers(record as TelegramGroup)"
        >
          查看成员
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
  </ManagementPage>
</template>
