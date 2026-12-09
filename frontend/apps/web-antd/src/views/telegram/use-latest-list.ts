import type { DrfPaginatedResponse } from '#/api/pagination';

import { reactive, shallowRef } from 'vue';

// 沿用机器人列表的做法，分别记录每个表格的请求序号。旧请求不能改动
// 表格数据、总数或最新请求的加载状态。
export function useLatestList<T>(
  query: (params: {
    page: number;
    page_size: number;
  }) => Promise<DrfPaginatedResponse<T>>,
  options: { onError?: (error: unknown) => void; retainOnError?: boolean } = {},
) {
  const items = shallowRef<T[]>([]);
  const loading = shallowRef(false);
  const pagination = reactive({ page: 1, pageSize: 20, total: 0 });
  let latestRequest = 0;

  function clear() {
    latestRequest += 1;
    items.value = [];
    pagination.total = 0;
    loading.value = false;
  }

  async function load() {
    const request = ++latestRequest;
    loading.value = true;
    try {
      const result = await query({
        page: pagination.page,
        page_size: pagination.pageSize,
      });
      if (request === latestRequest) {
        items.value = result.results;
        pagination.total = result.count;
      }
    } catch (error) {
      if (request === latestRequest) {
        if (!options.retainOnError) clear();
        options.onError?.(error);
      }
    } finally {
      if (request === latestRequest) loading.value = false;
    }
  }

  return { clear, items, load, loading, pagination };
}
