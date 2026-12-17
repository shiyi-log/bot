<script setup lang="ts">
import type { TableColumnsType } from 'ant-design-vue';

import type {
  LightsailAction,
  LightsailInstance,
  LightsailOperation,
  LightsailScope,
} from '#/api/lightsail';

import { computed, onBeforeUnmount, onMounted, shallowRef } from 'vue';

import { Alert, Button, Card, Input, Modal, Table, Tag } from 'ant-design-vue';
import dayjs from 'dayjs';

import { botApiErrorMessage } from '#/api/bot-api-error';
import {
  actOnLightsailInstance,
  getLightsailInstances,
  isUncertainWrite,
} from '#/api/lightsail';

import CreateInstanceModal from './create-instance-modal.vue';

const props = defineProps<{ scope: LightsailScope }>();
const columns: TableColumnsType<LightsailInstance> = [
  { title: '实例 / 可用区', key: 'instance', width: 190 },
  { title: '状态', key: 'state', width: 108 },
  { title: '公网 / 私网 IP', key: 'ip', width: 164 },
  { title: '镜像 / 套餐', key: 'plan', width: 180 },
  { title: '创建时间', key: 'time', width: 162 },
  { title: '操作', key: 'actions', fixed: 'right', width: 166 },
];
const stateLabels: Record<string, string> = {
  pending: '启动中',
  rebooting: '重启中',
  running: '运行中',
  'shutting-down': '关闭中',
  starting: '启动中',
  stopped: '已停止',
  stopping: '停止中',
  terminated: '已终止',
};
const actions = {
  delete: {
    label: '删除',
    warning: '永久删除云端实例及其系统盘数据，无法撤销。请确认已备份重要数据。',
  },
  reboot: { label: '重启', warning: '重启会短暂中断服务。' },
  start: { label: '启动', warning: '启动后动态公网 IP 可能发生变化。' },
  stop: {
    label: '停止',
    warning: '服务将中断，动态公网 IP 可能变化，AWS 仍会计费。',
  },
};

const rows = shallowRef<LightsailInstance[]>([]);
const error = shallowRef('');
const notice = shallowRef<{ message: string; type: 'info' | 'warning' }>();
const loading = shallowRef(false);
const creating = shallowRef(false);
const pending = shallowRef<{
  action: LightsailAction;
  row: LightsailInstance;
}>();
const confirmName = shallowRef('');
const saving = shallowRef(false);
const lifetime = new AbortController();

async function reload() {
  if (loading.value || lifetime.signal.aborted) return;
  loading.value = true;
  error.value = '';
  rows.value = [];
  try {
    const result = await getLightsailInstances(props.scope, lifetime.signal);
    if (!lifetime.signal.aborted) rows.value = result.instances;
  } catch (error_) {
    error.value = botApiErrorMessage(
      error_,
      '读取实例失败，请检查账号权限或稍后重试。',
    );
  } finally {
    loading.value = false;
  }
}

function available(state: string): LightsailAction[] {
  if (state === 'running') return ['stop', 'reboot', 'delete'];
  if (state === 'stopped') return ['start', 'delete'];
  return [];
}

function openAction(identity: string, action: LightsailAction) {
  const row = rows.value.find((item) => item.identity === identity);
  if (
    !row ||
    !identity ||
    !available(row.state).includes(action) ||
    saving.value
  )
    return;
  confirmName.value = '';
  pending.value = { action, row };
}

const ready = computed(() => {
  const target = pending.value;
  return (
    !!target &&
    rows.value.includes(target.row) &&
    (target.action !== 'delete' || confirmName.value === target.row.name)
  );
});

function finish(type: 'info' | 'warning', message: string) {
  pending.value = undefined;
  creating.value = false;
  saving.value = false;
  notice.value = { type, message };
  void reload();
}

function submitted(result: LightsailOperation) {
  const operation = pending.value
    ? actions[pending.value.action].label
    : '创建';
  finish(
    'info',
    `AWS 已受理${operation}请求（${result.operation_id}），请稍后刷新实例确认结果。`,
  );
}

async function submit() {
  const target = pending.value;
  if (!target || !ready.value || saving.value || lifetime.signal.aborted)
    return;
  saving.value = true;
  try {
    submitted(
      await actOnLightsailInstance(
        props.scope,
        target.row,
        target.action,
        confirmName.value,
      ),
    );
  } catch (error_) {
    const fallback = isUncertainWrite(error_)
      ? '请求结果未知，请核对云端状态后再操作。'
      : '提交失败，请核对最新实例信息。';
    finish('warning', botApiErrorMessage(error_, fallback));
  }
}

