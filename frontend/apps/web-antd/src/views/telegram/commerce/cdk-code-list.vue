<script lang="ts" setup>
import type { CommerceCdkCode, CommerceCdkStatus } from '#/api/commerce-cdks';

import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';

import {
  Alert,
  Button,
  Empty,
  Input,
  message,
  Pagination,
  Popconfirm,
  Select,
  Spin,
  Table,
  Tag,
} from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import { COMMERCE_PAGE_SIZE } from '#/api/commerce';
import { getCommerceCdksApi, revokeCommerceCdkApi } from '#/api/commerce-cdks';
import { useAuthStore } from '#/store';

import { useLatestList } from '../use-latest-list';
import { formatCommerceTime } from './commerce-display';

const props = defineProps<{
  bot: number;
  productId?: number;
  requestId?: string;
  telegramBotId: null | string;
}>();
const emit = defineEmits<{
  checked: [count: number | undefined];
}>();
const auth = useAuthStore();
const viewer = auth.session?.user?.id;
const canRead = computed(
  () => auth.session?.user?.id === viewer && auth.can('commerce.orders.read'),
);
const canRevoke = computed(() => canRead.value && auth.can('commerce.orders'));
const kind = computed(() =>
  props.productId === undefined ? 'recharge' : 'product',
);
const label = computed(() => (kind.value === 'product' ? '商品码' : '充值码'));
const statusOptions = [
  { label: '未兑换', value: 'active', color: 'success' },
  { label: '已过期', value: 'expired', color: 'default' },
  { label: '已作废', value: 'revoked', color: 'error' },
  { label: '已兑换', value: 'redeemed', color: 'processing' },
] satisfies { color: string; label: string; value: CommerceCdkStatus }[];
const status = shallowRef<CommerceCdkStatus>();
const requestFilter = shallowRef('');
const queryError = shallowRef('');
const appliedRequest = shallowRef('');
const pending = shallowRef('');
const revokeError = shallowRef('');
let session = 0;

function matchesTarget(item: CommerceCdkCode) {
  return (
    item.bot === props.bot &&
    item.kind === kind.value &&
    (!props.requestId || item.telegram_bot_id === props.telegramBotId) &&
    item.product === (props.productId ?? null)
  );
}

function statusInfo(value: string) {
  return statusOptions.find((option) => option.value === value);
}

const { clear, failure, items, load, loading, pagination } = useLatestList(
  async (params, signal) => {
    const page = await getCommerceCdksApi(
      {
        ...params,
        bot: props.bot,
        kind: kind.value,
        product: props.productId,
        request_id: props.requestId || appliedRequest.value || undefined,
        status: status.value,
      },
      signal,
    );
    if (page.results.some((row) => !matchesTarget(row))) {
      throw new BotApiError(
        undefined,
        '兑换码与当前机器人或商品不一致，请刷新。',
      );
    }
    return page;
  },
  {
    isInvalidPage: (error) =>
      error instanceof BotApiError && error.status === 404,
  },
);
pagination.pageSize = COMMERCE_PAGE_SIZE;

async function refresh(): Promise<void> {
  if (!canRead.value) return;
  revokeError.value = '';
  await load();
}

function search() {
  clear();
  pagination.page = 1;
  const id = requestFilter.value.trim();
  // 不把误粘贴的兑换码放进 GET 查询串和访问日志。
  if (id && !/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/iu.test(id)) {
    queryError.value = '请输入完整的发码请求编号，不要输入兑换码。';
    return;
  }
  queryError.value = '';
  appliedRequest.value = id;
  return refresh();
}

function changePage(next: number) {
  pagination.page = next;
  return refresh();
}

function reset() {
  session++;
  pending.value = '';
  revokeError.value = '';
  requestFilter.value = '';
  status.value = undefined;
  void search();
}

watch(
  [
    () => props.bot,
    () => props.telegramBotId,
    () => props.productId,
    () => props.requestId,
    canRead,
    canRevoke,
  ],
  reset,
  { immediate: true },
);

// 只有按原请求号查询的完整结果才能用来判断发码是否落库。
watch(
  () =>
    props.requestId && canRead.value && !loading.value && !failure.value
      ? pagination.total
      : undefined,
  (count) => emit('checked', count),
  { immediate: true },
);
onBeforeUnmount(() => {
  session++;
  clear();
});

async function revoke(item: CommerceCdkCode) {
  if (
    !canRevoke.value ||
    loading.value ||
    pending.value ||
    !matchesTarget(item) ||
    item.status !== 'active' ||
    !items.value.some((row) => row.id === item.id && row.status === 'active')
  )
    return;
  const owner = session;
  pending.value = item.id;
  revokeError.value = '';
  try {
    const result = await revokeCommerceCdkApi(item.id, props.bot);
    if (owner !== session) return;
    if (
      !matchesTarget(result) ||
      result.id !== item.id ||
      result.status !== 'revoked'
    ) {
      throw new BotApiError(undefined, '作废结果与所选兑换码不一致。');
    }
    message.success('兑换码已作废');
  } catch (cause) {
    if (owner !== session) return;
    revokeError.value = botApiErrorMessage(
      cause,
      '未能确认作废结果，请核对最新状态。',
    );
  } finally {
    if (owner === session) {
      pending.value = '';
      await load();
    }
  }
}
</script>

