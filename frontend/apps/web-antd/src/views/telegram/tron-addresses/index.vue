<script lang="ts" setup>
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import type {
  TronAddress,
  TronAddressPayload,
  TronAlert,
  TronAlertType,
} from '#/api/tron';

import { computed, onMounted, reactive, ref, shallowRef, watch } from 'vue';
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
import { useAuthStore } from '#/store';

import { changedFields } from '../changed-fields';
import ManagementPage from '../components/management-page.vue';
import { formatTronBalance } from '../format-tron-balance';
import { useLatestList } from '../use-latest-list';
import { formatAlertSnapshots } from './format-alert';
import FreezeSettings from './freeze-settings.vue';

const auth = useAuthStore();
const canOperate = computed(() => auth.can('tron.operate'));
const canManageFreeze = computed(
  () => auth.can('settings.manage') && auth.moduleEnabled('tron'),
);

const route = useRoute();
const router = useRouter();
const activeTab = computed(() => {
  if (canManageFreeze.value && route.query.tab === 'freeze') return 'freeze';
  return route.query.tab === 'alerts' ? 'alerts' : 'addresses';
});

function changeTab(tab: number | string) {
  if (tab === activeTab.value) return;
  router.replace({
    query: { ...route.query, tab: tab === 'addresses' ? undefined : tab },
  });
}

const saving = ref(false);
const checkingIds = reactive(new Set<number>());
const modalOpen = ref(false);
const editingAddress =
  shallowRef<Pick<TronAddress, 'enabled' | 'id' | 'label'>>();
