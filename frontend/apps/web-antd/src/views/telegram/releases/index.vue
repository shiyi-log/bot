<script lang="ts" setup>
import type { DeploymentAction, DeploymentOperation } from '#/api/deployment';

import {
  computed,
  onActivated,
  onDeactivated,
  onMounted,
  shallowRef,
  useId,
  watch,
} from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';

import { Alert, Button, Card, Input, Modal, Spin, Tag } from 'ant-design-vue';

import { isEmbeddedReleaseConsole } from '#/router/access';
import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';
import { useDeployment } from './use-deployment';

const auth = useAuthStore();
const router = useRouter();
const route = useRoute();

const {
  actionError,
  activate,
  deactivate,
  isBusy,
  loading,
  login,
  logout,
  mutation,
  overview,
  pageError,
  reconnecting,
  reload,
  submit,
  verifyingSubmission,
} = useDeployment();

const id = useId();
const username = shallowRef('');
const password = shallowRef('');
const rollbackVersion = shallowRef('');
const proposedOperation = shallowRef<DeploymentOperation>();

const rollbackVersions = computed(
  () => overview.value?.rollback_versions ?? [],
);
const rollbackConfirmation = computed(
  () => proposedOperation.value?.action === 'rollback',
);
const statusLabels = {
  failed: '版本切换失败',
  preparing: '校验并准备目标版本',
  queued: '等待执行',
  succeeded: '版本切换成功',
  switching: '正在切换版本',
};
const statusColors = {
  failed: 'error',
  preparing: 'processing',
  queued: 'default',
  succeeded: 'success',
  switching: 'processing',
};

watch(rollbackVersions, (versions) => {
  if (!versions.includes(rollbackVersion.value)) {
    rollbackVersion.value = versions[0] ?? '';
  }
});

onMounted(activate);
onActivated(activate);
onDeactivated(deactivate);

async function checkBackofficeSession() {
  await auth.refreshSession().catch(() => null);
  if (!auth.canEnter) {
    await router.replace({
      path: LOGIN_PATH,
      query: { redirect: route.fullPath },
    });
  } else if (!auth.can('deployment.manage')) {
    await router.replace({ name: 'BackofficeForbidden' });
  }
}

watch(
  () => overview.value?.authenticated,
  (authenticated) => {
    if (!isEmbeddedReleaseConsole && authenticated === false) {
      void checkBackofficeSession();
    }
  },
);

function signIn(): void {
  const credentials = {
    password: password.value,
    username: username.value.trim(),
  };
  if (isBusy.value || !credentials.username || !credentials.password) {
    return;
  }
  password.value = '';
  void login(credentials);
}

function showConfirmation(
  action: DeploymentAction,
  targetVersion: string,
): void {
  const currentVersion = overview.value?.current_version;
  if (!currentVersion || !targetVersion || isBusy.value) {
    return;
  }
  proposedOperation.value = {
    action,
    source_version: currentVersion,
    target_version: targetVersion,
  };
}

function closeConfirmation(): void {
  proposedOperation.value = undefined;
}

function confirmOperation(): void {
  const operation = proposedOperation.value;
  if (operation) {
    closeConfirmation();
    void submit(operation);
  }
}
</script>

