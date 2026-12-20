<script lang="ts" setup>
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import type { TelegramBot } from '#/api/telegram-bots';

import { computed, onMounted, shallowRef, useTemplateRef } from 'vue';
import { useRouter } from 'vue-router';

import { MessageSquareCode, Plus, RotateCw } from '@vben/icons';

import {
  Alert,
  Button,
  Card,
  Input,
  message,
  Popconfirm,
  Select,
  Space,
  Table,
  Tag,
} from 'ant-design-vue';
import dayjs from 'dayjs';

import { botApiErrorMessage } from '#/api/bot-api-error';
import {
  cloneTelegramBotApi,
  deleteTelegramBotApi,
  getTelegramBotsApi,
} from '#/api/telegram-bots';
import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';
import { useLatestList } from '../use-latest-list';
import BotEditorModal from './bot-editor-modal.vue';
import { tokenStatus } from './credential-status';
import PrivateSupportModal from './private-support-modal.vue';
import { useBotEnabled } from './use-bot-enabled';
import { useBotListAutoRefresh } from './use-bot-list-auto-refresh';

const router = useRouter();
const auth = useAuthStore();
const canOpenButtons = computed(
  () => auth.can('buttons.read') && auth.moduleEnabled('buttons'),
);
const canOpenSupport = computed(
  () => auth.can('support.manage') && auth.moduleEnabled('support'),
);
const canOpenRechargeSettings = computed(
  () => auth.can('commerce.orders') && auth.moduleEnabled('recharge'),
);
const editorModal = useTemplateRef('editorModal');
const privateSupportModal = useTemplateRef('privateSupportModal');
const keyword = shallowRef('');
const appliedKeyword = shallowRef('');
const enabledFilter = shallowRef<'disabled' | 'enabled'>();
const {
  cancelRefresh,
  failure,
  items,
  load: loadData,
  loading,
  pagination,
  refresh,
} = useLatestList(
  (params, signal) =>
    getTelegramBotsApi(
      {
        ...params,
        enabled: enabledFilter.value
          ? enabledFilter.value === 'enabled'
          : undefined,
        search: appliedKeyword.value,
      },
      { pageHandlesError: true, signal },
    ),
  {
    retainOnError: true,
  },
);
const { toggleBotEnabled, updatingEnabledIds } =
  useBotEnabled(refreshUpdatedBot);

