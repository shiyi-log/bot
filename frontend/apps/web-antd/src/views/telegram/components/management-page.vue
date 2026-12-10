<script lang="ts" setup>
import { useId } from 'vue';

defineProps<{
  description?: string;
  title: string;
}>();

const headingId = useId();
</script>

<template>
  <section :aria-labelledby="headingId" class="management-page">
    <div class="management-content">
      <header class="management-heading">
        <h1 :id="headingId" class="management-title">{{ title }}</h1>
        <div v-if="description || $slots.description" class="management-intro">
          <slot name="description">
            <p>{{ description }}</p>
          </slot>
        </div>
      </header>
      <slot></slot>
    </div>
  </section>
</template>

<style scoped>
.management-page {
  --management-canvas: var(--bot-canvas);
  --management-content: var(--bot-ink);
  --management-divider: var(--bot-border);
  --management-focus: var(--bot-accent);
  --management-secondary: var(--bot-muted);
  --management-surface: var(--bot-surface);

  min-height: 100%;
  padding: clamp(1.625rem, 4vw, 3.75rem) var(--bot-gutter) 3rem;
  color: var(--management-content);
  background: var(--management-canvas);
}

.management-content {
  width: 100%;
  min-width: 0;
  max-width: var(--bot-content-width);
  margin-inline: auto;
  container-type: inline-size;
}

.management-heading {
  display: grid;
  gap: 0.65rem;
  padding-block-end: clamp(1.125rem, 2.8vw, 2rem);
  margin-block-end: clamp(1.125rem, 2.6vw, 1.75rem);
  border-block-end: 1px solid var(--management-divider);
}

.management-title {
  font-size: clamp(1.875rem, 1.4rem + 1.8vw, 3rem);
  font-weight: 720;
  line-height: 1.15;
  letter-spacing: -0.035em;
  overflow-wrap: anywhere;
}

.management-intro {
  max-width: 68ch;
  font-size: 0.9375rem;
  line-height: 1.65;
  color: var(--management-secondary);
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
  border-radius: 0.875rem;
  box-shadow: none;
}

.management-page :deep(.ant-card-head) {
  border-color: var(--management-divider);
}

/* 卡片标题也承载操作控件，保留完整控件和键盘焦点描边。 */
.management-page :deep(.ant-card-head-title) {
  min-width: 0;
  padding-block: 0.95rem;
  overflow: visible;
  font-weight: 650;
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
  gap: 0.5rem;
  align-items: center;
  min-width: 0;
}

.management-page :deep(.management-toolbar) {
  gap: 0.875rem;
  justify-content: space-between;
}

.management-page :deep(.management-toolbar-actions .management-search) {
  width: min(22rem, 100%);
  max-width: 100%;
}

.management-page :deep(.management-toolbar--single-row) {
  flex-wrap: nowrap;
}

.management-page :deep(.management-toolbar--single-row h2) {
  min-width: 0;
  overflow-wrap: anywhere;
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
  font-size: 0.8125rem;
  font-weight: 600;
  color: var(--management-secondary);
  background: var(--bot-raised);
}

.management-page :deep(.ant-table-tbody > tr > td) {
  border-color: var(--management-divider);
}

.management-page :deep(.ant-table-thead > tr > th::before) {
  display: none;
}

.management-page :deep(.ant-table-placeholder .ant-empty) {
  margin-block: 2rem;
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

@container (max-width: 44rem) {
  .management-page :deep(.management-toolbar--single-row) {
    flex-wrap: wrap;
  }
}

@container (max-width: 38rem) {
  .management-page :deep(.management-toolbar-actions) {
    width: 100%;
  }

  .management-page :deep(.management-toolbar-actions .management-search) {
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
