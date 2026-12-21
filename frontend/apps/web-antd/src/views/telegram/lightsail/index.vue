<script setup lang="ts">
import type { LightsailAccount, LightsailDirectory } from '#/api/lightsail';

import { computed, onActivated, onDeactivated, shallowRef, watch } from 'vue';

import {
  Alert,
  Button,
  Card,
  Empty,
  message,
  Select,
  Spin,
} from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';
import { getLightsailDirectory } from '#/api/lightsail';
import { getNetworkControlsApi } from '#/api/network-control';
import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';
import NetworkSettingsLink from '../components/network-settings-link.vue';
import { useLiveStatus } from '../use-live-status';
import AccountEditor from './account-editor.vue';
import InstanceList from './instance-list.vue';

const auth = useAuthStore();
const active = shallowRef(true);
const allowed = computed(
  () =>
    active.value &&
    auth.can('lightsail.manage') &&
    auth.moduleEnabled('lightsail'),
);
const directory = shallowRef<LightsailDirectory>();
const account = shallowRef<LightsailAccount>();
const region = shallowRef('');
const editor = shallowRef<{ account?: LightsailAccount }>();
const error = shallowRef('');
const warning = shallowRef('');
const refresh = shallowRef(0);
const accounts = computed(() => directory.value?.accounts ?? []);
const regions = computed(() => directory.value?.regions ?? []);

// 仅查询后台许可，避免重复读取实例。切换网络时保留本地账号编辑和已选区域。
const liveNetwork = useLiveStatus(
  () =>
    allowed.value &&
    !!directory.value &&
    auth.can('settings.manage') &&
    auth.moduleEnabled('settings'),
  async (signal) => {
    const data = await getNetworkControlsApi(signal);
    return (
      data.networks.find((row) => row.key === 'aws_lightsail')?.enabled ?? null
    );
  },
);
watch(liveNetwork, (enabled) => {
  if (
    directory.value &&
    typeof enabled === 'boolean' &&
    directory.value.network_enabled !== enabled
  )
    directory.value = { ...directory.value, network_enabled: enabled };
});

function selectAccount(id: unknown, previousRegion?: string) {
  account.value = accounts.value.find((item) => item.id === id);
  region.value =
    previousRegion && regions.value.includes(previousRegion)
      ? previousRegion
      : (account.value?.region ?? '');
}

watch([() => auth.session?.user?.id, allowed], () => {
  warning.value = '';
  account.value = undefined;
  region.value = '';
  editor.value = undefined;
});

watch(
  [() => auth.session?.user?.id, allowed, refresh],
  async (_, __, cleanup) => {
    directory.value = undefined;
    error.value = '';
    if (!allowed.value) return;
    const request = new AbortController();
    cleanup(() => request.abort());
    try {
      const result = await getLightsailDirectory(request.signal);
      if (request.signal.aborted) return;
      directory.value = result;
      const initial =
        result.accounts.find((item) => item.enabled) ?? result.accounts[0];
      selectAccount(account.value?.id ?? initial?.id, region.value);
    } catch (error_) {
      if (!request.signal.aborted) {
        error.value = botApiErrorMessage(error_, '账号列表加载失败，请重试。');
      }
    }
  },
  { immediate: true },
);

function changed(saved?: LightsailAccount) {
  message.success(
    saved ? '已保存 AWS 账号' : '已移除本地账号，云端实例不受影响',
  );
  editor.value = undefined;
  warning.value = '';
  account.value = saved;
  region.value = saved?.region ?? '';
  refresh.value++;
}

function recheck(reason: string) {
  editor.value = undefined;
  warning.value = reason;
  refresh.value++;
}

onActivated(() => {
  active.value = true;
});
onDeactivated(() => {
  active.value = false;
});
</script>

<template>
  <ManagementPage
    title="AWS 光帆"
    description="选择 AWS 账号和区域，查看或管理该区域的 Lightsail 实例。"
  >
    <Alert
      v-if="!allowed"
      type="warning"
      message="当前账号无权管理 AWS 光帆，或该模块已关闭。"
      show-icon
    />
    <template v-else>
      <Alert
        v-if="warning"
        class="mb-3"
        :message="warning"
        type="warning"
        show-icon
        closable
        @close="warning = ''"
      />
      <Alert v-if="error" type="error" :message="error" show-icon>
        <template #action><Button @click="refresh++">重试</Button></template>
      </Alert>
      <Spin v-else-if="!directory" class="block py-12" />
      <template v-else>
        <Card>
          <template #title>
            <div class="management-toolbar">
              <h2>AWS 账号</h2>
              <div class="management-toolbar-actions">
                <Button v-if="account" @click="editor = { account }">
                  编辑账号
                </Button>
                <Button
                  :type="accounts.length > 0 ? 'default' : 'primary'"
                  @click="editor = {}"
                >
                  添加账号
                </Button>
              </div>
            </div>
          </template>

          <div v-if="accounts.length > 0" class="management-toolbar-actions">
            <Select
              class="account-filter"
              :value="account?.id"
              :options="
                accounts.map((item) => ({
                  value: item.id,
                  label: [
                    item.name,
                    item.access_key_hint,
                    item.enabled ? '' : '已停用',
                  ]
                    .filter(Boolean)
                    .join(' · '),
                }))
              "
              option-filter-prop="label"
              show-search
              aria-label="AWS 账号"
              placeholder="选择 AWS 账号"
              @change="(id) => selectAccount(id)"
            />
            <Select
              v-model:value="region"
              class="region-filter"
              show-search
              aria-label="AWS 区域"
              placeholder="选择 AWS 区域"
              :disabled="!account"
              :options="regions.map((value) => ({ value }))"
            />
            <Button @click="refresh++">刷新账号</Button>
          </div>
          <Empty
            v-else
            description="还没有 AWS 账号，请先添加 IAM 访问密钥。"
            :image="Empty.PRESENTED_IMAGE_SIMPLE"
          />
          <Alert
            v-if="liveNetwork === null"
            class="mt-3"
            type="warning"
            show-icon
            message="暂时无法确认 AWS 网络许可，正在等待重新核对。"
          />
          <Alert
            v-else-if="!directory.network_enabled"
            class="mt-3"
            type="info"
            show-icon
            message="AWS 网络调用已关闭，可以管理账号，暂时无法查询或操作实例。"
          >
            <template #description>
              请在 <NetworkSettingsLink /> 开启 AWS
              光帆网络。关闭网络不会停止已有实例或计费。
            </template>
          </Alert>
          <Alert
            v-else-if="account && !account.enabled"
            class="mt-3"
            type="warning"
            show-icon
            message="此账号已停用。可在编辑账号中重新启用，停用期间 AWS 仍会计费。"
          />
        </Card>

        <!-- 切换目标时销毁实例表、旧请求和确认弹窗，重新绑定账号版本。 -->
        <InstanceList
          v-if="
            account?.enabled &&
            liveNetwork !== null &&
            directory.network_enabled &&
            regions.includes(region)
          "
          :key="`${account.id}:${account.version}:${region}`"
          :scope="{ account, region }"
        />
        <AccountEditor
          v-if="editor"
          :account="editor.account"
          :regions="regions"
          @cancel="editor = undefined"
          @changed="changed"
          @refresh="recheck"
        />
      </template>
    </template>
  </ManagementPage>
</template>

<style scoped>
.account-filter {
  width: min(100%, 22rem);
}
.region-filter {
  width: min(100%, 14rem);
}
</style>
