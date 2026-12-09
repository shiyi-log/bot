export type PaginatedQuery = {
  page?: number;
  page_size?: number;
  search?: string;
};

export interface DrfPaginatedResponse<T> {
  count: number;
  next: null | string;
  previous: null | string;
  results: T[];
}
