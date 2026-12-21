<script lang="ts" setup generic="T extends TelegramDirectoryEntry">
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import type { DirectoryQuery, DirectoryRoute } from './use-directory-list';

import type { TelegramDirectoryEntry } from '#/api/telegram-directory';

import { Alert, Card, Table } from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';

import ListSearchToolbar from './components/list-search-toolbar.vue';
import EntitySelect from './entity-select.vue';
import { useDirectoryList } from './use-directory-list';

const props = defineProps<{
  columns: TableColumnsType<T>;
  label: string;
  placeholder: string;
  query: DirectoryQuery<T>;
  routeName: DirectoryRoute;
  title: string;
  width: number;
}>();

const {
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
} = useDirectoryList(props.routeName, props.query);

defineExpose({ reload: loadData });

function changePage(next: TablePaginationConfig) {
  pagination.page = next.current || 1;
  pagination.pageSize = next.pageSize || 20;
  loadData();
}
</script>

<template>
  <Card>
    <template #title>
      <div class="management-toolbar">
        <div class="management-toolbar-actions">
          <h2 class="text-base font-semibold">{{ title }}</h2>
          <EntitySelect
            :has-more="bots.hasMore"
            :loading="bots.listLoading || bots.selectionLoading"
            :options="bots.options"
            :value="botId"
            placeholder="选择机器人"
            class="directory-select"
            @load-more="bots.loadMore"
            @search="bots.search"
            @select="changeBot"
          />
          <EntitySelect
            v-if="withGroups"
            :key="botId"
            allow-clear
            :disabled="!botId || resolving"
            :has-more="groups.hasMore"
            :loading="groups.listLoading || groups.selectionLoading"
            :options="groups.options"
            :value="groups.selected?.value"
            placeholder="筛选群组"
            class="directory-select"
            @load-more="groups.loadMore"
            @search="groups.search"
            @select="changeGroup"
          />
        </div>
        <ListSearchToolbar
          v-model="keyword"
          :label="label"
          :placeholder="placeholder"
          @refresh="!botId || filterError ? restoreFilters() : loadData()"
          @reset="reset"
          @search="search"
        />
      </div>
    </template>
    <Alert v-if="filterError" :message="filterError" show-icon type="warning" />
    <Alert
      v-else-if="failure"
      :message="botApiErrorMessage(failure.cause, '加载失败，请刷新重试。')"
      show-icon
      type="error"
    />
    <Table
      v-else
      :columns="columns"
      :data-source="items"
      :loading="loading || resolving"
      :locale="{
        emptyText: !botId
          ? '选择机器人后查看记录'
          : appliedKeyword || groups.selected
            ? '未找到符合条件的记录'
            : '当前机器人暂无记录',
      }"
      :pagination="{
        current: pagination.page,
        pageSize: pagination.pageSize,
        total: pagination.total,
        showSizeChanger: true,
        showTotal: (total: number) => `共 ${total} 条`,
      }"
      row-key="id"
      :scroll="{ x: width }"
      sticky
      @change="changePage"
    >
      <template #bodyCell="cell">
        <slot v-bind="cell" :busy="loading || resolving"></slot>
      </template>
    </Table>
  </Card>
</template>

<style scoped>
.directory-select {
  width: min(13rem, 100%);
  max-width: 100%;
}
</style>
