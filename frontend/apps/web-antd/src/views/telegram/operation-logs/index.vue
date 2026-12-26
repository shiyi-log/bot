<script lang="ts" setup>
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import { computed, onMounted, shallowRef } from 'vue';
import { useRoute } from 'vue-router';

import { Alert, Button, Card, Empty, Table, Tag } from 'ant-design-vue';
import dayjs from 'dayjs';

import { getOperationLogsApi } from '#/api/operation-logs';
import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';
import { useLatestList } from '../use-latest-list';
import OperationLogSettings from './operation-log-settings.vue';

type LogRow = {
  action: string;
  date: string;
  duration: string;
  id: number;
  resource: string;
  status: string;
  succeeded: boolean;
};

const columns: TableColumnsType<LogRow> = [
  { dataIndex: 'date', title: '时间', width: 225 },
  { dataIndex: 'resource', title: '模块', width: 135 },
  { dataIndex: 'action', title: '操作', width: 130 },
  { dataIndex: 'status', key: 'status', title: '结果', width: 112 },
  { dataIndex: 'duration', title: '耗时', width: 86 },
];

const resourceLabels = new Map([
  ['aws-accounts', 'AWS 账号'],
  ['lightsail', 'AWS 光帆'],
  ['modules', '模块管理'],
  ['bot-buttons', '按钮设置'],
  ['bots', '机器人管理'],
  ['broadcasts', '消息群发'],
  ['settings', '运行设置'],
  ['staff', '员工与权限'],
  ['shop-balances', '余额调整'],
  ['shop-products', '商城商品'],
  ['telegram-accounts', 'Telegram 账号'],
  ['tron-addresses', 'TRON 地址监控'],
]);

const actionLabels = new Map([
  ['cancel', '取消'],
  ['check', '检查'],
  ['clone', '克隆'],
  ['create', '新增'],
  ['delete', '删除'],
  ['instance_action', '实例操作'],
  ['login_code', '提交验证码'],
  ['login_password', '验证二级密码'],
  ['login_start', '发起登录'],
  ['update', '修改'],
  ['update_settings', '保存设置'],
]);

const route = useRoute();
const auth = useAuthStore();
const hasListError = shallowRef(false);
const { items, load, loading, pagination } = useLatestList(
  getOperationLogsApi,
  {
    onError: () => {
      hasListError.value = true;
    },
  },
);

const rows = computed(() =>
  items.value.map((log): LogRow => {
    const succeeded = log.status_code >= 200 && log.status_code < 300;
    return {
      action: actionLabels.get(log.action) ?? log.action,
      date: dayjs(log.created_at).format('YYYY-MM-DD HH:mm:ss Z'),
      duration: `${log.duration_ms} ms`,
      id: log.id,
      resource: resourceLabels.get(log.resource) ?? log.resource,
      status: `${succeeded ? '成功' : '失败'} ${log.status_code}`,
      succeeded,
    };
  }),
);

const canPrint = computed(
  () => !loading.value && !hasListError.value && rows.value.length > 0,
);

function loadPage() {
  hasListError.value = false;
  return load();
}

function refreshLogs() {
  pagination.page = 1;
  return loadPage();
}

function changePage(next: TablePaginationConfig) {
  pagination.page = next.current ?? 1;
  pagination.pageSize = next.pageSize ?? 20;
  return loadPage();
}

function printLogs() {
  if (canPrint.value) {
    window.print();
  }
}

onMounted(loadPage);
</script>

<template>
  <ManagementPage title="日志管理">
    <OperationLogSettings v-if="auth.can('logs.manage')" />
    <Card>
      <template #title>
        <div class="management-toolbar">
          <h2 class="text-base font-semibold">操作日志</h2>
          <div class="management-toolbar-actions">
            <Button :loading="loading" @click="refreshLogs">刷新列表</Button>
            <Button :disabled="!canPrint" @click="printLogs">打印当前页</Button>
          </div>
        </div>
      </template>

      <Alert
        v-if="hasListError"
        message="无法加载操作日志。请刷新列表。"
        show-icon
        type="error"
      />
      <Table
        v-else
        :columns="columns"
        :data-source="rows"
        :loading="loading"
        :pagination="{
          current: pagination.page,
          pageSize: pagination.pageSize,
          total: pagination.total,
          showSizeChanger: true,
          showTotal: (total: number) => `共 ${total} 条`,
        }"
        :scroll="{ x: 688 }"
        row-key="id"
        @change="changePage"
      >
        <template #bodyCell="{ column, record }">
          <Tag
            v-if="column.key === 'status'"
            :color="record.succeeded ? 'success' : 'error'"
          >
            {{ record.status }}
          </Tag>
        </template>
        <template #emptyText>
          <Empty description="暂无操作日志" />
        </template>
      </Table>
    </Card>

    <Teleport v-if="route.name === 'OperationLogs' && canPrint" to="body">
      <section class="operation-log-printout">
        <h1>操作日志</h1>
        <p>第 {{ pagination.page }} 页 · 本页 {{ rows.length }} 条</p>
        <table>
          <thead>
            <tr>
              <th scope="col">时间</th>
              <th scope="col">模块</th>
              <th scope="col">操作</th>
              <th scope="col">结果</th>
              <th scope="col">耗时</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id">
              <td>{{ row.date }}</td>
              <td>{{ row.resource }}</td>
              <td>{{ row.action }}</td>
              <td>{{ row.status }}</td>
              <td>{{ row.duration }}</td>
            </tr>
          </tbody>
        </table>
      </section>
    </Teleport>
  </ManagementPage>
</template>

<style scoped>
.operation-log-printout {
  display: none;
}

@media print {
  :global(body:has(> .operation-log-printout) > :not(.operation-log-printout)) {
    display: none !important;
  }

  .operation-log-printout {
    display: block;
    font-size: 10pt;
    color: #000;
    background: #fff;
  }

  .operation-log-printout h1 {
    font-size: 18pt;
    font-weight: 600;
  }

  .operation-log-printout table {
    width: 100%;
    margin-block-start: 0.75rem;
    border-collapse: collapse;
  }

  .operation-log-printout tr {
    break-inside: avoid;
  }

  .operation-log-printout :is(th, td) {
    padding: 0.375rem;
    text-align: start;
    border: 1px solid #999;
  }
}
</style>
