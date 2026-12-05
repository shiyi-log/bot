<script lang="ts" setup>
import type { TelegramLoginAccount } from '#/api/telegram-accounts';
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import { onMounted, reactive, shallowRef, useTemplateRef } from 'vue';

import {
  Alert,
  Button,
  Card,
  Input,
  Popconfirm,
  Space,
  Table,
  Tag,
  message,
} from 'ant-design-vue';
import dayjs from 'dayjs';

import { botApiErrorMessage } from '#/api/bot-api-error';
import {
  checkTelegramLoginAccountApi,
  deleteTelegramLoginAccountApi,
  getTelegramLoginAccountsApi,
} from '#/api/telegram-accounts';

import ManagementPage from '../components/management-page.vue';
import { useLatestList } from '../use-latest-list';
import AccountLoginModal from './account-login-modal.vue';

const loginModal = useTemplateRef('loginModal');
const checkingAccountIds = reactive(new Set<number>());
const keyword = shallowRef('');
const {
  items: accounts,
  load: loadAccounts,
  loading,
  pagination,
} = useLatestList(
  (params) =>
    getTelegramLoginAccountsApi({ ...params, search: keyword.value.trim() }),
  {
    onError: (error) =>
      message.error(botApiErrorMessage(error, '加载 Telegram 账号失败')),
    retainOnError: true,
  },
);

const columns: TableColumnsType<TelegramLoginAccount> = [
  {
    title: '标签',
    dataIndex: 'label',
    key: 'label',
    fixed: 'left',
    width: 160,
  },
  { title: '手机号', dataIndex: 'phone', key: 'phone', width: 170 },
  {
    title: 'Telegram ID',
    dataIndex: 'telegram_id',
    key: 'telegram_id',
    width: 170,
  },
  { title: '用户名', dataIndex: 'username', key: 'username', width: 150 },
  { title: '姓名', key: 'name', width: 160 },
  { title: '状态', dataIndex: 'status', key: 'status', width: 140 },
  {
    title: '最近错误',
    dataIndex: 'last_error',
    key: 'last_error',
    ellipsis: true,
    width: 260,
  },
  {
    title: '最近检查',
    dataIndex: 'last_checked_at',
    key: 'last_checked_at',
    width: 180,
  },
  { title: '更新时间', dataIndex: 'updated_at', key: 'updated_at', width: 180 },
  { title: '操作', key: 'actions', fixed: 'right', width: 260 },
];

const statusTextMap: Record<string, string> = {
  code_sent: '等待验证码',
  error: '登录失败',
  logged_in: '已登录',
  password_required: '等待二级密码',
  pending: '处理中',
  session_expired: '会话失效',
};

function statusText(status: string) {
  return statusTextMap[status] || status || '-';
}

function statusColor(status: string) {
  if (status === 'logged_in') return 'success';
  if (['code_sent', 'password_required', 'pending'].includes(status)) {
    return 'warning';
  }
  return 'error';
}

function asTelegramAccount(record: unknown) {
  return record as TelegramLoginAccount;
}

function displayName(account: TelegramLoginAccount) {
  return (
    [account.first_name, account.last_name].filter(Boolean).join(' ') || '-'
  );
}

function formatDate(value: null | string) {
  return value ? dayjs(value).format('YYYY-MM-DD HH:mm:ss') : '-';
}

function reloginText(account: TelegramLoginAccount) {
  return ['code_sent', 'password_required'].includes(account.status)
    ? '继续登录'
    : '重新登录';
}

async function checkAccount(account: TelegramLoginAccount) {
  if (account.status !== 'logged_in') return;
  if (checkingAccountIds.has(account.id)) return;
  checkingAccountIds.add(account.id);
  try {
    const updated = await checkTelegramLoginAccountApi(account.id);
    accounts.value = accounts.value.map((item) =>
      item.id === updated.id ? updated : item,
    );
    message.success(
      updated.status === 'logged_in'
        ? '账号状态正常'
        : '账号状态已更新，请按提示重新登录',
    );
    await loadAccounts();
  } catch (error) {
    message.error(botApiErrorMessage(error, '账号状态检查失败'));
  } finally {
    checkingAccountIds.delete(account.id);
  }
}

