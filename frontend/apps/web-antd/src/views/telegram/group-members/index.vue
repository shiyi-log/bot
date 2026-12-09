<script lang="ts" setup>
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import type { EntityOption, EntitySelectionError } from '../use-entity-options';

import type { TelegramGroupMember } from '#/api/telegram-directory';

import { computed, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { Alert, Button, Card, Input, Table } from 'ant-design-vue';
import dayjs from 'dayjs';

import { getTelegramBotApi, getTelegramBotsApi } from '#/api/telegram-bots';
import {
  getTelegramGroupApi,
  getTelegramGroupMembersApi,
  getTelegramGroupsApi,
} from '#/api/telegram-directory';

import ManagementPage from '../components/management-page.vue';
import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';
import { useLatestList } from '../use-latest-list';

const route = useRoute();
const router = useRouter();
const keyword = ref('');
const {
  error: botError,
  hasMore: moreBots,
  listLoading: botListLoading,
  loadMore: loadMoreBots,
  options: bots,
  resolve: resolveBot,
  search: searchBots,
  select: selectBot,
  selected: selectedBot,
  selectionLoading: resolvingBot,
} = useEntityOptions({
  find: getTelegramBotApi,
  label: (bot) => bot.name,
  list: getTelegramBotsApi,
});
const {
  error: groupError,
  hasMore: moreGroups,
  listLoading: groupListLoading,
  loadMore: loadMoreGroups,
  options: groups,
  resolve: resolveGroup,
  search: searchGroups,
  select: selectGroup,
  selected: selectedGroup,
  selectionLoading: resolvingGroup,
} = useEntityOptions({
  find: getTelegramGroupApi,
  label: (group) => group.title || String(group.telegram_id),
  list: async (query) => {
    const page = await getTelegramGroupsApi(query);
    return {
      ...page,
      results: page.results.filter((group) => group.group_type !== 'channel'),
    };
  },
});
const { clear, items, load, loading, pagination } = useLatestList((params) =>
  getTelegramGroupMembersApi({
    ...params,
    bot: selectedBot.value?.value,
    group: selectedGroup.value?.value,
    search: keyword.value.trim(),
  }),
);
const resolvingFilters = computed(
  () => resolvingBot.value || resolvingGroup.value,
);
const filterError = computed(() =>
  [
    describeFilterError(botError.value, '机器人'),
    describeFilterError(groupError.value, '群组'),
  ]
    .filter(Boolean)
    .join(' '),
);

const columns: TableColumnsType<TelegramGroupMember> = [
  {
    title: '机器人',
    dataIndex: 'bot_name',
    key: 'bot_name',
    fixed: 'left',
    width: 180,
  },
  { title: '群组', dataIndex: 'group_title', key: 'group_title', width: 220 },
  {
    title: '群组 ID',
    dataIndex: 'group_telegram_id',
    key: 'group_telegram_id',
    width: 190,
  },
  {
    title: '用户 ID',
    dataIndex: 'telegram_user_id',
    key: 'telegram_user_id',
    width: 180,
  },
  { title: '用户名', dataIndex: 'username', key: 'username', width: 180 },
  { title: '姓名', key: 'name', width: 180 },
  {
    title: '发言数',
    dataIndex: 'message_count',
    key: 'message_count',
    width: 100,
  },
  {
    title: '首次发言',
    dataIndex: 'first_spoke_at',
    key: 'first_spoke_at',
    width: 180,
  },
  {
    title: '最后发言',
    dataIndex: 'last_spoke_at',
    key: 'last_spoke_at',
    width: 180,
  },
];

function formatDate(value: string) {
  return dayjs(value).format('YYYY-MM-DD HH:mm:ss');
}

function describeFilterError(
  error: EntitySelectionError | undefined,
  entity: string,
) {
  if (!error) return '';
  return error === 'invalid'
    ? `链接指定的${entity}不存在或 ID 无效，请重新选择或重置。`
    : `无法验证${entity}，请刷新或重置。`;
}

function loadData() {
  if (!filterError.value && !resolvingFilters.value) return load();
  clear();
}

let routeRequest = 0;
async function restoreFilters() {
  const request = ++routeRequest;
  clear();
  pagination.page = 1;
  if (route.name !== 'TelegramGroupMembers') {
    selectBot(undefined);
    selectGroup(undefined);
    return;
  }
  await Promise.all([
    resolveBot(route.query.bot),
    resolveGroup(route.query.group),
  ]);
  if (request === routeRequest) await loadData();
}

function changeFilter(key: 'bot' | 'group', option: EntityOption | undefined) {
  const id = option ? String(option.value) : undefined;
  if (route.query[key] === id) return restoreFilters();
  return router.replace({
    path: route.path,
    query: { ...route.query, [key]: id },
  });
}

function search() {
  pagination.page = 1;
  loadData();
}

function resetFilters() {
  keyword.value = '';
  if (route.query.bot === undefined && route.query.group === undefined)
    return search();
  return router.replace({
    path: route.path,
    query: { ...route.query, bot: undefined, group: undefined },
  });
}

function handleTableChange(next: TablePaginationConfig) {
  pagination.page = next.current || 1;
  pagination.pageSize = next.pageSize || 20;
  loadData();
}

watch(
  [() => route.name, () => route.query.bot, () => route.query.group],
  restoreFilters,
  { immediate: true },
);
</script>

<template>
  <ManagementPage
    description="成员首次在群组发言后进入列表，资料随下一次发言更新。"
    title="群组成员"
  >
    <Alert
      v-if="filterError"
      class="mb-4"
      :message="filterError"
      show-icon
      type="warning"
    />
    <Card>
      <template #title>
        <div class="member-toolbar">
          <h2 class="text-base font-semibold">发言成员</h2>
          <div class="management-toolbar-actions member-filters">
            <EntitySelect
              allow-clear
              :has-more="moreBots"
              :loading="botListLoading || resolvingBot"
              :options="bots"
              :value="selectedBot?.value"
              placeholder="筛选机器人"
              class="member-select"
              @load-more="loadMoreBots"
              @search="searchBots"
              @select="(option) => changeFilter('bot', option)"
            />
            <EntitySelect
              allow-clear
              :has-more="moreGroups"
              :loading="groupListLoading || resolvingGroup"
              :options="groups"
              :value="selectedGroup?.value"
              placeholder="筛选群组"
              class="member-select"
              @load-more="loadMoreGroups"
              @search="searchGroups"
              @select="(option) => changeFilter('group', option)"
            />
            <Input.Search
              v-model:value="keyword"
              allow-clear
              enter-button="搜索"
              placeholder="搜索群组、用户 ID、用户名或姓名"
              aria-label="搜索群组成员"
              class="management-search"
              @search="search"
            />
            <Button @click="resetFilters">重置</Button>
            <Button @click="filterError ? restoreFilters() : loadData()">
              刷新
            </Button>
          </div>
        </div>
      </template>
      <Table
        :columns="columns"
        :data-source="items"
        :loading="loading || resolvingFilters"
        :locale="{
          emptyText:
            keyword.trim() || selectedBot || selectedGroup
              ? '未找到符合条件的成员'
              : '暂无发言成员',
        }"
        :pagination="{
          current: pagination.page,
          pageSize: pagination.pageSize,
          total: pagination.total,
          showSizeChanger: true,
          showTotal: (total: number) => `共 ${total} 条`,
        }"
        row-key="id"
        :scroll="{ x: 1350 }"
        sticky
        @change="handleTableChange"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'bot_name'">
            {{ record.bot_name }}
          </template>
          <template v-else-if="column.key === 'group_title'">
            {{ record.group_title || record.group_telegram_id }}
          </template>
          <template v-else-if="column.key === 'username'">
            {{ record.username ? `@${record.username}` : '-' }}
          </template>
          <template v-else-if="column.key === 'name'">
            {{
              [record.first_name, record.last_name].filter(Boolean).join(' ') ||
              '-'
            }}
          </template>
          <template
            v-else-if="
              column.key === 'first_spoke_at' || column.key === 'last_spoke_at'
            "
          >
            {{ formatDate(record[column.key]) }}
          </template>
        </template>
      </Table>
    </Card>
  </ManagementPage>
</template>

<style scoped>
.member-toolbar {
  display: grid;
  gap: 0.875rem;
}

.member-filters .member-select {
  width: min(13rem, 100%);
  max-width: 100%;
}
</style>
