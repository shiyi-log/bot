<script lang="ts" setup>
import { computed, useId } from 'vue';

import { usePreferences } from '@vben/preferences';

import { ConfigProvider } from 'ant-design-vue';

defineProps<{
  description?: string;
  title: string;
}>();

const headingId = useId();
const { isDark } = usePreferences();
const palette = computed(() =>
  isDark.value
    ? {
        canvas: '#151b22',
        content: '#edf3f7',
        divider: '#394951',
        link: '#8fdace',
        secondary: '#aebfc8',
        surface: '#1d2830',
      }
    : {
        canvas: '#eff4f5',
        content: '#142831',
        divider: '#c9d7d9',
        link: '#08665e',
        secondary: '#415b64',
        surface: '#ffffff',
      },
);

const fontFamily = `system-ui, -apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei', sans-serif`;
const controlTheme = computed(() => ({
  token: {
    borderRadius: 10,
    colorBgContainer: palette.value.surface,
    colorBorder: palette.value.divider,
    colorError: isDark.value ? '#ffb4b0' : '#a12536',
    colorInfo: palette.value.link,
    colorLink: palette.value.link,
    colorPrimary: isDark.value ? palette.value.link : '#08675f',
    colorSuccess: isDark.value ? '#ade0ba' : '#246238',
    colorText: palette.value.content,
    colorTextLightSolid: isDark.value ? '#102c2a' : '#ffffff',
    colorTextPlaceholder: palette.value.secondary,
    colorTextSecondary: palette.value.secondary,
    colorWarning: isDark.value ? '#f4cf91' : '#795006',
    controlHeight: 36,
    fontFamily,
  },
}));

const pageStyle = computed(() => ({
  '--management-canvas': palette.value.canvas,
  '--management-content': palette.value.content,
  '--management-divider': palette.value.divider,
  '--management-focus': palette.value.link,
  '--management-secondary': palette.value.secondary,
  '--management-surface': palette.value.surface,
  fontFamily,
}));
</script>

<template>
  <section
    :aria-labelledby="headingId"
    :style="pageStyle"
    class="management-page"
  >
    <ConfigProvider :theme="controlTheme">
      <div class="management-content">
        <header class="management-heading">
          <h1 :id="headingId" class="management-title">{{ title }}</h1>
          <div
            v-if="description || $slots.description"
            class="management-intro"
          >
            <slot name="description">
              <p>{{ description }}</p>
            </slot>
          </div>
        </header>
        <slot></slot>
      </div>
    </ConfigProvider>
  </section>
</template>

<style scoped>
.management-page {
  min-height: 100%;
  padding: clamp(1rem, 3vw, 2.5rem);
  color: var(--management-content);
  background: var(--management-canvas);
}

.management-content {
  width: 100%;
  max-width: 100rem;
  min-width: 0;
  margin-inline: auto;
  container-type: inline-size;
}

.management-heading {
  display: grid;
  gap: 0.45rem;
  margin-block-end: clamp(1.25rem, 2.5vw, 2rem);
}

.management-title {
  font-size: clamp(1.75rem, 3vw, 2.5rem);
  font-weight: 700;
  line-height: 1.18;
  letter-spacing: -0.035em;
  overflow-wrap: anywhere;
}

.management-intro {
  max-width: 68ch;
  color: var(--management-secondary);
  font-size: 0.9375rem;
  line-height: 1.65;
  overflow-wrap: anywhere;
}

.management-intro :deep(p) {
  margin: 0;
  color: inherit;
}

.management-page :deep(.ant-card) {
  min-width: 0;
  background: var(--management-surface);
  border-color: var(--management-divider);
  border-radius: 1rem;
}

.management-page :deep(.ant-card-head) {
  border-color: var(--management-divider);
}

.management-page :deep(.ant-card-head-title) {
  padding-block: 0.85rem;
  white-space: normal;
}

.management-page :deep(.ant-card-body),
.management-page :deep(.ant-card-head) {
  padding-inline: clamp(0.75rem, 2vw, 1.5rem);
}

.management-page :deep(.management-toolbar),
.management-page :deep(.management-toolbar-actions) {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  min-width: 0;
  gap: 0.5rem;
}

.management-page :deep(.management-toolbar) {
  justify-content: space-between;
  gap: 0.75rem;
}

.management-page :deep(.management-search) {
  width: min(22rem, 100%);
  max-width: 100%;
}

.management-page :deep(.management-search .ant-input-search-button) {
  color: var(--management-focus);
  background: var(--management-surface);
  border-color: var(--management-divider);
  box-shadow: none;
}

.management-page :deep(.management-search .ant-input-search-button:hover) {
  background: var(--management-canvas);
}

.management-page :deep(.ant-table) {
  font-variant-numeric: tabular-nums;
}

.management-page :deep(.ant-table-thead > tr > th) {
  color: var(--management-secondary);
  background: var(--management-canvas);
}

.management-page :deep(.ant-table-pagination) {
  flex-wrap: wrap;
  row-gap: 0.5rem;
}

.management-page :deep(:focus-visible) {
  outline: 2px solid var(--management-focus);
  outline-offset: 2px;
}

/* The input itself sits inside Ant's search and select wrappers. */
.management-page :deep(.ant-select:has(input:focus-visible)),
.management-page :deep(.ant-input-affix-wrapper:has(input:focus-visible)) {
  outline: 2px solid var(--management-focus);
  outline-offset: 2px;
}

@container (max-width: 38rem) {
  .management-page :deep(.management-toolbar-actions) {
    width: 100%;
  }

  .management-page :deep(.management-search) {
    width: 100%;
  }

  .management-page :deep(.ant-table-cell-fix-left),
  .management-page :deep(.ant-table-cell-fix-right) {
    position: static !important;
  }

  .management-page :deep(.ant-table-cell-fix-left-last::after),
  .management-page :deep(.ant-table-cell-fix-right-first::after) {
    display: none;
  }
}

@media (pointer: coarse) {
  .management-page :deep(.management-toolbar .ant-btn),
  .management-page :deep(.management-toolbar .ant-input-affix-wrapper),
  .management-page :deep(.management-toolbar .ant-select),
  .management-page :deep(.management-toolbar .ant-select-selector) {
    min-height: 44px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .management-page :deep(.ant-btn),
  .management-page :deep(.ant-input),
  .management-page :deep(.ant-select-selector) {
    transition: none;
  }
}
</style>
