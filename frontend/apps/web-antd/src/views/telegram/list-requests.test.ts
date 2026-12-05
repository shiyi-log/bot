import { describe, expect, it, vi } from 'vitest';

import { useEntityOptions } from './use-entity-options';
import { useLatestList } from './use-latest-list';

function page<T>(results: T[], count = results.length, next?: number) {
  return {
    count,
    next: next ? `?page=${next}` : null,
    previous: null,
    results,
  };
}

function bot(id: number) {
  return { id, name: `机器人 ${id}` };
}

describe('Telegram list requests', () => {
  it('lets only the latest request set rows, total and loading', async () => {
    const old = Promise.withResolvers<ReturnType<typeof page<string>>>();
    const next = Promise.withResolvers<ReturnType<typeof page<string>>>();
    const query = vi
      .fn()
      .mockReturnValueOnce(old.promise)
      .mockReturnValueOnce(next.promise);
    const list = useLatestList<string>(query);

    const firstLoad = list.load();
    list.pagination.page = 2;
    const secondLoad = list.load();
    old.resolve(page(['old'], 50));
    await firstLoad;

    expect(list.items.value).toEqual([]);
    expect(list.pagination.total).toBe(0);
    expect(list.loading.value).toBe(true);
    expect(query).toHaveBeenLastCalledWith({ page: 2, page_size: 20 });

    next.resolve(page(['new'], 31));
    await secondLoad;
    expect(list.items.value).toEqual(['new']);
    expect(list.pagination.total).toBe(31);
    expect(list.loading.value).toBe(false);
  });

  it('ignores out-of-order responses and invalidates pending rows on clear', async () => {
    const old = Promise.withResolvers<ReturnType<typeof page<string>>>();
    const delayed = Promise.withResolvers<ReturnType<typeof page<string>>>();
    const query = vi
      .fn()
      .mockReturnValueOnce(old.promise)
      .mockResolvedValueOnce(page(['new'], 31))
      .mockReturnValueOnce(delayed.promise);
    const list = useLatestList<string>(query);

    const firstLoad = list.load();
    await list.load();
    old.resolve(page(['old'], 50));
    await firstLoad;
    expect(list.items.value).toEqual(['new']);
    expect(list.pagination.total).toBe(31);

    const lastLoad = list.load();
    list.clear();
    delayed.resolve(page(['last'], 60));
    await lastLoad;
    expect(list.items.value).toEqual([]);
    expect(list.pagination.total).toBe(0);
    expect(list.loading.value).toBe(false);
  });
});

describe('Telegram entity options', () => {
  it('resolves the 101st bot by exact ID and retains it during option searches', async () => {
    const find = vi.fn().mockResolvedValue(bot(101));
    const list = vi.fn().mockResolvedValue(page([bot(1)], 101, 2));
    const options = useEntityOptions({
      find,
      label: (item: ReturnType<typeof bot>) => item.name,
      list,
    });

    await options.resolve('101', true);
    expect(find).toHaveBeenCalledWith(101);
    expect(list).not.toHaveBeenCalled();
    expect(options.selected.value).toEqual({ label: '机器人 101', value: 101 });

    await options.search('机器人 1');
    expect(options.options.value.map(({ value }) => value)).toEqual([101, 1]);
  });

  it('clears malformed and missing explicit targets without selecting the first bot', async () => {
    const find = vi.fn().mockResolvedValue(undefined);
    const list = vi.fn().mockResolvedValue(page([bot(1)]));
    const options = useEntityOptions({
      find,
      label: (item: ReturnType<typeof bot>) => item.name,
      list,
    });

    await options.resolve(undefined, true);
    expect(options.selected.value?.value).toBe(1);
    list.mockClear();

    for (const id of [
      '999',
      null,
      '0',
      '01',
      '1e2',
      ['1', '2'],
      '9007199254740992',
    ]) {
      await options.resolve(id, true);
      expect(options.selected.value).toBeUndefined();
      expect(options.error.value).toBe('invalid');
    }
    expect(find).toHaveBeenCalledExactlyOnceWith(999);
    expect(list).not.toHaveBeenCalled();
  });

  it('keeps a newer route target when an older exact lookup resolves', async () => {
    const old = Promise.withResolvers<ReturnType<typeof bot>>();
    const find = vi
      .fn()
      .mockReturnValueOnce(old.promise)
      .mockResolvedValueOnce(bot(2));
    const options = useEntityOptions({
      find,
      label: (item: ReturnType<typeof bot>) => item.name,
      list: vi.fn(),
    });

    const previous = options.resolve('1');
    await options.resolve('2');
    old.resolve(bot(1));
    await previous;
    expect(options.selected.value?.value).toBe(2);
    expect(options.selectionLoading.value).toBe(false);
  });

  it('distinguishes a missing route target from a failed lookup', async () => {
    const find = vi
      .fn()
      .mockRejectedValueOnce({ status: 404 })
      .mockRejectedValueOnce({ status: 503 });
    const options = useEntityOptions({
      find,
      label: (item: ReturnType<typeof bot>) => item.name,
      list: vi.fn(),
    });

    await options.resolve('101');
    expect(options.error.value).toBe('invalid');
    expect(options.selected.value).toBeUndefined();

    await options.resolve('102');
    expect(options.error.value).toBe('unavailable');
    expect(options.selected.value).toBeUndefined();
  });

  it('ignores stale search pages and appends more results for the active search', async () => {
    const stale =
      Promise.withResolvers<ReturnType<typeof page<ReturnType<typeof bot>>>>();
    const list = vi
      .fn()
      .mockReturnValueOnce(stale.promise)
      .mockResolvedValueOnce(page([bot(101)], 2, 2))
      .mockResolvedValueOnce(page([bot(110)], 2));
    const options = useEntityOptions({
      label: (item: ReturnType<typeof bot>) => item.name,
      list,
    });

    const staleSearch = options.search('old');
    await options.search('10');
    await options.loadMore();
    stale.resolve(page([bot(1)], 50, 2));
    await staleSearch;

    expect(list).toHaveBeenLastCalledWith({
      page: 2,
      page_size: 20,
      search: '10',
    });
    expect(options.options.value.map(({ value }) => value)).toEqual([101, 110]);
    expect(options.hasMore.value).toBe(false);
    expect(options.listLoading.value).toBe(false);
  });
});
