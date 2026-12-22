<script lang="ts" setup>
import type { NetworkRow, WorkerRow } from '#/api/network-control';

import { computed } from 'vue';
import { RouterLink } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';
import { RotateCw } from '@vben/icons';

import { Alert, Button, Card, Empty, Modal, Switch, Tag } from 'ant-design-vue';

import NetworkOptions from './NetworkOptions.vue';
import { useNetworkControls } from './use-network-controls';
import { useAuthStore } from '#/store';

const auth = useAuthStore();

const {
  ask,
  canManage,
  loading,
  loadError,
  pending,
  refresh,
  refreshedAt,
  save,
  saved,
  saving,
  snapshot,
  warning,
} = useNetworkControls();
const states = {
  error: ['异常', 'error'],
  off: ['已关闭', 'default'],
  partial: ['部分可用', 'warning'],
  ready: ['允许调用', 'blue'],
  running: ['运行中', 'success'],
  stale: ['心跳已过期', 'error'],
  stopped: ['已停止', 'default'],
  unknown: ['未知', 'default'],
  waiting: ['等待就绪', 'warning'],
} satisfies Record<NetworkRow['state'] | WorkerRow['state'], [string, string]>;
const time = new Intl.DateTimeFormat('zh-CN', {
  dateStyle: 'short',
  hour12: false,
  timeStyle: 'medium',
  timeZone: 'Asia/Shanghai',
});

function timestamp(value: null | string) {
  const date = value ? Date.parse(value) : Number.NaN;
  return Number.isFinite(date) ? time.format(date) : '暂无记录';
}

const workers = computed(
  () =>
    new Map(
      snapshot.value?.workers.map((worker) => [worker.key, worker.label]),
    ),
);

const effect = computed(() => {
  const target = pending.value;
  if (!target) return '';
  const opening = target.change.enabled;
  switch (target.key) {
    case 'telegram': {
      return opening
        ? '已启用的机器人将恢复轮询、消息发送和通知投递。'
        : '将暂停所有机器人接收消息、单发、群发和通知投递。待发记录会保留。';
    }
    case 'telegram_account': {
      return opening
        ? '已授权的个人私聊监听、已绑定的冻结预警采集等后台任务将可使用账号网络。'
        : '将暂停个人账号监听与冻结预警群消息采集，保留本人授权。';
    }
    case 'telegram_account_network': {
      return opening
        ? '允许管理员手动发起登录和会话检查。后台监听仍由独立开关控制。'
        : '将暂停验证码、登录及会话检查。已配置的后台监听不受影响。';
    }
    case 'tron': {
      return opening
        ? '将恢复只读查链、扫块和充值核验。请检查节点、任务心跳及暂停期间的充值。'
        : '将暂停查链、扫块与到账核验，停止创建新链上充值单。';
    }
    case 'aws_lightsail': {
      return opening
        ? '允许已授权管理员调用 AWS 接口。创建、启停和删除实例仍需单独确认，可能产生费用。'
        : '将暂停云端查询和实例操作。现有云实例会继续运行并计费。';
    }
    case 'bark': {
      return opening
        ? '将恢复已授权的个人 Bark 通知及符合条件的秘书模式 Bark 投递。'
        : '将暂停个人 Bark 通知、相关私聊监听和秘书模式 Bark 投递。';
    }
    case 'private_notice': {
      return opening
        ? '将恢复秘书模式已授权消息的接收和第三方投递。请核对接收渠道与目标。'
        : '将暂停秘书模式消息接收与投递，不影响机器人指定用户私聊。';
    }
    default: {
      return opening
        ? '允许该服务按需调用外部接口。'
        : '将暂停该服务的外部请求。';
    }
  }
});
</script>