<template>
  <div v-if="canRead">
    <div class="flex flex-wrap items-center gap-2">
      <template v-if="requestId">
        <span class="break-all">请求编号 {{ requestId }}</span>
      </template>
      <template v-else>
        <Select
          v-model:value="status"
          allow-clear
          :aria-label="label + '状态'"
          class="w-32"
          placeholder="全部状态"
          :options="statusOptions"
          @change="search"
        />
        <Input
          v-model:value="requestFilter"
          allow-clear
          aria-label="发码请求编号"
          class="max-w-xs"
          placeholder="输入发码请求编号"
          autocomplete="off"
          @press-enter="search"
        />
        <Button @click="search">查询</Button>
      </template>
      <Button :loading="loading" @click="queryError ? search() : refresh()"
        >刷新</Button
      >
    </div>
    <Alert
      v-if="revokeError"
      class="mt-3"
      show-icon
      type="warning"
      :message="revokeError"
    />
    <Alert
      v-if="queryError"
      class="mt-3"
      show-icon
      type="warning"
      :message="queryError"
    />
    <Alert
      v-else-if="failure"
      class="mt-3"
      show-icon
      type="error"
      :message="
        botApiErrorMessage(failure.cause, '兑换码加载失败，请刷新重试。')
      "
    />
    <Spin v-else-if="loading && !items.length" class="block py-8" />
    <Empty
      v-else-if="!items.length"
      :image="Empty.PRESENTED_IMAGE_SIMPLE"
      :description="
        requestId
          ? '暂未查到该批次，请稍后刷新核对。'
          : '暂无符合条件的' + label
      "
    />
    <Table
      v-else
      class="mt-3"
      :data-source="items"
      :loading="loading"
      :pagination="false"
      :scroll="{ x: 830 }"
      row-key="id"
    >
      <Table.Column key="code" title="兑换码 / 批次">
        <template #default="{ record }">
          <code>••••••{{ record.code_suffix }}</code>
          <div class="text-muted-foreground text-xs">
            批次 #{{ record.batch }}
          </div>
        </template>
      </Table.Column>
      <Table.Column key="target" :title="productId ? '商品' : '币种与金额'">
        <template #default="{ record }">
          <template v-if="productId">{{ record.product_name }}</template>
          <template v-else>{{ record.amount }} {{ record.currency }}</template>
          <div
            v-if="record.telegram_bot_id !== telegramBotId"
            class="text-destructive text-xs"
          >
            原机器人 ID {{ record.telegram_bot_id }}
          </div>
        </template>
      </Table.Column>
      <Table.Column key="status" title="状态">
        <template #default="{ record }">
          <Tag :color="statusInfo(record.status)?.color">
            {{ statusInfo(record.status)?.label ?? '未知状态' }}
          </Tag>
          <div
            v-if="record.redeemed_at || record.revoked_at"
            class="text-muted-foreground text-xs"
          >
            {{
              formatCommerceTime(
                record.redeemed_at || record.revoked_at,
                'YYYY-MM-DD HH:mm:ss',
              )
            }}
          </div>
        </template>
      </Table.Column>
      <Table.Column key="created" title="生成时间（北京）">
        <template #default="{ record }">{{
          formatCommerceTime(record.created_at, 'YYYY-MM-DD HH:mm:ss')
        }}</template>
      </Table.Column>
      <Table.Column key="expires" title="过期时间（北京）">
        <template #default="{ record }">
          {{
            record.expires_at
              ? formatCommerceTime(record.expires_at, 'YYYY-MM-DD HH:mm:ss')
              : '永不过期'
          }}
        </template>
      </Table.Column>
      <Table.Column v-if="canRevoke" key="action" title="操作" align="right">
        <template #default="{ record }">
          <Popconfirm
            v-if="record.status === 'active'"
            :title="
              '确认作废批次 #' +
              record.batch +
              ' 中尾号为 ' +
              record.code_suffix +
              ' 的兑换码？'
            "
            ok-text="确认作废"
            cancel-text="取消"
            :disabled="loading || !!pending"
            @confirm="revoke(record)"
          >
            <Button
              danger
              size="small"
              :disabled="loading || !!pending"
              :loading="pending === record.id"
            >
              作废
            </Button>
          </Popconfirm>
          <span v-else class="text-muted-foreground">—</span>
        </template>
      </Table.Column>
    </Table>
    <Pagination
      v-if="pagination.total > pagination.pageSize"
      class="flex flex-wrap justify-end pt-4"
      :current="pagination.page"
      :page-size="pagination.pageSize"
      :total="pagination.total"
      :disabled="loading"
      :show-size-changer="false"
      @change="changePage"
    />
  </div>
</template>