onMounted(reload);
onBeforeUnmount(() => lifetime.abort());
</script>

<template>
  <Card class="mt-4">
    <template #title>
      <div class="management-toolbar">
        <h2>实例列表</h2>
        <div class="management-toolbar-actions">
          <Button :loading="loading" @click="reload">刷新实例</Button>
          <Button
            type="primary"
            :disabled="loading || !!error"
            @click="creating = true"
          >
            新建实例
          </Button>
        </div>
      </div>
    </template>
    <Alert
      v-if="notice"
      :type="notice.type"
      :message="notice.message"
      class="mb-3 break-all"
      show-icon
      closable
      @close="notice = undefined"
    />
    <Alert v-if="error" type="error" :message="error" show-icon />
    <Table
      v-else
      aria-label="光帆实例列表"
      :columns="columns"
      :data-source="rows"
      :loading="loading"
      :locale="{ emptyText: loading ? '正在加载…' : '该区域暂无实例' }"
      :pagination="{
        defaultPageSize: 20,
        hideOnSinglePage: true,
        showSizeChanger: true,
      }"
      :scroll="{ x: 970 }"
      row-key="identity"
    >
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'instance'">
          <strong class="break-all">{{ record.name }}</strong>
          <small>{{ record.zone }}</small>
        </template>
        <template v-else-if="column.key === 'state'">
          <Tag
            :color="
              record.state === 'running'
                ? 'success'
                : record.state === 'stopped'
                  ? 'default'
                  : 'processing'
            "
          >
            {{ stateLabels[record.state] || record.state || '未知' }}
          </Tag>
        </template>
        <template v-else-if="column.key === 'ip'">
          {{ record.public_ip || '—' }}
          <small>{{ record.private_ip || '—' }}</small>
        </template>
        <template v-else-if="column.key === 'plan'">
          <span class="break-all">{{ record.blueprint_id }}</span>
          <small>{{ record.bundle_id }}</small>
        </template>
        <template v-else-if="column.key === 'time'">
          {{
            record.created_at
              ? dayjs(record.created_at).format('YYYY-MM-DD HH:mm')
              : '—'
          }}
        </template>
        <template v-else-if="column.key === 'actions'">
          <Button
            v-for="action in available(record.state)"
            :key="action"
            type="link"
            size="small"
            :danger="action === 'delete'"
            :disabled="saving || !record.identity"
            @click="openAction(record.identity, action)"
          >
            {{ actions[action].label }}
          </Button>
          <span v-if="available(record.state).length === 0">—</span>
        </template>
      </template>
    </Table>
  </Card>

  <CreateInstanceModal
    v-if="creating"
    :scope="scope"
    @cancel="creating = false"
    @submitted="submitted"
    @uncertain="(reason) => finish('warning', reason)"
  />
  <Modal
    v-if="pending"
    open
    :title="`${actions[pending.action].label}实例`"
    :closable="!saving"
    :keyboard="!saving"
    :mask-closable="false"
    cancel-text="取消"
    :ok-text="`确认${actions[pending.action].label}`"
    :ok-button-props="{ danger: pending.action === 'delete', disabled: !ready }"
    :cancel-button-props="{ disabled: saving }"
    :confirm-loading="saving"
    @cancel="!saving && (pending = undefined)"
    @ok="submit"
  >
    <div class="grid gap-3 py-2">
      <p class="break-all">
        {{ scope.account.name }} · #{{ scope.account.id }} / {{ scope.region }}
      </p>
      <strong class="break-all">{{ pending.row.name }} ·
        {{ pending.row.public_ip || pending.row.zone }}</strong>
      <Alert
        type="warning"
        :message="actions[pending.action].warning"
        show-icon
      />
      <label v-if="pending.action === 'delete'" class="grid gap-1">
        输入完整实例名称以确认删除
        <Input
          v-model:value="confirmName"
          :disabled="saving"
          aria-label="确认实例名称"
          autocomplete="off"
        />
      </label>
    </div>
  </Modal>
</template>

<style scoped>
small {
  display: block;
  color: var(--bot-muted);
  font-size: 0.8125rem;
  overflow-wrap: anywhere;
}
</style>
