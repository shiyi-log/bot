import type { DrfPaginatedResponse } from '#/api/pagination';

import { computed, shallowRef } from 'vue';

export interface EntityOption {
  label: string;
  value: number;
}

export type EntitySelectionError = 'invalid' | 'unavailable';

interface EntityOptionsQuery {
  page: number;
  page_size: number;
  search: string;
}

export function useEntityOptions<T extends { id: number }>({
  find,
  label,
  list,
}: {
  find?: (id: number) => Promise<T | undefined>;
  label: (item: T) => string | undefined;
  list: (params: EntityOptionsQuery) => Promise<DrfPaginatedResponse<T>>;
}) {
  const results = shallowRef<EntityOption[]>([]);
  const selected = shallowRef<EntityOption>();
  const error = shallowRef<EntitySelectionError>();
  const listLoading = shallowRef(false);
  const selectionLoading = shallowRef(false);
  const hasMore = shallowRef(false);
  let listRequest = 0;
  let selectionRequest = 0;
  let loaded = false;
  let page = 0;
  let keyword = '';

  const options = computed(() => {
    const current = selected.value;
    return current &&
      !results.value.some((item) => item.value === current.value)
      ? [current, ...results.value]
      : results.value;
  });

  function toOption(item: T): EntityOption | undefined {
    const optionLabel = label(item);
    return optionLabel ? { label: optionLabel, value: item.id } : undefined;
  }

  async function loadPage(nextPage: number) {
    const request = ++listRequest;
    listLoading.value = true;
    try {
      const response = await list({
        page: nextPage,
        page_size: 20,
        search: keyword,
      });
      if (request === listRequest) {
        const combined = new Map(
          results.value.map((option) => [option.value, option]),
        );
        for (const item of response.results) {
          const option = toOption(item);
          if (option) combined.set(option.value, option);
        }
        results.value = [...combined.values()];
        hasMore.value = Boolean(response.next);
        page = nextPage;
        loaded = true;
      }
    } catch {
      // Keep prior pages available so a failed next page can be retried.
    } finally {
      if (request === listRequest) listLoading.value = false;
    }
  }

  function search(value: string) {
    const nextKeyword = value.trim();
    if (nextKeyword === keyword && (loaded || listLoading.value)) return;
    keyword = nextKeyword;
    results.value = [];
    hasMore.value = false;
    loaded = false;
    page = 0;
    return loadPage(1);
  }

  function loadMore() {
    if (!listLoading.value && hasMore.value) return loadPage(page + 1);
  }

  function select(option: EntityOption | undefined) {
    selectionRequest += 1;
    selected.value = option;
    selectionLoading.value = false;
    error.value = undefined;
  }

  function reset() {
    // 上级筛选已变更，旧分页、关键词和进行中的请求不再属于当前选项集。
    select(undefined);
    listRequest += 1;
    listLoading.value = false;
    keyword = '';
    results.value = [];
    hasMore.value = false;
    loaded = false;
    page = 0;
  }

  async function resolve(rawId: unknown, defaultToFirst = false) {
    select(undefined);
    const request = selectionRequest;
    const id =
      typeof rawId === 'string' && /^[1-9]\d*$/.test(rawId)
        ? Number(rawId)
        : undefined;
    if (
      rawId !== undefined &&
      (id === undefined || !Number.isSafeInteger(id))
    ) {
      error.value = 'invalid';
      return;
    }
    if (id === undefined && !defaultToFirst) return;

    selectionLoading.value = true;
    try {
      let item: T | undefined;
      if (id === undefined) {
        const response = await list({ page: 1, page_size: 1, search: '' });
        item = response.results[0];
      } else {
        item = await find?.(id);
      }
      if (request === selectionRequest) {
        const matched =
          item && (id === undefined || item.id === id) ? item : undefined;
        selected.value = matched ? toOption(matched) : undefined;
        if (id !== undefined && !selected.value) error.value = 'invalid';
        if (selected.value) return matched;
      }
    } catch (error_) {
      if (request === selectionRequest) {
        error.value =
          typeof error_ === 'object' &&
          error_ &&
          'status' in error_ &&
          error_.status === 404
            ? 'invalid'
            : 'unavailable';
      }
    } finally {
      if (request === selectionRequest) selectionLoading.value = false;
    }
  }

  return {
    error,
    hasMore,
    listLoading,
    loadMore,
    options,
    reset,
    resolve,
    search,
    select,
    selected,
    selectionLoading,
  };
}
