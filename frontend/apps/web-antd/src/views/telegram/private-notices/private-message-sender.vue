<script lang="ts" setup>
import type { EntityOption } from '../use-entity-options';

import type { PrivateRecipient } from '#/api/private-message';
import type { TelegramBot } from '#/api/telegram-bots';

import { computed, onBeforeUnmount, reactive, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { Alert, Button, Card } from 'ant-design-vue';

import { getPrivateRecipientsApi } from '#/api/private-message';
import { getTelegramBotApi, getTelegramBotsApi } from '#/api/telegram-bots';

import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';
import PrivateMessageEditor from './private-message-editor.vue';
import PrivateMessageHistory from './private-message-history.vue';

const route = useRoute();
const router = useRouter();
const current = shallowRef<TelegramBot>();
const history = shallowRef<InstanceType<typeof PrivateMessageHistory>>();
const locked = shallowRef(false);
const recipientFailure = shallowRef(false);
const bots = reactive(
  useEntityOptions({
    find: getTelegramBotApi,
    label: (bot) => `${bot.name} · #${bot.id}`,
    list: getTelegramBotsApi,
  }),
);
const ready = computed(() => {
  const bot = current.value;
  if (!bot?.enabled || !bot.credential_configured || !bot.telegram_id)
    return false;
  return typeof bot.telegram_id === 'number'
    ? Number.isSafeInteger(bot.telegram_id) && bot.telegram_id > 0
    : /^[1-9]\d*$/.test(bot.telegram_id);
});
let recipientRequest: AbortController | undefined;
let selection = 0;

function recipientLabel(item: PrivateRecipient) {
  if (
    !Number.isSafeInteger(item.id) ||
    item.id <= 0 ||
    typeof item.telegram_id !== 'string' ||
    !/^[1-9]\d*$/.test(item.telegram_id)
  )
    return;
  const name = [item.first_name, item.last_name].filter(Boolean).join(' ');
  return [
    name,
    item.username && `@${item.username}`,
    `Telegram ID ${item.telegram_id}`,
  ]
    .filter(Boolean)
    .join(' · ');
}

const recipients = reactive(
  useEntityOptions({
    label: recipientLabel,
    list: async (params) => {
      const bot = current.value?.id;
      if (!bot || !ready.value) throw new Error();
      recipientRequest?.abort();
      const request = new AbortController();
      recipientRequest = request;
      recipientFailure.value = false;
      try {
        return await getPrivateRecipientsApi(
          { ...params, bot },
          request.signal,
        );
      } catch (error) {
        if (!request.signal.aborted) recipientFailure.value = true;
        throw error;
      }
    },
  }),
);

function reset() {
  selection++;
  current.value = undefined;
  recipientRequest?.abort();
  recipients.reset();
  recipientFailure.value = false;
  locked.value = false;
  bots.reset();
}

async function restore() {
  reset();
  if (route.name !== 'TelegramPrivateNotices') return;
  const request = selection;
  const bot = await bots.resolve(route.query.bot);
  if (request === selection) current.value = bot;
}

function selectBot(option?: EntityOption) {
  if (!option || locked.value) return;
  const bot = String(option.value);
  if (route.query.bot !== bot)
    return router.replace({ name: 'TelegramPrivateNotices', query: { bot } });
}

function selectRecipient(option?: EntityOption) {
  if (locked.value || !ready.value) return;
  recipients.select(option);
}

watch([() => route.name, () => route.query.bot], restore, { immediate: true });
onBeforeUnmount(reset);
</script>

<template>
  <Card title="发送私聊消息">
    <div class="grid gap-4 md:grid-cols-2">
      <div class="min-w-0">
        <div class="mb-2 font-medium">发送机器人</div>
        <EntitySelect
          class="w-full"
          :value="current?.id"
          :disabled="locked"
          :options="bots.options"
          :loading="bots.selectionLoading || bots.listLoading"
          :has-more="bots.hasMore"
          placeholder="选择机器人"
          @select="selectBot"
          @search="bots.search"
          @load-more="bots.loadMore"
        />
        <p v-if="current" class="mt-2 text-sm text-muted-foreground">
          {{ current.username ? '@' + current.username + ' · ' : '' }}
          Telegram ID {{ current.telegram_id ?? '未同步' }}
        </p>
      </div>
      <div class="min-w-0">
        <div class="mb-2 font-medium">收件人</div>
        <EntitySelect
          :key="current?.id"
          class="w-full"
          allow-clear
          :disabled="!ready || locked"
          :has-more="recipients.hasMore"
          :loading="recipients.listLoading"
          :options="recipients.options"
          :value="recipients.selected?.value"
          placeholder="搜索姓名、@用户名或 Telegram ID"
          @search="recipients.search"
          @load-more="recipients.loadMore"
          @select="selectRecipient"
        />
        <p
          v-if="recipientFailure"
          class="mt-2 text-sm text-destructive"
          role="alert"
        >
          加载用户失败，请重新搜索或重试加载更多。
        </p>
        <p v-else class="mt-2 text-sm text-muted-foreground">
          仅列出可私聊的用户，请核对 Telegram ID。
        </p>
      </div>
    </div>
    <Alert
      v-if="bots.error"
      class="mt-4"
      type="error"
      show-icon
      :message="
        bots.error === 'invalid'
          ? '机器人不存在或链接无效，请重新选择。'
          : '加载机器人失败，请重试。'
      "
    >
      <template #action
        ><Button size="small" @click="restore">重新加载</Button></template
      >
    </Alert>
    <Alert
      v-else-if="current && !ready"
      class="mt-4"
      type="warning"
      show-icon
      message="请先启用机器人、配置令牌并等待轮询同步身份。"
    >
      <template #action
        ><Button size="small" @click="restore">刷新</Button></template
      >
    </Alert>
    <PrivateMessageEditor
      v-else-if="current && ready && recipients.selected"
      :key="`${current.id}-${recipients.selected.value}`"
      :bot="current"
      :recipient="recipients.selected"
      @locked="locked = $event"
      @refresh="history?.showLatest()"
    />
  </Card>
  <PrivateMessageHistory
    v-if="current && ready && recipients.selected"
    :key="`${current.id}-${recipients.selected.value}`"
    ref="history"
    :bot="current.id"
    :user="recipients.selected.value"
    :telegram-bot-id="String(current.telegram_id)"
  />
</template>
