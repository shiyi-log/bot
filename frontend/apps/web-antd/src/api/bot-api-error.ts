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
  validationFields: readonly string[] = [],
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
  } catch (error) {
    const response = isAxiosError<Record<string, unknown>>(error)
      ? error.response
      : undefined;
    const detail = response?.data?.detail;
    // 只向页面传递声明过的字段错误首条文案，不暴露请求配置和原始响应。
    if (!detail && response?.status === 400) {
      for (const field of validationFields) {
        const errors = response.data?.[field];
        if (Array.isArray(errors) && typeof errors[0] === 'string') {
          throw new BotApiError(response.status, errors[0]);
        }
      }
    }
    throw new BotApiError(
      response?.status,
      typeof detail === 'string' ? detail.trim() : '',
    );
  }
}
