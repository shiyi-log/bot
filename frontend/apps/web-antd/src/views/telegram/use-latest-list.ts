import type { DrfPaginatedResponse } from '#/api/pagination';

import { reactive, shallowRef } from 'vue';

// 行、总数和可选的跨页汇总共用一次版本判断，避免旧请求覆盖新筛选结果。
export function useLatestList<T, Summary = never>(
  query: (
    params: { page: number; page_size: number },
    signal?: AbortSignal,
  ) => Promise<DrfPaginatedResponse<T> & { summary?: Summary }>,
  options: {
    isInvalidPage?: (error: unknown) => boolean;
    onError?: (error: unknown) => void;
    reportRefreshErrors?: boolean;
    retainOnError?: boolean;
  } = {},
) {
  const failure = shallowRef<{ cause: unknown }>();
  const items = shallowRef<T[]>([]);
  const summary = shallowRef<Summary>();
  const loading = shallowRef(false);
  const pagination = reactive({ page: 1, pageSize: 20, total: 0 });
  let latestRequest = 0;
  let backgroundRefresh: AbortController | undefined;

  function cancelRefresh() {
    const pending = backgroundRefresh;
    backgroundRefresh = undefined;
    pending?.abort();
  }

  function clear() {
    cancelRefresh();
    latestRequest += 1;
    failure.value = undefined;
    items.value = [];
    summary.value = undefined;
    pagination.total = 0;
    loading.value = false;
  }

  async function requestPage(background?: AbortController): Promise<void> {
    const request = ++latestRequest;
    if (!background) loading.value = true;
    const params = {
      page: pagination.page,
      page_size: pagination.pageSize,
    };
    try {
      const result = await (background
        ? query(params, background.signal)
        : query(params));
      if (request === latestRequest && !background?.signal.aborted) {
        failure.value = undefined;
        items.value = result.results;
        summary.value = result.summary;
        pagination.total = result.count;
      }
    } catch (error) {
      if (
        request === latestRequest &&
        background &&
        !background.signal.aborted &&
        options.reportRefreshErrors
      ) {
        failure.value = { cause: error };
      }
      if (request === latestRequest && !background) {
        // 列表收缩后页码可能失效。沿用当前筛选，仅在前台回到第一页重查一次。
        if (params.page > 1 && options.isInvalidPage?.(error)) {
          pagination.page = 1;
          return requestPage();
        }
        if (!options.retainOnError) clear();
        failure.value = { cause: error };
        options.onError?.(error);
      }
    } finally {
      if (background && backgroundRefresh === background) {
        backgroundRefresh = undefined;
      }
      if (request === latestRequest && !background) loading.value = false;
    }
  }

  function load() {
    cancelRefresh();
    return requestPage();
  }

  async function refresh() {
    if (loading.value || backgroundRefresh) return;
    backgroundRefresh = new AbortController();
    await requestPage(backgroundRefresh);
  }

  return {
    cancelRefresh,
    clear,
    failure,
    items,
    load,
    loading,
    pagination,
    refresh,
    summary,
  };
}
