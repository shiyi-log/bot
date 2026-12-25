<script lang="ts" setup>
import { computed, shallowRef } from 'vue';

import { Alert } from 'ant-design-vue';

import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';
import PrivateMessageSender from './private-message-sender.vue';
import SecretaryOverview from './secretary-overview.vue';
import { usePrivateMessageRestriction } from './use-private-message-restriction';

const auth = useAuthStore();
const expanded = shallowRef(false);
const notificationSettings = computed(() =>
  auth.moduleEnabled('accounts')
    ? '设置通知参数和私聊推送内容。'
    : '设置通知参数。',
);
const canView = computed(
  () => auth.can('settings.manage') && auth.moduleEnabled('private_notices'),
);
const restriction = usePrivateMessageRestriction();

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
      <RouterLink to="/admin/bark" class="text-primary underline">
        前往 Bark 通知
      </RouterLink>
      <template v-if="auth.can('directory.read')">
        {{ notificationSettings }}
      </template>
      <template v-if="auth.moduleEnabled('telegram')">
        用户可在机器人私聊中通过
        <code>/bark</code> 管理设备和接收提醒的内容。
      </template>
    </p>
    <details v-if="canView" class="mt-5" @toggle="toggleOverview">
      <summary class="cursor-pointer font-medium">
        秘书模式与第三方通知统计
      </summary>
      <SecretaryOverview v-if="expanded" :key="auth.session?.user?.id" />
    </details>
  </ManagementPage>
</template>
