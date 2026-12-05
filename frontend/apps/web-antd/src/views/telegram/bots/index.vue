<script lang="ts" setup>
import type { TelegramBot } from '#/api/telegram-bots';
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import { onMounted, shallowRef, useTemplateRef } from 'vue';
import { useRouter } from 'vue-router';

import {
  Button,
  Card,
  Input,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
  message,
} from 'ant-design-vue';
import dayjs from 'dayjs';

import { botApiErrorMessage } from '#/api/bot-api-error';
import {
  cloneTelegramBotApi,
  deleteTelegramBotApi,
  getTelegramBotsApi,
} from '#/api/telegram-bots';

import ManagementPage from '../components/management-page.vue';
import { useLatestList } from '../use-latest-list';
import BotEditorModal from './bot-editor-modal.vue';
import { tokenStatus } from './credential-status';
import { useBotEnabled } from './use-bot-enabled';

const router = useRouter();
const editorModal = useTemplateRef('editorModal');
const keyword = shallowRef('');
const enabledFilter = shallowRef<'' | 'disabled' | 'enabled'>('');
const {
  items,
  load: loadData,
  loading,
  pagination,
} = useLatestList(
  (params) =>
    getTelegramBotsApi(
      {
        ...params,
        enabled: enabledFilter.value
          ? enabledFilter.value === 'enabled'
          : undefined,
        search: keyword.value.trim(),
      },
      { pageHandlesError: true },
    ),
  {
    onError: (error) =>
      message.error(botApiErrorMessage(error, '加载机器人失败')),
    retainOnError: true,
  },
);
const { toggleBotEnabled, updatingEnabledIds } =
  useBotEnabled(refreshUpdatedBot);

const columns: TableColumnsType<TelegramBot> = [
  { title: '名称', dataIndex: 'name', key: 'name', fixed: 'left', width: 180 },
  { title: '用户名', dataIndex: 'username', key: 'username', width: 170 },
  {
    title: 'Telegram ID',
    dataIndex: 'telegram_id',
    key: 'telegram_id',
    width: 180,
  },
  {
    title: '机器人令牌',
    dataIndex: 'credential_configured',
    key: 'credential_configured',
    width: 150,
  },
  { title: '启用状态', dataIndex: 'enabled', key: 'enabled', width: 110 },
  {
    title: '欢迎消息',
    dataIndex: 'welcome_enabled',
    key: 'welcome_enabled',
    width: 110,
  },
  {
    title: '克隆权限',
    dataIndex: 'clone_enabled',
    key: 'clone_enabled',
    width: 110,
  },
  {
    title: '按钮数',
    dataIndex: 'button_count',
    key: 'button_count',
    width: 90,
  },
  { title: '更新时间', dataIndex: 'updated_at', key: 'updated_at', width: 180 },
  { title: '操作', key: 'actions', fixed: 'right', width: 280 },
];

function asTelegramBot(record: unknown) {
  return record as TelegramBot;
}

async function refreshUpdatedBot(updated: TelegramBot) {
  if (
    enabledFilter.value &&
    (enabledFilter.value === 'enabled') !== updated.enabled
  ) {
    const currentlyVisible = items.value.some((item) => item.id === updated.id);
    items.value = items.value.filter((item) => item.id !== updated.id);
    if (currentlyVisible && !items.value.length && pagination.page > 1) {
      pagination.page -= 1;
    }
  } else {
    items.value = items.value.map((item) =>
      item.id === updated.id ? updated : item,
    );
  }
  await loadData();
}

async function removeBot(id: number) {
  try {
    await deleteTelegramBotApi(id);
    message.success('机器人已删除');
    if (
      items.value.length === 1 &&
      items.value[0]?.id === id &&
      pagination.page > 1
    ) {
      pagination.page -= 1;
    }
    await loadData();
  } catch {
    // 请求拦截器已显示删除失败。
  }
}

async function cloneBot(id: number) {
  try {
    await cloneTelegramBotApi(id, { billing_plan: 'standard' });
    message.success('机器人已克隆，默认停用且未复制令牌配置');
    await loadData();
  } catch {
    // 请求拦截器已显示克隆失败。
  }
}

function openButtons(id: number) {
  router.push({
    path: '/admin/telegram-buttons',
    query: { bot: String(id) },
  });
}

function search() {
  pagination.page = 1;
  loadData();
}

function resetFilters() {
  keyword.value = '';
  enabledFilter.value = '';
  pagination.page = 1;
  loadData();
}

