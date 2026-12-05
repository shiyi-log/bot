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
    // The shared request() unwraps failures to the body. Keep the status for
    // local 404/409 handling while using the same auth and request interceptors.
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
