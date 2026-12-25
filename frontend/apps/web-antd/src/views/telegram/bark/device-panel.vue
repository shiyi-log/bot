<script lang="ts" setup>
import type { EntityOption } from '../use-entity-options';

import type { BarkRuntimeStatus } from '#/api/bark-device';
import type { DrfPaginatedResponse, PaginatedQuery } from '#/api/pagination';
import type { TelegramUser } from '#/api/telegram-directory';

import { onDeactivated, reactive, shallowRef } from 'vue';

import { Card } from 'ant-design-vue';

import {
  getDirectoryBotsApi,
  getTelegramUsersApi,
} from '#/api/telegram-directory';

import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';
import UserSettings from './user-settings.vue';

defineProps<{ runtime: BarkRuntimeStatus | null | undefined }>();

// 保留当前选项对应的目录行，通知参数和密钥编辑始终使用同一对本地 ID。
function useChoices<T extends { id: number }>(
  list: (params: PaginatedQuery) => Promise<DrfPaginatedResponse<T>>,
  label: (row: T) => string,
) {
  const rows = new Map<number, T>();
  const failed = shallowRef(false);
  const current = shallowRef<T>();
  let generation = 0;
  const choices = useEntityOptions({
    label,
    async list(params) {
      const request = ++generation;
      failed.value = false;
      if (params.page === 1) rows.clear();
      try {
        const response = await list(params);
        if (request === generation) {
          for (const row of response.results) rows.set(row.id, row);
        }
        return response;
      } catch (error) {
        if (request === generation) failed.value = true;
        throw error;
      }
    },
  });
  return reactive({
    ...choices,
    current,
    failed,
    choose(option?: EntityOption) {
      current.value = option && rows.get(option.value);
      choices.select(current.value ? option : undefined);
    },
    reset() {
      generation++;
      rows.clear();
      current.value = undefined;
      failed.value = false;
      choices.reset();
    },
  });
}

const bots = useChoices(
  getDirectoryBotsApi,
  (bot) => `${bot.name} · #${bot.id}`,
);
const users = useChoices<TelegramUser>(
  async (params) => {
    const bot = bots.current?.id;
    if (!bot) return { count: 0, next: null, previous: null, results: [] };
    const query = { ...params, bot, is_bot: false };
    const page = await getTelegramUsersApi(query);
    return {
      ...page,
      results: page.results.filter((row) => row.bot === bot && !row.is_bot),
    };
  },
  (user) =>
    [
      [user.first_name, user.last_name].filter(Boolean).join(' '),
      user.username && `@${user.username}`,
      String(user.telegram_id),
    ]
      .filter(Boolean)
      .join(' · '),
);

function changeBot(option?: EntityOption) {
  users.reset();
  bots.choose(option);
}

onDeactivated(() => {
  users.reset();
  bots.reset();
});
</script>

<template>
  <Card title="用户通知设置" class="mb-5">
    <div class="grid gap-4 sm:grid-cols-2">
      <div class="grid min-w-0 gap-2">
        <span class="font-medium">机器人</span>
        <EntitySelect
          allow-clear
          class="min-w-0 w-full"
          placeholder="选择机器人"
          :has-more="bots.hasMore"
          :loading="bots.listLoading"
          :options="bots.options"
          :value="bots.current?.id"
          @load-more="bots.loadMore"
          @search="bots.search"
          @select="changeBot"
        />
        <p v-if="bots.failed" role="alert" class="text-sm text-destructive">
          机器人列表加载失败，请重新搜索。
        </p>
      </div>
      <div class="grid min-w-0 gap-2">
        <span class="font-medium">用户</span>
        <EntitySelect
          :key="bots.current?.id"
          allow-clear
          class="min-w-0 w-full"
          placeholder="选择用户"
          :disabled="!bots.current"
          :has-more="users.hasMore"
          :loading="users.listLoading"
          :options="users.options"
          :value="users.current?.id"
          @load-more="users.loadMore"
          @search="users.search"
          @select="users.choose"
        />
        <p v-if="users.failed" role="alert" class="text-sm text-destructive">
          用户列表加载失败，请重新搜索。
        </p>
      </div>
    </div>
    <UserSettings
      v-if="users.current && bots.current?.id === users.current.bot"
      :key="`${users.current.bot}:${users.current.id}`"
      :runtime="runtime"
      :user="users.current"
    />
    <p v-else class="mt-4 text-sm text-muted-foreground" aria-live="polite">
      {{
        bots.current
          ? '可按 Telegram ID、用户名或姓名搜索用户。'
          : '先选择机器人，再选择该机器人下的用户。'
      }}
    </p>
  </Card>
</template>
