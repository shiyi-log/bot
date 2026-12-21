<script lang="ts" setup>
import type { ModuleState } from '#/api/modules';

import {
  computed,
  onActivated,
  onBeforeUnmount,
  onMounted,
  shallowRef,
} from 'vue';
import { RouterLink, useRouter } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';

import {
  Alert,
  Button,
  Card,
  Empty,
  Input,
  message,
  Modal,
  Spin,
  Switch,
  Tag,
} from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { getModulesApi, setModuleApi } from '#/api/modules';
import { updateMenus } from '#/router/guard';
import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';
import NetworkSettingsLink from '../components/network-settings-link.vue';

const auth = useAuthStore();
const router = useRouter();
const items = shallowRef<ModuleState[]>([]);
const pending = shallowRef<ModuleState>();
const confirming = shallowRef(false);
const keyword = shallowRef('');
const error = shallowRef('');
const loading = shallowRef(false);
const saving = shallowRef(false);
let active = true;

const byKey = computed(() => new Map(items.value.map((m) => [m.key, m])));
const effectiveCount = computed(
  () => items.value.filter((m) => m.effective).length,
);
const affected = computed(() =>
  items.value
    .filter(
      (item) =>
        item.effective && item.requires.includes(pending.value?.key ?? ''),
    )
    .map((item) => item.label),
);

const groups = computed(() => {
  const result = new Map<string, ModuleState[]>();
  const filter = keyword.value.trim().toLowerCase();
  for (const item of items.value) {
    if (
      !`${item.label} ${item.group} ${item.key}`.toLowerCase().includes(filter)
    )
      continue;
    const group = result.get(item.group) ?? [];
    group.push(item);
    result.set(item.group, group);
  }
  return [...result];
});

function missing(item: ModuleState) {
  return item.requires
    .filter((key) => !byKey.value.get(key)?.effective)
    .map((key) => byKey.value.get(key)?.label ?? key)
    .join('、');
}

function apply(modules: ModuleState[]) {
  items.value = modules;
  auth.setDisabledModules(
    modules.filter((m) => !m.effective).map((m) => m.key),
  );
  updateMenus(router);
}

async function load() {
  if (loading.value || saving.value || pending.value) return;
  loading.value = true;
  error.value = '';
  try {
    const result = await getModulesApi();
    if (active) apply(result.modules);
  } catch (cause) {
    error.value = botApiErrorMessage(cause, '读取模块失败，请刷新重试。');
  } finally {
    loading.value = false;
  }
}

function toggle(item: ModuleState) {
  if (loading.value || saving.value || pending.value || error.value) return;
  pending.value = item;
  if (item.enabled) confirming.value = true;
  else void save();
}

async function save() {
  const target = pending.value;
  if (!target || saving.value || (target.enabled && !confirming.value)) return;
  saving.value = true;
  try {
    const result = await setModuleApi(target);
    if (!active) return;
    apply(result.modules);
    const updated = byKey.value.get(target.key);
    if (updated?.enabled && !updated.effective) {
      message.warning(`${target.label}已开启，仍需开启${missing(updated)}。`);
    } else {
      message.success(`已${target.enabled ? '关闭' : '开启'}${target.label}`);
    }
  } catch (cause) {
    error.value =
      cause instanceof BotApiError && cause.status === 409
        ? '模块状态已被其他管理员修改，请刷新后重新确认。'
        : botApiErrorMessage(cause, '无法确认保存结果，请刷新核对后再操作。');
  } finally {
    if (target.enabled) confirming.value = false;
    else pending.value = undefined;
    saving.value = false;
  }
}

onMounted(load);
onActivated(load);
onBeforeUnmount(() => {
  active = false;
});
</script>

