<script lang="ts" setup>
import { computed } from 'vue';

import { useAntdDesignTokens } from '@vben/hooks';
import { preferences, usePreferences } from '@vben/preferences';

import { App, ConfigProvider, theme } from 'ant-design-vue';

import { antdLocale } from '#/locales';

defineOptions({ name: 'App' });

const { isDark } = usePreferences();
const { tokens } = useAntdDesignTokens();

const tokenTheme = computed(() => {
  const algorithm = isDark.value
    ? [theme.darkAlgorithm]
    : [theme.defaultAlgorithm];

  // antd 紧凑模式算法
  if (preferences.app.compact) {
    algorithm.push(theme.compactAlgorithm);
  }

  return {
    algorithm,
    token: {
      ...tokens,
      borderRadius: 8,
      colorBorder: isDark.value ? '#59665b' : '#899787',
      colorError: isDark.value ? '#ffaba0' : '#a62e25',
      colorInfo: isDark.value ? '#a9c7ea' : '#325d88',
      colorLink: isDark.value ? '#daed94' : '#405b21',
      colorPrimary: isDark.value ? '#daed94' : '#405b21',
      colorSuccess: isDark.value ? '#a7d1ab' : '#36663c',
      colorTextLightSolid: isDark.value ? '#232c15' : '#ffffff',
      colorTextPlaceholder: isDark.value ? '#a7b3a7' : '#505e51',
      colorTextSecondary: isDark.value ? '#a7b3a7' : '#505e51',
      colorWarning: isDark.value ? '#e7c283' : '#765323',
      controlHeight: 38,
      fontFamily: `Geist, 'PingFang SC', 'Microsoft YaHei', system-ui, sans-serif`,
    },
  };
});
</script>

<template>
  <ConfigProvider :locale="antdLocale" :theme="tokenTheme">
    <App>
      <RouterView />
    </App>
  </ConfigProvider>
</template>