<template>
  <div class="network-controls">
    <Card>
      <template #title>
        <div class="management-toolbar">
          <h2>网络调用</h2>
          <div class="management-toolbar-actions">
            <span v-if="refreshedAt" class="meta">
              最近刷新 {{ timestamp(refreshedAt) }}（北京时间）
            </span>
            <Button :loading="loading" :disabled="saving" @click="refresh()">
              <template #icon
                ><RotateCw :size="15" aria-hidden="true"
              /></template>
              刷新状态
            </Button>
          </div>
        </div>
      </template>
      <p class="meta">
        开关对全系统生效。任务状态每 5
        秒刷新，按需调用的服务以最近请求结果为准。
      </p>
      <Alert
        v-if="warning"
        class="mt-3"
        :message="warning"
        show-icon
        type="warning"
      />
      <Alert
        v-if="loadError"
        class="mt-3"
        :message="loadError"
        show-icon
        type="error"
      />
      <p v-else-if="!snapshot || !refreshedAt" role="status">
        正在读取网络状态…
      </p>
      <template v-else>
        <p v-if="!canManage" class="mt-3">
          当前为只读模式，修改网络设置需要具名员工超级管理员。
          <RouterLink
            v-if="auth.session?.local_access"
            :to="{
              path: LOGIN_PATH,
              query: { redirect: '/admin/settings?tab=network' },
            }"
          >
            登录员工超级管理员账号
          </RouterLink>
        </p>
        <p v-if="saved" role="status" class="mt-3">{{ saved }}</p>
        <div class="readiness">
          <div>
            <strong>单发与群发</strong>
            <Tag :color="snapshot.broadcast_ready ? 'success' : 'warning'">
              {{ snapshot.broadcast_ready ? '可提交' : '暂停提交' }}
            </Tag>
            <span>待发 {{ snapshot.pending_messages }} 条</span>
          </div>
          <div>
            <strong>链上充值</strong>
            <Tag :color="snapshot.recharge_ready ? 'success' : 'warning'">
              {{ snapshot.recharge_ready ? '可开单' : '暂停开单' }}
            </Tag>
            <span>待到账 {{ snapshot.active_recharges }} 笔</span>
          </div>
        </div>
        <section v-for="row in snapshot.networks" :key="row.key" class="entry">
          <div>
            <h3>
              {{ row.label }}
              <Tag :color="states[row.state]?.[1]">{{
                states[row.state]?.[0] ?? '未知'
              }}</Tag>
            </h3>
            <p v-if="row.detail">{{ row.detail }}</p>
            <p v-if="row.workers.length" class="meta">
              关联任务 ·
              {{ row.workers.map((key) => workers.get(key) ?? key).join('、') }}
            </p>
            <p
              v-if="
                !row.workers.length || row.last_error_at || row.last_success_at
              "
              class="meta"
            >
              最近成功 {{ timestamp(row.last_success_at) }} · 最近异常
              {{ timestamp(row.last_error_at) }}
            </p>
          </div>
          <div class="switch">
            <Switch
              :aria-label="row.label"
              :checked="row.enabled"
              checked-children="开"
              un-checked-children="关"
              :disabled="!canManage || loading || saving || !!pending"
              :loading="saving && pending?.key === row.key"
              @change="ask(row)"
            />
            <span class="meta">{{
              row.source === 'database' ? '后台设置' : '继承初始值'
            }}</span>
          </div>
        </section>
        <Empty v-if="!snapshot.networks.length" description="暂无网络设置" />
      </template>
    </Card>
    <Card v-if="snapshot && refreshedAt && !loadError" title="后台任务状态">
      <section
        v-for="worker in snapshot.workers"
        :key="worker.key"
        class="entry"
      >
        <div>
          <h3>{{ worker.label }}</h3>
          <p v-if="worker.detail">{{ worker.detail }}</p>
          <p class="meta">最近心跳 {{ timestamp(worker.heartbeat_at) }}</p>
        </div>
        <Tag :color="states[worker.state]?.[1]">{{
          states[worker.state]?.[0] ?? '未知'
        }}</Tag>
      </section>
      <Empty
        v-if="!snapshot.workers.length"
        description="暂无任务心跳，运行状态未知"
      />
    </Card>
    <NetworkOptions
      v-if="canManage"
      :can-manage="canManage"
      @saved="refresh()"
    />
    <Modal
      v-if="pending"
      :open="true"
      :title="`${pending?.change.enabled ? '开启' : '关闭'}「${pending?.label}」？`"
      :confirm-loading="saving"
      :ok-text="pending?.change.enabled ? '确认开启' : '确认关闭'"
      :ok-type="pending?.change.enabled ? 'primary' : 'danger'"
      cancel-text="取消"
      :closable="!saving"
      :cancel-button-props="{ disabled: saving }"
      :mask-closable="false"
      @cancel="!saving && (pending = undefined)"
      @ok="save"
    >
      <p>{{ effect }}</p>
      <p>修改影响所有账号与机器人。已发出的请求可能继续完成。</p>
      <Alert
        v-if="pending?.change.confirm_pending !== undefined"
        :message="`当前有 ${pending.change.confirm_pending} 条待发消息。重新开启后，未取消的旧消息可能继续发送，请先核对待发记录。`"
        type="warning"
        show-icon
      />
      <Alert
        v-if="pending?.change.confirm_recharges !== undefined"
        :message="`当前有 ${pending.change.confirm_recharges} 笔待到账订单。暂停期间可能漏单，恢复后需人工核对付款记录。`"
        type="warning"
        show-icon
      />
    </Modal>
  </div>
</template>

<style scoped>
.network-controls {
  display: grid;
  gap: 1.25rem;
  font-variant-numeric: tabular-nums;
}

.network-controls :is(h2, h3, p) {
  margin: 0;
  font-size: inherit;
  overflow-wrap: anywhere;
}

.network-controls h3,
.readiness > div {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
}

.readiness {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(16rem, 100%), 1fr));
  gap: 0.75rem;
  padding: 1rem;
  margin: 1rem 0 0.25rem;
  background: var(--management-canvas);
  border-radius: 0.65rem;
}

.network-controls h3 {
  font-size: 1rem;
  font-weight: 600;
}

.network-controls .meta {
  font-size: 0.8125rem;
  font-weight: 400;
  color: var(--management-secondary);
}

.entry {
  display: flex;
  gap: 1rem;
  align-items: center;
  justify-content: space-between;
  padding-block: 1rem;
}

.entry + .entry {
  border-top: 1px solid var(--management-divider);
}

.entry p {
  margin-top: 0.25rem;
}

.switch {
  display: grid;
  flex: none;
  gap: 0.35rem;
  justify-items: end;
}
</style>