<template>
  <ManagementPage title="模块管理">
    <template #description>
      <p>
        业务模块控制所有账号和机器人的功能入口。关闭后保留配置和历史记录。
        网络许可和后台进程状态请查看 <NetworkSettingsLink />。
      </p>
    </template>
    <div class="management-toolbar mb-4">
      <span aria-live="polite">
        共 {{ items.length }} 个模块，{{ effectiveCount }} 个已开启且依赖满足
      </span>
      <div class="management-toolbar-actions">
        <Input
          v-model:value="keyword"
          allow-clear
          aria-label="搜索模块"
          class="management-search"
          placeholder="搜索模块或分组"
        />
        <Button :loading="loading" :disabled="!!pending" @click="load">
          刷新状态
        </Button>
      </div>
    </div>

    <Alert v-if="error" class="mb-4" show-icon type="error" :message="error" />
    <Spin :spinning="loading">
      <div class="grid gap-4">
        <Card v-for="[group, rows] in groups" :key="group" :title="group">
          <section v-for="item in rows" :key="item.key" class="module-row">
            <div>
              <h3 class="module-label">
                {{ item.label }}
                <Tag v-if="item.enabled && !item.effective" color="warning">
                  等待依赖
                </Tag>
              </h3>
              <p>{{ item.description }}</p>
              <p v-if="missing(item)">需先开启{{ missing(item) }}。</p>
              <template v-if="item.key === 'lightsail' && item.effective">
                <RouterLink
                  v-if="auth.can('lightsail.manage')"
                  to="/admin/lightsail"
                >
                  管理 AWS 账号和服务器
                </RouterLink>
                <RouterLink
                  v-else-if="auth.session?.local_access"
                  :to="{
                    path: LOGIN_PATH,
                    query: { redirect: '/admin/lightsail' },
                  }"
                >
                  登录员工超级管理员账号以管理光帆
                </RouterLink>
              </template>
            </div>
            <Switch
              :aria-label="item.label"
              :checked="item.enabled"
              checked-children="开"
              :disabled="loading || !!pending || !!error"
              :loading="saving && pending?.key === item.key"
              un-checked-children="关"
              @change="toggle(item)"
            />
          </section>
        </Card>
        <Empty
          v-if="!loading && !error && !groups.length"
          :description="items.length ? '未找到匹配的模块' : '暂无可管理的模块'"
        />
      </div>
    </Spin>
    <Modal
      :open="confirming"
      :after-close="() => (pending = undefined)"
      :title="`关闭「${pending?.label}」？`"
      :confirm-loading="saving"
      ok-text="确认关闭"
      ok-type="danger"
      cancel-text="取消"
      :closable="!saving"
      :cancel-button-props="{ disabled: saving }"
      :mask-closable="false"
      @cancel="!saving && (confirming = false)"
      @ok="save"
    >
      <p>{{ pending?.description }}</p>
      <p v-if="affected.length">
        同时暂停{{ affected.join('、') }}，保留各自的开关设置。
      </p>
      <p>已发出的请求或正在处理的批次可能继续完成。</p>
      <Alert
        v-if="pending && ['commerce', 'recharge', 'tron'].includes(pending.key)"
        type="warning"
        show-icon
        message="请先核对待到账订单。暂停期间可能漏单，恢复后需人工核对链上记录。"
      />
    </Modal>
  </ManagementPage>
</template>

<style scoped>
.module-row {
  display: flex;
  gap: 1rem;
  align-items: center;
  justify-content: space-between;
  padding-block: 1rem;
}

.module-row:first-child {
  padding-top: 0;
}

.module-row:last-child {
  padding-bottom: 0;
}

.module-row + .module-row {
  border-top: 1px solid var(--management-divider);
}

.module-label {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
  margin: 0;
  font-size: 1rem;
  font-weight: 600;
}

.module-row p {
  margin: 0.25rem 0 0;
  line-height: 1.6;
  color: var(--management-secondary);
}

.module-row a {
  display: inline-block;
  margin-top: 0.5rem;
  color: var(--management-focus);
}
</style>