function handleTableChange(next: TablePaginationConfig) {
  pagination.page = next.current || 1;
  pagination.pageSize = next.pageSize || 20;
  loadData();
}

function formatDate(value: string) {
  return dayjs(value).format('YYYY-MM-DD HH:mm:ss');
}

onMounted(loadData);
</script>

<template>
  <ManagementPage title="机器人管理">
    <template #description>
      <p>
        启停和令牌变更由常驻轮询进程应用。首次使用时，在服务端运行
        <code>ENABLE_TELEGRAM_NETWORK=1 uv run python manage.py run_bot</code>。
      </p>
    </template>
    <Card>
      <template #title>
        <div class="management-toolbar">
          <h2 class="text-base font-semibold">机器人列表</h2>
          <div class="management-toolbar-actions">
            <Select
              v-model:value="enabledFilter"
              allow-clear
              aria-label="按机器人启用状态筛选"
              placeholder="启用状态"
              style="width: 130px"
              @change="search"
            >
              <Select.Option value="enabled">已启用</Select.Option>
              <Select.Option value="disabled">已停用</Select.Option>
            </Select>
            <Input.Search
              v-model:value="keyword"
              allow-clear
              enter-button="搜索"
              placeholder="搜索名称、用户名或 Telegram ID"
              aria-label="搜索机器人"
              class="management-search"
              @search="search"
            />
            <Button @click="resetFilters">重置</Button>
            <Button @click="loadData">刷新</Button>
            <Button type="primary" @click="editorModal?.open()"
              >新增机器人</Button
            >
          </div>
        </div>
      </template>
      <Table
        :columns="columns"
        :data-source="items"
        :loading="loading"
        :pagination="{
          current: pagination.page,
          pageSize: pagination.pageSize,
          total: pagination.total,
          showSizeChanger: true,
          showTotal: (total: number) => `共 ${total} 条`,
        }"
        row-key="id"
        :scroll="{ x: 1570 }"
        sticky
        @change="handleTableChange"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'username'">
            {{ record.username ? `@${record.username}` : '-' }}
          </template>
          <template v-else-if="column.key === 'telegram_id'">
            {{ record.telegram_id ?? '-' }}
          </template>
          <template v-else-if="column.key === 'credential_configured'">
            <Tag :color="record.credential_configured ? 'success' : 'warning'">
              {{
                tokenStatus(
                  record.credential_configured,
                  record.credential_source,
                )
              }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'enabled'">
            <Tag :color="record.enabled ? 'success' : 'default'">
              {{ record.enabled ? '已启用' : '已停用' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'welcome_enabled'">
            <Tag :color="record.welcome_enabled ? 'processing' : 'default'">
              {{ record.welcome_enabled ? '发送' : '关闭' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'clone_enabled'">
            <Tag :color="record.clone_enabled ? 'processing' : 'default'">
              {{ record.clone_enabled ? '允许' : '禁止' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'button_count'">
            <Button size="small" type="link" @click="openButtons(record.id)">
              {{ record.button_count }}
            </Button>
          </template>
          <template v-else-if="column.key === 'updated_at'">
            {{ formatDate(record.updated_at) }}
          </template>
          <template v-else-if="column.key === 'actions'">
            <Space :size="4">
              <Button
                :danger="record.enabled"
                :loading="updatingEnabledIds.has(record.id)"
                size="small"
                type="link"
                @click="toggleBotEnabled(asTelegramBot(record))"
              >
                {{ record.enabled ? '停止' : '启动' }}
              </Button>
              <Button
                size="small"
                type="link"
                @click="editorModal?.open(asTelegramBot(record))"
                >编辑</Button
              >
              <Popconfirm
                v-if="record.clone_enabled"
                title="复制欢迎配置和按钮并创建一个停用机器人？"
                @confirm="cloneBot(record.id)"
              >
                <Button size="small" type="link">克隆</Button>
              </Popconfirm>
              <Button size="small" type="link" @click="openButtons(record.id)"
                >按钮</Button
              >
              <Popconfirm
                title="删除机器人会同时删除它的按钮配置，确认继续？"
                @confirm="removeBot(record.id)"
              >
                <Button danger size="small" type="link">删除</Button>
              </Popconfirm>
            </Space>
          </template>
        </template>
      </Table>
    </Card>

    <BotEditorModal ref="editorModal" :on-saved="loadData" />
  </ManagementPage>
</template>
