<script lang="ts" setup>
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import type {
  TronAddress,
  TronAddressPayload,
  TronAlert,
  TronAlertType,
} from '#/api/tron';
import { useAuthStore } from '#/store';

import { computed, onMounted, reactive, ref, shallowRef } from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { Plus, RotateCw } from '@vben/icons';

import {
  Button,
  Card,
  Form,
  FormItem,
  Input,
  message,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  TabPane,
  Tabs,
  Tag,
} from 'ant-design-vue';
import dayjs from 'dayjs';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import {
  checkTronAddressApi,
  createTronAddressApi,
  deleteTronAddressApi,
  getTronAddressesApi,
  getTronAlertsApi,
  updateTronAddressApi,
} from '#/api/tron';

import { changedFields } from '../changed-fields';
import ManagementPage from '../components/management-page.vue';
import { formatTronBalance } from '../format-tron-balance';
import { useLatestList } from '../use-latest-list';

const auth = useAuthStore();
const canOperate = computed(() => auth.can('tron.operate'));

const route = useRoute();
const router = useRouter();
const activeTab = computed(() =>
  route.query.tab === 'alerts' ? 'alerts' : 'addresses',
);

function changeTab(tab: number | string) {
  if (tab === activeTab.value) return;
  router.replace({
    query: { ...route.query, tab: tab === 'alerts' ? 'alerts' : undefined },
  });
}

const saving = ref(false);
const checkingIds = reactive(new Set<number>());
const modalOpen = ref(false);
const editingAddress =
  shallowRef<Pick<TronAddress, 'enabled' | 'id' | 'label'>>();
const keyword = ref('');
const alertKeyword = ref('');
const alertType = ref<TronAlertType | undefined>();
const {
  items,
  load: loadData,
  loading,
  pagination,
} = useLatestList((params) =>
  getTronAddressesApi({ ...params, search: keyword.value.trim() }),
);
const {
  items: alerts,
  load: loadAlerts,
  loading: alertLoading,
  pagination: alertPagination,
} = useLatestList((params) =>
  getTronAlertsApi({
    ...params,
    alert_type: alertType.value,
    ordering: '-created_at',
    search: alertKeyword.value.trim(),
  }),
);
const form = reactive<TronAddressPayload>({
  address: '',
  enabled: true,
  label: '',
});

const modalTitle = computed(() =>
  editingAddress.value ? '编辑监控地址' : '新增监控地址',
);
const columns: TableColumnsType<TronAddress> = [
  {
    title: '地址',
    dataIndex: 'address',
    key: 'address',
    fixed: 'left',
    width: 330,
  },
  {
    title: 'TRX 余额',
    dataIndex: 'balance_sun',
    key: 'balance_sun',
    width: 140,
  },
  {
    title: 'USDT 余额',
    dataIndex: 'usdt_balance_sun',
    key: 'usdt_balance_sun',
    width: 140,
  },
  { title: '监控状态', dataIndex: 'enabled', key: 'enabled', width: 110 },
  { title: '检查结果', dataIndex: 'status', key: 'status', width: 120 },
  {
    title: '最近检查',
    dataIndex: 'last_checked_at',
    key: 'last_checked_at',
    width: 180,
  },
  { title: '错误信息', dataIndex: 'last_error', key: 'last_error', width: 240 },
  { title: '操作', key: 'actions', fixed: 'right', width: 150 },
];
const visibleColumns = computed(() =>
  canOperate.value ? columns : columns.filter(({ key }) => key !== 'actions'),
);
const alertColumns: TableColumnsType<TronAlert> = [
  { title: '提醒类型', dataIndex: 'alert_type', key: 'alert_type', width: 140 },
  {
    title: '监控地址',
    dataIndex: 'address_value',
    key: 'address_value',
    width: 350,
  },
  {
    title: '备注',
    dataIndex: 'address_label',
    key: 'address_label',
    width: 160,
  },
  { title: '区块', dataIndex: 'block_number', key: 'block_number', width: 120 },
  {
    title: '区块时间',
    dataIndex: 'block_timestamp',
    key: 'block_timestamp',
    width: 180,
  },
  { title: '交易 ID', dataIndex: 'tx_id', key: 'tx_id', width: 260 },
  {
    title: '变更前',
    dataIndex: 'previous_value',
    key: 'previous_value',
    width: 300,
  },
  {
    title: '变更后',
    dataIndex: 'current_value',
    key: 'current_value',
    width: 300,
  },
  { title: '发现时间', dataIndex: 'created_at', key: 'created_at', width: 180 },
];

