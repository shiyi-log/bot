import type { RequestClientOptions } from '@vben/request';

import { useAppConfig } from '@vben/hooks';
import { preferences } from '@vben/preferences';
import {
  defaultResponseInterceptor,
  errorMessageResponseInterceptor,
  RequestClient,
} from '@vben/request';

import { message } from 'ant-design-vue';

const { apiURL } = useAppConfig(import.meta.env, import.meta.env.PROD);

// 同源请求由 Axios 读取对应的 Django CSRF Cookie。
const djangoSessionOptions = {
  withCredentials: true,
  xsrfCookieName: 'csrftoken',
  xsrfHeaderName: 'X-CSRFToken',
} satisfies RequestClientOptions;

export const requestClient = new RequestClient({
  ...djangoSessionOptions,
  baseURL: apiURL,
  responseReturn: 'body',
});

requestClient.addRequestInterceptor({
  fulfilled: (config) => {
    config.headers['Accept-Language'] = preferences.app.locale;
    return config;
  },
});

requestClient.addResponseInterceptor(
  defaultResponseInterceptor({
    codeField: 'code',
    dataField: (responseData) => responseData,
    successCode: () => true,
  }),
);

requestClient.addResponseInterceptor(
  errorMessageResponseInterceptor((msg: string, error) => {
    if (error?.config?.pageHandlesError === true) return;
    const responseData = error?.response?.data ?? {};
    message.error(
      responseData?.detail ||
        responseData?.error ||
        responseData?.message ||
        msg,
    );
  }),
);

export const baseRequestClient = new RequestClient({
  ...djangoSessionOptions,
  baseURL: apiURL,
});
