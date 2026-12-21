<script lang="ts" setup>
import { computed, shallowRef } from 'vue';

import { Alert } from 'ant-design-vue';

import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';
import PrivateMessageSender from './private-message-sender.vue';
import SecretaryOverview from './secretary-overview.vue';

const auth = useAuthStore();
const expanded = shallowRef(false);
const canView = computed(
  () => auth.can('settings.manage') && auth.moduleEnabled('private_notices'),
);
const restriction = computed(() => {
  if (!canView.value) return '当前账号无法访问私聊通知，或私聊通知模块已关闭。';
  if (
    !['broadcasts.manage', 'directory.read', 'bots.read'].every((key) =>
      auth.can(key),
    )
  ) {
    return '当前账号没有通过机器人发送私聊消息的权限。';
  }
  if (
    !['telegram', 'broadcasts', 'directory'].every((key) =>
      auth.moduleEnabled(key),
    )
  ) {
    return '要发送私聊消息，请先启用机器人管理与轮询、消息群发和用户与群组模块。';
  }
  return '';
});

function toggleOverview(event: Event) {
  expanded.value = (event.currentTarget as HTMLDetailsElement).open;
}
</script>

<template>
  <ManagementPage
    title="私聊通知"
    description="通过机器人给指定用户发送消息。一次只发送给一位曾主动私聊该机器人的用户。"
  >
    <Alert v-if="restriction" type="warning" :message="restriction" show-icon />
    <PrivateMessageSender v-else :key="auth.session?.user?.id" />
    <p
      v-if="auth.can('settings.manage') && auth.moduleEnabled('bark')"
      class="mt-5 text-sm text-muted-foreground"
    >
      <RouterLink to="/admin/bark" class="text-primary underline"
        >前往 Bark 通知</RouterLink
      >
      <template
        v-if="auth.can('directory.read') && auth.moduleEnabled('directory')"
      >
        设置通知参数<template v-if="auth.moduleEnabled('accounts')"
          >和私聊推送内容</template
        >。
      </template>
      用户可在机器人私聊中通过 <code>/bark</code> 管理设备和接收提醒的内容。
    </p>
    <details v-if="canView" class="mt-5" @toggle="toggleOverview">
      <summary class="cursor-pointer font-medium">
        秘书模式与第三方通知统计
      </summary>
      <SecretaryOverview v-if="expanded" :key="auth.session?.user?.id" />
    </details>
  </ManagementPage>
</template>