const statusMeta = {
  error: { color: 'error', text: '异常' },
  ok: { color: 'success', text: '正常' },
  pending: { color: 'processing', text: '待检查' },
} as const;
const alertTypeMeta = {
  authorization_changed: { color: 'warning', text: '授权变动' },
  permission_changed: { color: 'error', text: '权限变动' },
  resource_changed: { color: 'processing', text: '资源变动' },
  trc10_transfer: { color: 'cyan', text: 'TRC10 转账' },
} as const satisfies Record<TronAlertType, { color: string; text: string }>;
const alertTypeOptions = Object.entries(alertTypeMeta).map(([value, meta]) => ({
  label: meta.text,
  value,
}));

function openCreate() {
  if (!canOperate.value || saving.value) return;
  editingAddress.value = undefined;
  Object.assign(form, { address: '', enabled: true, label: '' });
  modalOpen.value = true;
}

function openEdit(id: number) {
  if (!canOperate.value || saving.value) return;
  const record = items.value.find((item) => item.id === id);
  if (!record) return;
  editingAddress.value = {
    id,
    enabled: record.enabled,
    label: record.label.trim(),
  };
  Object.assign(form, {
    address: record.address,
    enabled: record.enabled,
    label: record.label,
  });
  modalOpen.value = true;
}

async function saveAddress() {
  if (!canOperate.value || !modalOpen.value || saving.value) return;
  const target = editingAddress.value;
  saving.value = true;
  try {
    const payload = {
      enabled: form.enabled,
      label: form.label.trim(),
    };
    if (target) {
      const changes = changedFields(target, payload);
      if (Object.keys(changes).length) {
        await updateTronAddressApi(target.id, changes);
        message.success('监控地址已更新');
      }
    } else {
      await createTronAddressApi({ ...payload, address: form.address.trim() });
      message.success('监控地址已添加');
    }
    modalOpen.value = false;
  } finally {
    saving.value = false;
  }
  await loadData();
}

async function removeAddress(id: number) {
  if (!auth.can('tron.manage')) return;
  await deleteTronAddressApi(id);
  message.success('监控地址已删除');
  if (items.value.length === 1 && pagination.page > 1) pagination.page -= 1;
  await loadData();
}

async function checkAddress(id: number) {
  if (!canOperate.value || checkingIds.has(id)) return;
  checkingIds.add(id);
  try {
    await checkTronAddressApi(id);
    message.success('地址检查完成');
    await loadData();
  } catch (error) {
    if (error instanceof BotApiError && error.status === 409) {
      message.warning('检查期间监控地址已变更，请确认后重新检查。');
      await loadData();
    } else {
      message.error(botApiErrorMessage(error, '地址检查失败'));
    }
  } finally {
    checkingIds.delete(id);
  }
}

function search() {
  pagination.page = 1;
  loadData();
}

function resetSearch() {
  keyword.value = '';
  pagination.page = 1;
  loadData();
}

function handleTableChange(next: TablePaginationConfig) {
  pagination.page = next.current || 1;
  pagination.pageSize = next.pageSize || 20;
  loadData();
}

function searchAlerts() {
  alertPagination.page = 1;
  loadAlerts();
}

function resetAlertSearch() {
  alertKeyword.value = '';
  alertType.value = undefined;
  alertPagination.page = 1;
  loadAlerts();
}

function handleAlertTableChange(next: TablePaginationConfig) {
  alertPagination.page = next.current || 1;
  alertPagination.pageSize = next.pageSize || 20;
  loadAlerts();
}

function formatDate(value: null | string) {
  return value ? dayjs(value).format('YYYY-MM-DD HH:mm:ss') : '-';
}

function getStatusMeta(status: string) {
  return (
    statusMeta[status as keyof typeof statusMeta] || {
      color: 'default',
      text: status,
    }
  );
}

function getAlertTypeMeta(type: string) {
  return (
    alertTypeMeta[type as keyof typeof alertTypeMeta] || {
      color: 'default',
      text: type,
    }
  );
}