const keyword = ref('');
const alertKeyword = ref('');
const alertType = computed<TronAlertType | undefined>({
  get() {
    const value = route.query.alert_type;
    return isAlertType(value) ? value : undefined;
  },
  set(value) {
    void router.replace({ query: { ...route.query, alert_type: value } });
  },
});
const {
  items,
  load: loadData,
  loading,
  pagination,
} = useLatestList((params) =>
  getTronAddressesApi({ ...params, search: keyword.value.trim() }),
);
const {
  failure: alertFailure,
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
const expandedAlert = shallowRef<number>();
const alertRows = computed(() =>
  alerts.value.map((alert) => {
    const meta = isAlertType(alert.alert_type)
      ? alertTypeMeta[alert.alert_type]
      : { color: 'default', text: alert.alert_type };
    const sampled = alert.alert_type === 'resource_changed';
    const hasChainData =
      typeof alert.block_number === 'number' ||
      alert.block_timestamp ||
      alert.tx_id;
    const reference = sampled && !hasChainData;
    const signal =
      alert.alert_type === 'usdt_freeze_pending' ||
      alert.alert_type === 'usdt_freeze_sentinel' ||
      alert.alert_type === 'usdt_frozen_sentinel'
        ? alert.current_value
        : undefined;
    const sentinel = signal && alert.alert_type !== 'usdt_freeze_pending';
    const messageId = signal?.message_id;
    return {
      ...alert,
      meta,
      sampled,
      reference,
      signal,
      sentinel,
      messageUrl:
        sentinel &&
        messageId &&
        Number.isSafeInteger(messageId) &&
        messageId > 0
          ? `https://t.me/TRONSentinel/${messageId}`
          : undefined,
      transaction: reference ? alert.sample_transaction : alert,
      transactionUrl:
        meta.transactionLabel && /^[\da-f]{64}$/iu.test(alert.tx_id)
          ? `https://tronscan.org/#/transaction/${alert.tx_id}`
          : undefined,
      snapshots: formatAlertSnapshots(alert, expandedAlert.value === alert.id),
    };
  }),
);
const alertColumns: TableColumnsType<TronAlert> = [
  { title: '提醒类型与发现时间', key: 'alert_type', width: 198 },
  { title: '监控地址与备注', key: 'address_value', width: 232 },
  { title: '采样与交易信息', key: 'source', width: 310 },
  { title: '变更前', key: 'previous_value', width: 238 },
  { title: '变更后', key: 'current_value', width: 238 },
];

const statusMeta = {
  error: { color: 'error', text: '异常' },
  ok: { color: 'success', text: '正常' },
  pending: { color: 'processing', text: '待检查' },
} as const;
interface AlertTypeMeta {
  color: string;
  explanation?: string;
  text: string;
  transactionLabel?: string;
}
const alertTypeMeta: Record<TronAlertType, AlertTypeMeta> = {
  authorization_changed: { color: 'warning', text: '授权变动' },
  permission_changed: { color: 'error', text: '权限变动' },
  resource_changed: { color: 'processing', text: '资源变动' },
  trc10_transfer: { color: 'cyan', text: 'TRC10 转账' },
  usdt_freeze_pending: {
    color: 'gold',
    text: 'USDT 冻结调用（待打包）',
    explanation: '节点交易池中的调用尚未上链，可能失效或执行失败。',
    transactionLabel: '待打包交易 ID',
  },
  usdt_freeze_sentinel: {
    color: 'purple',
    text: 'TRONSentinel 冻结预警',
    explanation: '第三方群消息，仅供参考，尚未经链上核实。',
  },
  usdt_frozen_sentinel: {
    color: 'purple',
    text: 'TRONSentinel 报告已冻结',
    explanation: '第三方报告，冻结结果请核对官方 USDT 合约事件。',
  },
  usdt_freeze_proposed: {
    color: 'warning',
    text: 'USDT 冻结提案（预警）',
    explanation: '官方 USDT 管理员多签已公开提交提案，不保证执行。',
    transactionLabel: '提案提交交易 ID',
  },
  usdt_frozen: {
    color: 'error',
    text: 'USDT 已冻结',
    explanation:
      '官方 USDT 合约已触发 AddedBlackList 事件，仅涉及该地址的 USDT。',
    transactionLabel: '冻结执行交易 ID',
  },
};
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
      if (Object.keys(changes).length > 0) {
        await updateTronAddressApi(target.id, changes);
        if (changes.label !== undefined) void loadAlerts();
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
  if (route.query.alert_type === undefined) searchAlerts();
  else alertType.value = undefined;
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

function isAlertType(value: unknown): value is TronAlertType {
  return typeof value === 'string' && Object.hasOwn(alertTypeMeta, value);
}

watch(() => route.query.alert_type, searchAlerts);

onMounted(() => {
  loadData();
  loadAlerts();
});
</script>

<template>
  <ManagementPage
    description="检查 TRX 与 USDT 余额，查看资源变动、账户权限、合约授权、TRC10 转账和 USDT 冻结提案及执行记录。"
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
              <div class="management-toolbar-actions w-full">
                <Select
                  v-model:value="alertType"
                  allow-clear
                  aria-label="按提醒类型筛选"
                  :options="alertTypeOptions"
                  placeholder="全部提醒类型"
                  class="alert-type"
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
            :data-source="alertRows"
            :loading="alertLoading"
            :locale="{
              emptyText: alertFailure
                ? '提醒加载失败，请刷新重试'
                : alertKeyword.trim() || alertType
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
            :scroll="{ x: 1216 }"
            sticky
            @change="handleAlertTableChange"
          >
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'alert_type'">
                <Tag :color="record.meta.color">
                  {{ record.meta.text }}
                </Tag>
                <div v-if="record.meta.explanation" class="alert-explanation">
                  {{ record.meta.explanation }}
                </div>
                <div class="alert-discovered muted-text">
                  {{ formatDate(record.created_at) }}
                </div>
                <Button
                  v-if="record.snapshots.expandable"
                  :aria-expanded="expandedAlert === record.id"
                  class="alert-expand"
                  size="small"
                  type="link"
                  @click="
                    expandedAlert =
                      expandedAlert === record.id ? undefined : record.id
                  "
                >
                  {{ expandedAlert === record.id ? '收起明细' : '展开明细' }}
                </Button>
              </template>
              <template v-else-if="column.key === 'address_value'">
                <div v-if="record.address_label?.trim()" class="address-label">
                  {{ record.address_label }}
                </div>
                <div v-else class="muted-text">未设置备注</div>
                <code class="address-code">{{ record.address_value }}</code>
              </template>
              <template v-else-if="column.key === 'source'">
                <template v-if="record.signal">
                  <div>
                    {{ record.sentinel ? '群消息时间' : '观察时间' }}&emsp;{{
                      formatDate(record.signal.observed_at)
                    }}
                  </div>
                  <div>
                    提醒有效期至&emsp;{{ formatDate(record.signal.expires_at) }}
                  </div>
                </template>
                <template v-if="record.sampled">
                  <div v-if="record.previous_sampled_at">
                    上次采样&emsp;{{ formatDate(record.previous_sampled_at) }}
                  </div>
                  <div v-if="record.sampled_at">
                    本次采样&emsp;{{ formatDate(record.sampled_at) }}
                  </div>
                  <div v-else class="muted-text">未记录本次采样时间</div>
                </template>
                <template v-if="record.sentinel">
                  <a
                    v-if="record.messageUrl"
                    :href="record.messageUrl"
                    rel="noopener noreferrer"
                    target="_blank"
                  >
                    查看 TRONSentinel 原消息
                  </a>
                  <span v-else class="muted-text">未记录有效消息编号</span>
                </template>
                <template v-else-if="record.transaction">
                  <div v-if="record.reference" class="muted-text">
                    最近确认交易（仅供参考）
                  </div>
                  <div v-if="!record.signal">
                    区块高度&emsp;{{
                      record.transaction.block_number ?? '未记录'
                    }}
                  </div>
                  <div v-if="!record.signal">
                    区块时间&emsp;{{
                      record.transaction.block_timestamp
                        ? formatDate(record.transaction.block_timestamp)
                        : '未记录'
                    }}
                  </div>
                  <div>
                    {{ record.meta.transactionLabel || '交易 ID' }}
                    <a
                      v-if="record.transactionUrl"
                      :href="record.transactionUrl"
                      rel="noopener noreferrer"
                      target="_blank"
                      title="在 TRONSCAN 中查看交易"
                    >
                      <code class="address-code">{{
                        record.transaction.tx_id
                      }}</code>
                    </a>
                    <code v-else class="address-code">{{
                      record.transaction.tx_id || '未记录'
                    }}</code>
                  </div>
                </template>
                <div v-else class="muted-text">未关联单笔交易</div>
              </template>
              <template v-else-if="column.key === 'previous_value'">
                <div class="snapshot-cell">{{ record.snapshots.before }}</div>
              </template>
              <template v-else-if="column.key === 'current_value'">
                <div class="snapshot-cell">{{ record.snapshots.after }}</div>
              </template>
            </template>
          </Table>
        </Card>
      </TabPane>
      <TabPane v-if="canManageFreeze" key="freeze" tab="冻结预警设置">
        <FreezeSettings :key="auth.session?.user?.id ?? 'local'" />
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
  width: 16rem;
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

.alert-discovered,
.alert-explanation {
  margin-block-start: 0.375rem;
  font-size: 0.8125rem;
}

.alert-expand {
  padding-inline: 0;
  margin-block-start: 0.25rem;
}

.snapshot-cell {
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
</style>