const columns: TableColumnsType<TelegramBot> = [
  {
    title: '机器人',
    dataIndex: 'name',
    key: 'name',
    fixed: 'left',
    width: 220,
  },
  { title: '启用状态', dataIndex: 'enabled', key: 'enabled', width: 108 },
  {
    title: '令牌来源',
    dataIndex: 'credential_configured',
    key: 'credential_configured',
    width: 126,
  },
  {
    title: 'Telegram ID',
    dataIndex: 'telegram_id',
    key: 'telegram_id',
    width: 148,
  },
  {
    title: '欢迎消息',
    dataIndex: 'welcome_enabled',
    key: 'welcome_enabled',
    width: 96,
  },
  {
    title: '克隆权限',
    dataIndex: 'clone_enabled',
    key: 'clone_enabled',
    width: 96,
  },
  {
    title: '按钮数',
    dataIndex: 'button_count',
    key: 'button_count',
    width: 76,
  },
  { title: '更新时间', dataIndex: 'updated_at', key: 'updated_at', width: 164 },
  { title: '操作', key: 'actions', fixed: 'right', width: 370 },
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
    if (currentlyVisible && items.value.length === 0 && pagination.page > 1) {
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
  if (!auth.moduleEnabled('clone')) return;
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

function openRechargeSettings(id: number) {
  router.push({
    path: '/admin/commerce/recharges',
    query: { bot: String(id) },
  });
}

function search() {
  appliedKeyword.value = keyword.value.trim();
  pagination.page = 1;
  loadData();
}

function resetFilters() {
  keyword.value = '';
  enabledFilter.value = undefined;
  search();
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
useBotListAutoRefresh(refresh, cancelRefresh);
</script>

<template>
  <ManagementPage
    :description="
      auth.can('bots.manage')
        ? '管理机器人令牌、欢迎消息和启用状态。'
        : '管理机器人名称、欢迎消息和启用状态。'
    "
    title="机器人管理"
  >
    <Card class="bot-directory">
      <template #title>
        <div class="management-toolbar">
          <h2 class="text-base font-semibold">机器人列表</h2>
          <Button
            v-if="auth.can('bots.manage')"
            type="primary"
            @click="editorModal?.open()"
          >
            <template #icon><Plus :size="15" aria-hidden="true" /></template>
            新增机器人
          </Button>
        </div>
      </template>

      <div class="management-toolbar bot-directory-filters">
        <div class="management-toolbar-actions">
          <Input.Search
            v-model:value="keyword"
            allow-clear
            enter-button="搜索"
            placeholder="搜索名称、用户名或 Telegram ID"
            aria-label="搜索机器人"
            class="management-search"
            @search="search"
          />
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
          <Button @click="resetFilters">重置</Button>
          <Button :loading="loading" @click="loadData">
            <template v-if="!loading" #icon>
              <RotateCw :size="14" aria-hidden="true" />
            </template>
            刷新
          </Button>
        </div>
      </div>

      <Alert
        v-if="failure"
        class="mb-3"
        :description="botApiErrorMessage(failure.cause, '请点击刷新重试。')"
        message="加载机器人列表失败"
        show-icon
        type="error"
      />

      <Table
        v-if="!failure || items.length > 0"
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
        :scroll="{ x: 1354 }"
        sticky
        @change="handleTableChange"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'name'">
            <div class="bot-identity">
              <span class="bot-identity-icon">
                <MessageSquareCode :size="16" aria-hidden="true" />
              </span>
              <span class="bot-identity-text">
                <strong :title="record.telegram_name || record.name">
                  {{ record.telegram_name || record.name }}
                </strong>
                <span v-if="record.username" :title="`@${record.username}`">
                  @{{ record.username }}
                </span>
                <span
                  v-if="
                    record.telegram_name && record.telegram_name !== record.name
                  "
                  :title="`本地名称 ${record.name}`"
                >
                  本地名称 {{ record.name }}
                </span>
              </span>
            </div>
          </template>
          <template v-else-if="column.key === 'telegram_id'">
            <span class="bot-id">{{ record.telegram_id ?? '—' }}</span>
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
            <span class="bot-state" :class="{ 'bot-state-on': record.enabled }">
              {{ record.enabled ? '已启用' : '已停用' }}
            </span>
          </template>
          <template v-else-if="column.key === 'welcome_enabled'">
            <Tag v-if="!auth.moduleEnabled('welcome')">模块停用</Tag>
            <Tag
              v-else
              :color="record.welcome_enabled ? 'processing' : 'default'"
            >
              {{ record.welcome_enabled ? '发送' : '关闭' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'clone_enabled'">
            <Tag v-if="!auth.moduleEnabled('clone')">模块停用</Tag>
            <Tag
              v-else
              :color="record.clone_enabled ? 'processing' : 'default'"
            >
              {{ record.clone_enabled ? '允许' : '禁止' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'button_count'">
            <Button
              v-if="canOpenButtons"
              size="small"
              type="link"
              @click="openButtons(record.id)"
            >
              {{ record.button_count }}
            </Button>
            <span v-else>{{ record.button_count }}</span>
          </template>
          <template v-else-if="column.key === 'updated_at'">
            <time class="bot-id" :datetime="record.updated_at">
              {{ formatDate(record.updated_at) }}
            </time>
          </template>
          <template v-else-if="column.key === 'actions'">
            <Space :size="0">
              <Button
                v-if="auth.can('bots.operate')"
                :danger="record.enabled"
                :loading="updatingEnabledIds.has(record.id)"
                size="small"
                type="link"
                @click="toggleBotEnabled(asTelegramBot(record))"
              >
                {{ record.enabled ? '停止' : '启动' }}
              </Button>
              <Button
                v-if="auth.can('bots.operate')"
                size="small"
                type="link"
                @click="editorModal?.open(asTelegramBot(record))"
              >
                编辑
              </Button>
              <Popconfirm
                v-if="
                  auth.can('bots.manage') &&
                  auth.moduleEnabled('clone') &&
                  record.clone_enabled
                "
                title="复制欢迎配置和按钮并创建一个停用机器人？"
                @confirm="cloneBot(record.id)"
              >
                <Button size="small" type="link">克隆</Button>
              </Popconfirm>
              <Button
                v-if="canOpenButtons"
                size="small"
                type="link"
                @click="openButtons(record.id)"
              >
                按钮
              </Button>
              <Button
                v-if="
                  auth.can('broadcasts.manage') &&
                  auth.moduleEnabled('broadcasts')
                "
                size="small"
                type="link"
                @click="
                  router.push({
                    name: 'TelegramBroadcasts',
                    query: { bot: String(record.id) },
                  })
                "
              >
                群发
              </Button>
              <Button
                v-if="canOpenSupport"
                size="small"
                type="link"
                @click="privateSupportModal?.open(asTelegramBot(record))"
              >
                客服设置
              </Button>
              <Button
                v-if="canOpenRechargeSettings"
                size="small"
                type="link"
                @click="openRechargeSettings(record.id)"
              >
                充值设置
              </Button>
              <Popconfirm
                v-if="auth.can('bots.manage')"
                title="删除机器人会同时删除按钮配置和群发记录，确认继续？"
                @confirm="removeBot(record.id)"
              >
                <Button danger size="small" type="link">删除</Button>
              </Popconfirm>
            </Space>
          </template>
        </template>
      </Table>
    </Card>

    <details class="bot-runtime-note">
      <summary>机器人如何应用启停与令牌变更</summary>
      <p>
        常驻轮询进程会应用这两项变更。首次使用时，在服务端运行
        <code>ENABLE_TELEGRAM_NETWORK=1 uv run python manage.py run_bot</code>。
      </p>
    </details>

    <BotEditorModal
      v-if="auth.can('bots.operate')"
      ref="editorModal"
      :can-manage="auth.can('bots.manage')"
      :on-saved="loadData"
    />
    <PrivateSupportModal v-if="canOpenSupport" ref="privateSupportModal" />
  </ManagementPage>
</template>

<style scoped>
.bot-directory-filters {
  margin-block-end: 1rem;
}

.bot-directory-filters .management-toolbar-actions {
  width: 100%;
}

.bot-directory :deep(.ant-btn .lucide) {
  display: inline-block;
  vertical-align: -0.14em;
}

.bot-identity {
  display: flex;
  gap: 0.7rem;
  align-items: center;
  min-width: 0;
}

.bot-identity-icon {
  display: grid;
  flex: 0 0 2.125rem;
  place-items: center;
  width: 2.125rem;
  height: 2.125rem;
  color: var(--bot-muted, var(--management-secondary));
  background: var(--bot-canvas, var(--management-canvas));
  border: 1px solid var(--bot-border, var(--management-divider));
  border-radius: 0.475rem;
}

.bot-identity-text {
  display: grid;
  gap: 0.12rem;
  min-width: 0;
}

.bot-identity-text > * {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.bot-identity-text > span,
.bot-id {
  font-size: 0.8125rem;
  font-variant-numeric: tabular-nums;
  color: var(--bot-muted, var(--management-secondary));
}

.bot-state {
  display: inline-flex;
  gap: 0.45em;
  align-items: center;
  color: var(--bot-muted, var(--management-secondary));
  white-space: nowrap;
}

.bot-state::before {
  width: 0.43em;
  height: 0.43em;
  content: '';
  background: currentcolor;
  border-radius: 50%;
}

.bot-state-on {
  font-weight: 650;
  color: var(--bot-accent, var(--management-focus));
}

.bot-runtime-note {
  margin-block-start: 1rem;
  font-size: 0.8125rem;
  line-height: 1.65;
  color: var(--bot-muted, var(--management-secondary));
  overflow-wrap: anywhere;
}

.bot-runtime-note > summary {
  width: fit-content;
  padding-block: 0.375rem;
  cursor: pointer;
}

.bot-runtime-note > p {
  margin: 0.2rem 0 0 1rem;
}
</style>