function formatSnapshot(value: Record<string, unknown>) {
  const entries = Object.entries(value || {});
  if (entries.length === 0) return '-';
  return entries
    .map(([key, item]) => {
      const formatted =
        item && typeof item === 'object' ? JSON.stringify(item) : String(item);
      return `${key}: ${formatted}`;
    })
    .join('\n');
}

onMounted(() => {
  loadData();
  loadAlerts();
});
</script>

<template>
  <ManagementPage
    description="检查 TRX 与 USDT 余额，查看资源变动、账户权限、合约授权和 TRC10 转账。"
    title="TRON 地址监控"
  >
    <Tabs
      :active-key="activeTab"
      aria-label="TRON 监控视图"
      class="tron-tabs"
      @change="changeTab"
    >
      <TabPane key="addresses" tab="监控地址">
        <Card>
          <template #title>
            <div class="management-toolbar tron-toolbar">
              <div class="management-toolbar-actions">
                <Input.Search
                  v-model:value="keyword"
                  allow-clear
                  enter-button="搜索"
                  placeholder="搜索地址或备注"
                  aria-label="搜索 TRON 监控地址"
                  class="management-search"
                  @search="search"
                />
                <Button @click="resetSearch">重置</Button>
                <Button @click="loadData">
                  <template #icon>
                    <RotateCw aria-hidden="true" class="inline size-3.5" />
                  </template>
                  刷新
                </Button>
              </div>
              <Button v-if="canOperate" type="primary" @click="openCreate">
                <template #icon>
                  <Plus aria-hidden="true" class="inline size-4" />
                </template>
                新增地址
              </Button>
            </div>
          </template>
          <Table
            :columns="visibleColumns"
            :data-source="items"
            :loading="loading"
            :locale="{
              emptyText: keyword.trim()
                ? '未找到符合条件的地址'
                : '暂无监控地址',
            }"
            :pagination="{
              current: pagination.page,
              pageSize: pagination.pageSize,
              total: pagination.total,
              showSizeChanger: true,
              showTotal: (total: number) => `共 ${total} 条`,
            }"
            row-key="id"
            :scroll="{ x: 1410 }"
            sticky
            @change="handleTableChange"
          >
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'address'">
                <span v-if="record.label" class="address-label">{{
                  record.label
                }}</span>
                <code class="address-code">{{ record.address }}</code>
              </template>
              <template v-else-if="column.key === 'balance_sun'">
                {{ formatTronBalance(record.balance_sun) }} TRX
              </template>
              <template v-else-if="column.key === 'usdt_balance_sun'">
                {{ formatTronBalance(record.usdt_balance_sun) }} USDT
              </template>
              <template v-else-if="column.key === 'enabled'">
                <Tag :color="record.enabled ? 'success' : 'default'">
                  {{ record.enabled ? '已启用' : '已停用' }}
                </Tag>
              </template>
              <template v-else-if="column.key === 'status'">
                <Tag :color="getStatusMeta(record.status).color">
                  {{ getStatusMeta(record.status).text }}
                </Tag>
              </template>
              <template v-else-if="column.key === 'last_checked_at'">
                {{ formatDate(record.last_checked_at) }}
              </template>
              <template v-else-if="column.key === 'last_error'">
                <span v-if="record.last_error" class="check-error">{{
                  record.last_error
                }}</span>
                <span v-else class="muted-text">—</span>
              </template>
              <template v-else-if="column.key === 'actions'">
                <Space>
                  <Button
                    :loading="checkingIds.has(record.id)"
                    size="small"
                    type="link"
                    @click="checkAddress(record.id)"
                  >
                    检查
                  </Button>
                  <Button size="small" type="link" @click="openEdit(record.id)">
                    编辑
                  </Button>
                  <Popconfirm
                    v-if="auth.can('tron.manage')"
                    title="确认删除这个监控地址？"
                    @confirm="removeAddress(record.id)"
                  >
                    <Button danger size="small" type="link">删除</Button>
                  </Popconfirm>
                </Space>
              </template>
            </template>
          </Table>
        </Card>
      </TabPane>

      <TabPane key="alerts" tab="变动提醒">
        <Card>
          <template #title>
            <div class="management-toolbar tron-toolbar">
              <div class="management-toolbar-actions">
                <Select
                  v-model:value="alertType"
                  allow-clear
                  aria-label="按提醒类型筛选"
                  :options="alertTypeOptions"
                  placeholder="全部提醒类型"
                  class="alert-type"
                  @change="searchAlerts"
                />
                <Input.Search
                  v-model:value="alertKeyword"
                  allow-clear
                  enter-button="搜索"
                  placeholder="搜索地址、备注或交易 ID"
                  aria-label="搜索 TRON 变动提醒"
                  class="management-search"
                  @search="searchAlerts"
                />
                <Button @click="resetAlertSearch">重置</Button>
                <Button @click="loadAlerts">
                  <template #icon>
                    <RotateCw aria-hidden="true" class="inline size-3.5" />
                  </template>
                  刷新
                </Button>
              </div>
            </div>
          </template>
          <Table
            :columns="alertColumns"
            :data-source="alerts"
            :loading="alertLoading"
            :locale="{
              emptyText:
                alertKeyword.trim() || alertType
                  ? '未找到符合条件的提醒'
                  : '暂无变动提醒',
            }"
            :pagination="{
              current: alertPagination.page,
              pageSize: alertPagination.pageSize,
              total: alertPagination.total,
              showSizeChanger: true,
              showTotal: (total: number) => `共 ${total} 条`,
            }"
            row-key="id"
            :scroll="{ x: 1990 }"
            @change="handleAlertTableChange"
          >
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'alert_type'">
                <Tag :color="getAlertTypeMeta(record.alert_type).color">
                  {{ getAlertTypeMeta(record.alert_type).text }}
                </Tag>
              </template>
              <template v-else-if="column.key === 'address_value'">
                <span class="font-mono">{{ record.address_value }}</span>
              </template>
              <template v-else-if="column.key === 'block_number'">
                {{ record.block_number ?? '-' }}
              </template>
              <template v-else-if="column.key === 'block_timestamp'">
                {{ formatDate(record.block_timestamp) }}
              </template>
              <template v-else-if="column.key === 'tx_id'">
                <span class="break-all font-mono">{{
                  record.tx_id || '-'
                }}</span>
              </template>
              <template v-else-if="column.key === 'previous_value'">
                <pre class="snapshot-cell">{{
                  formatSnapshot(record.previous_value)
                }}</pre>
              </template>
              <template v-else-if="column.key === 'current_value'">
                <pre class="snapshot-cell">{{
                  formatSnapshot(record.current_value)
                }}</pre>
              </template>
              <template v-else-if="column.key === 'created_at'">
                {{ formatDate(record.created_at) }}
              </template>
            </template>
          </Table>
        </Card>
      </TabPane>
    </Tabs>

    <Modal
      v-if="canOperate"
      v-model:open="modalOpen"
      :confirm-loading="saving"
      :title="modalTitle"
      ok-text="保存"
      @ok="saveAddress"
    >
      <Form layout="vertical">
        <FormItem label="TRON 地址" required>
          <Input
            v-model:value="form.address"
            :disabled="Boolean(editingAddress)"
            placeholder="请输入以 T 开头的 Base58Check 地址"
          />
        </FormItem>
        <FormItem label="备注">
          <Input
            v-model:value="form.label"
            allow-clear
            placeholder="例如：项目收款地址"
          />
        </FormItem>
        <FormItem label="启用监控">
          <Switch v-model:checked="form.enabled" />
        </FormItem>
      </Form>
    </Modal>
  </ManagementPage>
</template>

<style scoped>
.tron-tabs :deep(.ant-tabs-tab) {
  padding-inline: 0.25rem;
  font-weight: 600;
}

.tron-tabs :deep(.ant-tabs-nav) {
  margin-block-end: 1.125rem;
}

.tron-toolbar {
  align-items: flex-start;
}

.alert-type {
  width: 10rem;
  max-width: 100%;
}

.address-label {
  display: block;
  margin-block-end: 0.25rem;
  font-weight: 650;
  overflow-wrap: anywhere;
}

.address-code {
  font-size: 0.8125rem;
  overflow-wrap: anywhere;
}

.address-label + .address-code,
.muted-text {
  color: var(--bot-muted);
}

.check-error {
  color: var(--bot-danger);
  overflow-wrap: anywhere;
}

.snapshot-cell {
  max-height: 8rem;
  margin: 0;
  overflow: auto;
  word-break: break-all;
  white-space: pre-wrap;
}
</style>