<template>
  <ManagementPage title="版本管理">
    <div class="version-layout">
      <Alert
        v-if="reconnecting"
        message="服务暂时不可用，正在重连。"
        show-icon
        type="info"
      />
      <Alert
        v-if="verifyingSubmission && !reconnecting"
        message="正在核对任务提交结果。"
        show-icon
        type="info"
      />
      <Alert v-if="actionError" :message="actionError" show-icon type="error" />
      <Alert v-if="pageError" :message="pageError" show-icon type="warning">
        <template #action
          ><Button :loading="loading" size="small" @click="reload"
            >重新加载</Button
          ></template
        >
      </Alert>

      <Spin v-if="loading && !overview" tip="正在加载版本信息…" />
      <Card
        v-else-if="
          isEmbeddedReleaseConsole && overview && !overview.authenticated
        "
        title="版本管理登录"
      >
        <form class="login-form" @submit.prevent="signIn">
          <p class="secondary">使用 Django 超级管理员账号登录。</p>
          <label :for="`${id}-user`">管理员账号</label>
          <Input
            :id="`${id}-user`"
            v-model:value="username"
            :disabled="isBusy"
            autocomplete="username"
            name="username"
            required
          />
          <label :for="`${id}-password`">密码</label>
          <Input.Password
            :id="`${id}-password`"
            v-model:value="password"
            :disabled="isBusy"
            autocomplete="current-password"
            name="password"
            required
          />
          <Button
            class="login-action"
            :disabled="isBusy || !username.trim() || !password"
            :loading="mutation === 'login'"
            html-type="submit"
            type="primary"
            >登录版本管理</Button
          >
        </form>
      </Card>

      <Alert
        v-else-if="overview && !overview.authenticated"
        show-icon
        type="warning"
        message="版本管理需要 Django 超级管理员会话。"
      />

      <template v-else-if="overview?.authenticated">
        <Card>
          <div class="version-summary">
            <dl class="version-facts">
              <div>
                <dt>当前版本</dt>
                <dd data-testid="current-version">
                  {{ overview.current_version ?? '等待安装' }}
                </dd>
              </div>
              <div>
                <dt>稳定渠道升级目标</dt>
                <dd data-testid="upgrade-version">
                  {{ overview.upgrade_version ?? '—' }}
                </dd>
              </div>
            </dl>
            <div class="version-actions">
              <Button :disabled="isBusy" :loading="loading" @click="reload"
                >刷新版本</Button
              >
              <Button
                v-if="isEmbeddedReleaseConsole"
                :disabled="isBusy"
                :loading="mutation === 'logout'"
                @click="logout"
                >退出版本管理</Button
              >
            </div>
          </div>
        </Card>

        <Card v-if="overview.job" title="最近操作">
          <div
            class="job-status"
            :data-job-id="overview.job.id"
            :data-status="overview.job.status"
            data-testid="release-job"
            role="status"
          >
            <Tag :color="statusColors[overview.job.status]">{{
              statusLabels[overview.job.status]
            }}</Tag>
            <span
              >{{ overview.job.source_version }} →
              {{ overview.job.target_version }}</span
            >
            <p v-if="overview.job.message" class="secondary">
              {{ overview.job.message }}
            </p>
          </div>
        </Card>

        <div class="version-controls">
          <Card title="在线升级">
            <div class="version-control">
              <p v-if="overview.upgrade_version" class="secondary">
                切换到 Fuwu 稳定渠道的 {{ overview.upgrade_version }}。
              </p>
              <p v-else class="secondary">
                {{ overview.upgrade_error ?? '稳定渠道暂无更高版本。' }}
              </p>
              <Button
                :disabled="isBusy || !overview.upgrade_version"
                type="primary"
                @click="
                  showConfirmation('upgrade', overview.upgrade_version ?? '')
                "
                >在线升级</Button
              >
            </div>
          </Card>

          <Card title="版本回退">
            <div class="version-control">
              <template v-if="rollbackVersions.length">
                <label :for="`${id}-rollback`">回退目标版本</label>
                <select
                  :id="`${id}-rollback`"
                  v-model="rollbackVersion"
                  class="version-select"
                  :disabled="isBusy"
                >
                  <option
                    v-for="version in rollbackVersions"
                    :key="version"
                    :value="version"
                  >
                    {{ version }}
                  </option>
                </select>
              </template>
              <p v-else class="secondary">
                {{ overview.rollback_error ?? '暂无可选的历史版本。' }}
              </p>
              <Button
                :disabled="isBusy || !rollbackVersion"
                @click="showConfirmation('rollback', rollbackVersion)"
                >版本回退</Button
              >
            </div>
          </Card>
        </div>
      </template>
    </div>

    <Modal
      :open="Boolean(proposedOperation)"
      :title="rollbackConfirmation ? '确认版本回退' : '确认在线升级'"
      :ok-text="rollbackConfirmation ? '确认回退' : '确认升级'"
      :ok-button-props="{ disabled: isBusy }"
      cancel-text="取消"
      @ok="confirmOperation"
      @cancel="closeConfirmation"
    >
      <template v-if="proposedOperation">
        <p>
          当前版本 {{ proposedOperation.source_version }}，目标版本
          {{ proposedOperation.target_version }}。
        </p>
        <p>系统会先检查数据库兼容性并备份 SQLite。切换时后台任务会短暂停顿。</p>
        <p v-if="rollbackConfirmation">
          回退保留当前数据。旧版无法使用现有数据库时，系统会取消回退。
        </p>
        <p v-else>
          支持平滑升级的托管镜像会在兼容迁移期间继续提供网页和
          API。其他迁移需要维护窗口。
        </p>
      </template>
    </Modal>
  </ManagementPage>
</template>

<style scoped>
.version-layout,
.version-control,
.login-form {
  display: grid;
  gap: 0.75rem;
}

.version-layout {
  gap: 1rem;
}

.login-form {
  max-width: 28rem;
  margin-inline: auto;
}

.login-action {
  justify-self: start;
}

.version-summary,
.version-facts,
.version-actions,
.job-status {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 1.5rem;
  align-items: center;
}

.version-summary {
  justify-content: space-between;
}

.version-facts,
.version-facts dd,
.secondary {
  margin: 0;
}

.version-facts dt,
.secondary {
  color: var(--management-secondary);
}

.version-facts dd {
  font-size: 1.25rem;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}

.job-status p {
  flex-basis: 100%;
}

.version-controls {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 19rem), 1fr));
  gap: 1rem;
}

.version-control {
  justify-items: start;
}

.version-select {
  min-width: 8rem;
  padding: 0.4rem 0.65rem;
  color: var(--management-content);
  background: var(--management-surface);
  border: 1px solid var(--management-divider);
  border-radius: 0.375rem;
}
</style>
