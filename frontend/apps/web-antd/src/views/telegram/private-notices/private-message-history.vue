<script setup lang="ts">
import type { TableColumnsType, TablePaginationConfig } from 'ant-design-vue';

import type { PrivateMessage } from '#/api/private-message';

import { onBeforeUnmount, shallowRef, watch } from 'vue';

import {
  Alert,
  Button,
  Card,
  Empty,
  message,
  Popconfirm,
  Table,
  Tag,
} from 'ant-design-vue';
import dayjs from 'dayjs';

import { botApiErrorMessage } from '#/api/bot-api-error';
import {
  cancelPrivateMessageApi,
  getPrivateMessageHistoryApi,
} from '#/api/private-message';

import { useBotListAutoRefresh } from '../bots/use-bot-list-auto-refresh';
import { useLatestList } from '../use-latest-list';

const props = defineProps<{
  bot: number;
  telegramBotId: string;
  user: number;
}>();
const columns: TableColumnsType<PrivateMessage> = [
  { title: '消息正文', key: 'content' },
  { title: '提交时间', key: 'created', width: 182 },
  { title: '状态', key: 'status', width: 112 },
  { title: '操作', key: 'action', width: 100 },
];
const cancelling = shallowRef('');
const warning = shallowRef('');
let revision = 0;

function matches(row: PrivateMessage) {
  return (
    row.bot === props.bot &&
    row.user === props.user &&
    row.telegram_bot_id === props.telegramBotId &&
    row.total === 1 &&
    typeof row.text === 'string' &&
    typeof row.request_id === 'string' &&
    /^[\w-]+$/u.test(row.request_id)
  );
}

const {
  cancelRefresh,
  clear,
  failure,
  items,
  load,
  loading,
  pagination,
  refresh,
} = useLatestList<PrivateMessage>(async (params, signal) => {
  const page = await getPrivateMessageHistoryApi(
    { ...params, bot: props.bot, user: props.user },
    signal,
  );
  // 拒绝整页不匹配的结果，防止旧服务忽略用户筛选后展示他人的私聊。
  if (!page.results.every(matches)) throw new Error();
  return page;
});

async function cancel(row: PrivateMessage) {
  if (
    cancelling.value ||
    loading.value ||
    !matches(row) ||
    !items.value.some(
      (item) =>
        item.request_id === row.request_id &&
        item.pending === 1 &&
        !item.cancelled_at,
    )
  )
    return;
  const current = revision;
  cancelling.value = row.request_id;
  warning.value = '';
  try {
    const result = await cancelPrivateMessageApi(row);
    if (current !== revision) return;
    if (!matches(result) || result.request_id !== row.request_id)
      throw new Error();
    if (result.cancelled === 1) message.success('已取消发送。');
    else warning.value = '消息已离开待发送队列，请核对最新状态。';
  } catch (error) {
    if (current === revision)
      warning.value = botApiErrorMessage(
        error,
        '无法确认取消结果，请核对最新记录。',
      );
  } finally {
    if (current === revision) {
      cancelling.value = '';
      await load();
    }
  }
}

function showLatest() {
  pagination.page = 1;
  warning.value = '';
  return load();
}

function changePage(next: TablePaginationConfig) {
  pagination.page = next.current ?? 1;
  pagination.pageSize = next.pageSize ?? 20;
  load();
}

useBotListAutoRefresh(async () => {
  if (
    !cancelling.value &&
    items.value.some((row) => row.pending || row.sending)
  )
    await refresh();
}, cancelRefresh);

watch(
  [() => props.bot, () => props.user, () => props.telegramBotId],
  () => {
    revision++;
    cancelling.value = '';
    clear();
    showLatest();
  },
  { immediate: true },
);
onBeforeUnmount(() => {
  revision++;
  clear();
});
defineExpose({ showLatest });
</script>

<template>
  <Card class="mt-5">
    <template #title>
      <div class="management-toolbar">
        <h2 class="text-base font-semibold">发送记录</h2>
        <Button :loading="loading" @click="load">刷新记录</Button>
      </div>
    </template>
    <Alert
      v-if="warning"
      class="mb-3"
      type="warning"
      :message="warning"
      show-icon
    />
    <Alert
      v-if="failure"
      type="error"
      message="无法获取发送记录，请刷新记录。"
      show-icon
    />
    <Table
      v-else
      :columns="columns"
      :data-source="items"
      :loading="loading"
      :pagination="{
        current: pagination.page,
        pageSize: pagination.pageSize,
        total: pagination.total,
        showSizeChanger: true,
        hideOnSinglePage: true,
      }"
      :scroll="{ x: 640 }"
      row-key="request_id"
      @change="changePage"
    >
      <template #bodyCell="{ column, record }">
        <template v-if="column.key === 'content'">
          <details v-if="Array.from(record.text).length > 48">
            <summary class="cursor-pointer">
              {{ Array.from(record.text).slice(0, 48).join('') }}…
            </summary>
            <div class="mt-2 whitespace-pre-wrap">{{ record.text }}</div>
          </details>
          <div v-else class="whitespace-pre-wrap">{{ record.text }}</div>
        </template>
        <time
          v-else-if="column.key === 'created'"
          :datetime="record.created_at"
        >
          {{ dayjs(record.created_at).format('YYYY-MM-DD HH:mm:ss') }}
        </time>
        <template v-else-if="column.key === 'status'">
          <Tag v-if="record.sent" color="success">已发送</Tag>
          <Tag v-else-if="record.failed" color="error">发送失败</Tag>
          <Tag v-else-if="record.unknown" color="warning">结果未知</Tag>
          <Tag v-else-if="record.cancelled">已取消</Tag>
          <Tag v-else-if="record.sending" color="processing">发送中</Tag>
          <Tag
            v-else-if="
              record.retry_at && dayjs(record.retry_at).isAfter(dayjs())
            "
            color="orange"
          >
            等待重试
          </Tag>
          <Tag v-else-if="record.pending" color="processing">排队中</Tag>
          <Tag v-else>状态待核对</Tag>
        </template>
        <template v-else-if="column.key === 'action'">
          <Popconfirm
            v-if="record.pending === 1 && !record.cancelled_at"
            title="取消这条待发送消息？已经开始发送的消息无法撤回。"
            ok-text="确认取消"
            cancel-text="返回"
            @confirm="cancel(record as PrivateMessage)"
          >
            <Button
              danger
              type="link"
              size="small"
              :disabled="!!cancelling || loading"
              :loading="cancelling === record.request_id"
            >
              取消发送
            </Button>
          </Popconfirm>
          <span v-else>—</span>
        </template>
      </template>
      <template #emptyText>
        <Empty description="暂无发给该用户的消息" />
      </template>
    </Table>
    <p class="mt-4 text-sm text-muted-foreground">
      发送期间每 10 秒自动刷新。已发送表示 Telegram
      已受理，结果未知的消息不会自动重发。
    </p>
  </Card>
</template>

<style scoped>
details,
.whitespace-pre-wrap {
  overflow-wrap: anywhere;
}
</style>
