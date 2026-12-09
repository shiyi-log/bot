import type { RequestClientConfig } from '@vben/request';

import { isAxiosError } from '@vben/request';

import { requestClient } from './request';

export class BotApiError extends Error {
  constructor(
    public readonly status: number | undefined,
    public readonly detail: string,
  ) {
    super(detail);
    this.name = 'BotApiError';
  }
}

export function botApiErrorMessage(error: unknown, fallback: string): string {
  return error instanceof BotApiError && error.detail ? error.detail : fallback;
}

type PageRequestConfig = RequestClientConfig & { pageHandlesError?: boolean };

export async function requestBotApi<T>(
  url: string,
  config?: PageRequestConfig,
): Promise<T> {
  const requestConfig: PageRequestConfig = {
    pageHandlesError: true,
    ...config,
    responseReturn: 'raw',
    url,
  };
  try {
    // 通用 request() 在请求失败时只返回响应体。这里保留状态码供页面处理
    // 404 和 409，同时复用认证和请求拦截器。
    const response = await requestClient.instance.request<T>(requestConfig);
    return response.data;
  } catch (cause) {
    const response = isAxiosError<{ detail?: unknown }>(cause)
      ? cause.response
      : undefined;
    const detail = response?.data?.detail;
    throw new BotApiError(
      response?.status,
      typeof detail === 'string' ? detail.trim() : '',
    );
  }
}
