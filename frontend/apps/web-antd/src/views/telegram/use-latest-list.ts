import type { DrfPaginatedResponse } from '#/api/pagination';

import { reactive, shallowRef } from 'vue';

// Keep one request version per table, as in the robot list. An older request
// cannot change the displayed rows, total, or the newest request's spinner.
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
