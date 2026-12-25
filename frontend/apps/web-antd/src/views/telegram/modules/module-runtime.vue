<script setup lang="ts">
import type { ModuleState } from '#/api/modules';
import type {
  NetworkControls,
  NetworkRow,
  WorkerRow,
} from '#/api/network-control';

import { computed } from 'vue';

import dayjs from 'dayjs';

import { observedWorker, telegramStatusConflict } from '#/api/network-control';

import NetworkSettingsLink from '../components/network-settings-link.vue';

const props = defineProps<{
  item: ModuleState;
  network: NetworkControls | null | undefined;
}>();

// 只关联后端已有的观测。后台账号网络与手动登录许可独立，链上核验不影响站内码。
const sources: Record<string, string> = {
  accounts: 'telegram_account',
  bark: 'bark',
  broadcasts: 'telegram',
  lightsail: 'aws_lightsail',
  price_888: 'price_888',
  private_messages: 'telegram',
  private_notices: 'private_notice',
  recharge: 'tron',
  telegram: 'telegram',
  telegram_account_network: 'telegram_account_network',
  tron: 'tron',
  usdt_price: 'usdt_price',
};
const states: Record<NetworkRow['state'] | WorkerRow['state'], string> = {
  error: '异常',
  off: '已关闭',
  partial: '部分可用',
  ready: '允许调用',
  running: '运行中',
  stale: '心跳失效',
  stopped: '已停止',
  unknown: '未知',
  waiting: '等待就绪',
};
const source = computed(() =>
  Object.hasOwn(sources, props.item.key) ? sources[props.item.key] : undefined,
);
const row = computed(() =>
  props.network?.networks.find((entry) => entry.key === source.value),
);
const workers = computed(() => {
  const selected: Record<string, string[]> = {
    broadcasts: ['process_private_messages'],
    private_messages: ['process_private_messages'],
    recharge: ['scan_tron_blocks', 'recharge'],
    telegram: ['run_bot', 'process_private_messages'],
  };
  return (selected[props.item.key] ?? []).map((key) =>
    props.network ? observedWorker(props.network, key) : undefined,
  );
});
function validTime(value: null | string) {
  return typeof value === 'string' && dayjs(value).isValid();
}
const readiness = computed(() => {
  if (['broadcasts', 'private_messages'].includes(props.item.key))
    return props.network?.broadcast_ready;
  if (props.item.key === 'recharge') return props.network?.recharge_ready;
  return undefined;
});
// 汇总值和心跳可能跨越一次开关变更。两者矛盾时不能把任一旧结果展示为就绪。
const conflict = computed(
  () =>
    readiness.value === null ||
    (props.item.key === 'telegram' &&
      props.network &&
      row.value &&
      telegramStatusConflict(props.network, row.value)),
);
const unavailable = computed(
  () =>
    !row.value ||
    !['error', 'off', 'partial', 'ready', 'running', 'waiting'].includes(
      row.value.state,
    ) ||
    row.value.enabled === (row.value.state === 'off') ||
    (props.item.key === 'telegram_account_network' &&
      (row.value.version !== props.item.version ||
        row.value.enabled !== props.item.enabled)),
);
</script>

<template>
  <div v-if="source" class="module-runtime">
    <p v-if="network === undefined">正在核对网络与任务状态…</p>
    <p v-else-if="unavailable || !row">
      无法确认网络与任务状态（status_unknown），请刷新模块状态或核对
      <NetworkSettingsLink />。
    </p>
    <template v-else>
      <p>
        {{ row.label }} · 许可{{ row.enabled ? '开启' : '关闭' }} · 版本
        {{ row.version }}
        <template v-if="!item.effective && row.enabled">
          · 此许可不代表本模块已生效。
        </template>
        <template v-else-if="!conflict">
          · 网络状态 {{ states[row.state] }}（{{ row.state }}）{{ row.detail }}
        </template>
      </p>
      <template v-if="item.effective && row.enabled">
        <p v-for="(worker, index) in workers" :key="index">
          <template v-if="worker">
            {{ worker.label }} · {{ states[worker.state] }}（{{
              worker.state
            }}）{{ worker.detail }}
            <time
              v-if="worker.heartbeat_at && validTime(worker.heartbeat_at)"
              :datetime="worker.heartbeat_at"
            >
              · 最近心跳
              {{ dayjs(worker.heartbeat_at).format('MM-DD HH:mm:ss') }}
            </time>
          </template>
          <template v-else>
            缺少任务心跳信息，请核对 <NetworkSettingsLink />。
          </template>
        </p>
        <p v-if="conflict">
          汇总状态与任务心跳不一致（status_unknown），请刷新核对。
        </p>
        <p v-else-if="readiness !== undefined">
          {{ item.key === 'recharge' ? '链上充值核验' : '消息投递'
          }}{{ readiness ? '已就绪' : '未就绪' }}。
        </p>
      </template>
      <p v-if="item.key === 'recharge' && item.effective">
        站内充值码不依赖 TRON 网络。
      </p>
      <p
        v-if="
          item.effective &&
          (!['ready', 'running'].includes(row.state) ||
            readiness === false ||
            conflict)
        "
      >
        <template v-if="!network?.can_manage">
          请联系具名员工超级管理员核对
        </template>
        <template v-else>请核对</template>
        <NetworkSettingsLink /> 中的许可与任务状态。
      </p>
    </template>
  </div>
</template>

<style scoped>
.module-runtime {
  margin-top: 0.5rem;
  font-size: 0.875rem;
  line-height: 1.6;
  color: var(--management-secondary);
  overflow-wrap: anywhere;
}

.module-runtime p {
  margin: 0;
}
</style>