async function removeAccount(id: number) {
  try {
    await deleteTelegramLoginAccountApi(id);
    message.success('本地 Telegram 账号记录已删除');
    if (
      accounts.value.length === 1 &&
      accounts.value[0]?.id === id &&
      pagination.page > 1
    ) {
      pagination.page -= 1;
    }
    await loadAccounts();
  } catch (error) {
    message.error(botApiErrorMessage(error, '删除本地账号记录失败'));
  }
}

function search() {
  pagination.page = 1;
  loadAccounts();
}

function handleTableChange(next: TablePaginationConfig) {
  pagination.page = next.current || 1;
  pagination.pageSize = next.pageSize || 20;
  loadAccounts();
}

function showTotal(total: number) {
  return `共 ${total} 个账号`;
}

onMounted(loadAccounts);
</script>

<template>
  <ManagementPage
    description="管理本地保存的 Telegram 用户账号登录会话"
    title="Telegram 账号"
  >
    <div class="mb-4">
      <Alert
        message="登录账号前，请配置 Telegram API ID 和 API Hash，并在服务端开启账号登录。"
        show-icon
        type="info"
      >
        <template #action>
          <RouterLink to="/admin/settings">打开运行设置</RouterLink>
        </template>
      </Alert>
    </div>
    <Card>
      <div class="management-toolbar mb-4">
        <h2 class="text-base font-semibold">账号列表</h2>
        <div class="management-toolbar-actions">
          <Input.Search
            v-model:value="keyword"
            allow-clear
            enter-button="搜索"
            placeholder="搜索标签、手机号、用户名或姓名"
            aria-label="搜索 Telegram 账号"
            class="management-search"
            @search="search"
          />
          <Button :loading="loading" @click="loadAccounts">刷新</Button>
          <Button type="primary" @click="loginModal?.openLogin()"
            >登录账号</Button
          >
        </div>
      </div>

      <Table
        :columns="columns"
        :data-source="accounts"
        :loading="loading"
        :pagination="{
          current: pagination.page,
          pageSize: pagination.pageSize,
          showSizeChanger: true,
          showTotal,
          total: pagination.total,
        }"
        :scroll="{ x: 1800 }"
        row-key="id"
        sticky
        @change="handleTableChange"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'telegram_id'">
            {{ record.telegram_id ?? '-' }}
          </template>
          <template v-else-if="column.key === 'username'">
            {{ record.username ? `@${record.username}` : '-' }}
          </template>
          <template v-else-if="column.key === 'name'">
            {{ displayName(asTelegramAccount(record)) }}
          </template>
          <template v-else-if="column.key === 'status'">
            <Tag :color="statusColor(record.status)">
              {{ statusText(record.status) }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'last_error'">
            <span :title="record.last_error">{{
              record.last_error || '-'
            }}</span>
          </template>
          <template v-else-if="column.key === 'last_checked_at'">
            {{ formatDate(record.last_checked_at) }}
          </template>
          <template v-else-if="column.key === 'updated_at'">
            {{ formatDate(record.updated_at) }}
          </template>
          <template v-else-if="column.key === 'actions'">
            <Space>
              <Button
                size="small"
                type="link"
                @click="loginModal?.openLogin(asTelegramAccount(record))"
              >
                {{ reloginText(asTelegramAccount(record)) }}
              </Button>
              <Button
                v-if="record.status === 'logged_in'"
                :loading="checkingAccountIds.has(record.id)"
                size="small"
                type="link"
                @click="checkAccount(asTelegramAccount(record))"
              >
                状态检查
              </Button>
              <Popconfirm
                cancel-text="取消"
                ok-text="只删除本地记录"
                title="仅删除本地保存的账号和会话，不会删除 Telegram 账号。确认继续？"
                @confirm="removeAccount(record.id)"
              >
                <Button danger size="small" type="link">删除</Button>
              </Popconfirm>
            </Space>
          </template>
        </template>
      </Table>
    </Card>

    <AccountLoginModal ref="loginModal" :on-account-changed="loadAccounts" />
  </ManagementPage>
</template>
