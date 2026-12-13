import type { EntityOption, EntitySelectionError } from './use-entity-options';

import type { DrfPaginatedResponse } from '#/api/pagination';
import type {
  TelegramDirectoryEntry,
  TelegramMemberListQuery,
} from '#/api/telegram-directory';

import { computed, reactive, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { BotApiError } from '#/api/bot-api-error';
import { getTelegramBotApi, getTelegramBotsApi } from '#/api/telegram-bots';
import {
  getTelegramGroupApi,
  getTelegramGroupsApi,
} from '#/api/telegram-directory';

import { useEntityOptions } from './use-entity-options';
import { useLatestList } from './use-latest-list';

export type DirectoryRoute =
  | 'TelegramGroupMembers'
  | 'TelegramGroups'
  | 'TelegramUsers';

export type DirectoryQuery<T> = (
  params: TelegramMemberListQuery,
) => Promise<DrfPaginatedResponse<T>>;

function filterMessage(
  error: EntitySelectionError | undefined,
  entity: string,
) {
  if (!error) return '';
  return error === 'invalid'
    ? `链接指定的${entity}不存在或 ID 无效，请重新选择。`
    : `无法验证${entity}，请刷新重试。`;
}

export function useDirectoryList<T extends TelegramDirectoryEntry>(
  routeName: DirectoryRoute,
  query: DirectoryQuery<T>,
) {
  const route = useRoute();
  const router = useRouter();
  const withGroups = routeName === 'TelegramGroupMembers';
  const keyword = shallowRef('');
  const appliedKeyword = shallowRef('');
  const bots = reactive(
    useEntityOptions({
      find: getTelegramBotApi,
      label: (bot) => `${bot.name} · #${bot.id}`,
      list: getTelegramBotsApi,
    }),
  );
  const botId = computed(() => bots.selected?.value);
  const groups = reactive(
    useEntityOptions({
      find: async (id) => {
        const bot = botId.value;
        if (!bot) return;
        const group = await getTelegramGroupApi(id, bot);
        return group.bot === bot && group.group_type !== 'channel'
          ? group
          : undefined;
      },
      label: (group) => group.title || String(group.telegram_id),
      list: async (params) => {
        const bot = botId.value;
        if (!bot) return { count: 0, next: null, previous: null, results: [] };
        const result = await getTelegramGroupsApi({ ...params, bot });
        return {
          ...result,
          results: result.results.filter(
            (item) => item.bot === bot && item.group_type !== 'channel',
          ),
        };
      },
    }),
  );
  const filterError = computed(
    () =>
      filterMessage(bots.error, '机器人') ||
      filterMessage(groups.error, '群组'),
  );
  const resolving = computed(
    () => bots.selectionLoading || groups.selectionLoading,
  );
  const { clear, failure, items, load, loading, pagination } = useLatestList(
    async (params) => {
      const bot = botId.value;
      if (!bot) throw new Error('尚未选择机器人');
      const result = await query({
        ...params,
        bot,
        ...(groups.selected ? { group: groups.selected.value } : {}),
        search: appliedKeyword.value,
      });
      // 旧服务可能忽略筛选条件，禁止将不属于当前机器人的记录显示在表格中。
      if (result.results.some((row) => row.bot !== bot))
        throw new Error('机器人与目录数据不匹配');
      return result;
    },
    {
      isInvalidPage: (err) => err instanceof BotApiError && err.status === 404,
    },
  );

  function loadData() {
    if (botId.value && !filterError.value && !resolving.value) return load();
    clear();
  }

  let request = 0;
  async function restoreFilters() {
    const current = ++request;
    clear();
    groups.reset();
    pagination.page = 1;
    if (route.name !== routeName) {
      bots.select(undefined);
      return;
    }
    const bot = await bots.resolve(route.query.bot, true);
    if (!bot || request !== current) return;
    if (withGroups) await groups.resolve(route.query.group);
    if (request === current) await loadData();
  }

  function replaceFilters(bot?: number, group?: number) {
    const next = { bot: bot?.toString(), group: group?.toString() };
    if (next.bot === route.query.bot && next.group === route.query.group)
      return restoreFilters();
    return router.replace({
      path: route.path,
      query: { ...route.query, ...next },
    });
  }

  function changeBot(option: EntityOption | undefined) {
    if (option) return replaceFilters(option.value);
  }

  function changeGroup(option: EntityOption | undefined) {
    if (!botId.value || !withGroups) return;
    return replaceFilters(botId.value, option?.value);
  }

  function search() {
    appliedKeyword.value = keyword.value.trim();
    pagination.page = 1;
    return loadData();
  }

  function reset() {
    keyword.value = '';
    appliedKeyword.value = '';
    if (bots.error) return replaceFilters();
    if (withGroups && route.query.group !== undefined)
      return changeGroup(undefined);
    return search();
  }

  watch(
    [() => route.name, () => route.query.bot, () => route.query.group],
    restoreFilters,
    { immediate: true },
  );

  return {
    appliedKeyword,
    botId,
    bots,
    changeBot,
    changeGroup,
    failure,
    filterError,
    groups,
    items,
    keyword,
    loadData,
    loading,
    pagination,
    resolving,
    restoreFilters,
    reset,
    search,
    withGroups,
  };
}
