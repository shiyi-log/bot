<script setup lang="ts">
import { onBeforeUnmount, shallowRef } from 'vue';

import { Check, Copy, ExternalLink } from '@vben/icons';

const props = defineProps<{ href?: string; label: string; value: string }>();
const copied = shallowRef(false);
const failed = shallowRef(false);
let timer: ReturnType<typeof setTimeout> | undefined;

async function copyValue() {
  try {
    await navigator.clipboard.writeText(props.value);
    copied.value = true;
    failed.value = false;
    clearTimeout(timer);
    timer = setTimeout(() => (copied.value = false), 1800);
  } catch {
    failed.value = true;
  }
}

onBeforeUnmount(() => clearTimeout(timer));
</script>

<template>
  <div class="reference">
    <span class="ref-label">{{ label }}</span>
    <a
      v-if="href"
      :href="href"
      target="_blank"
      rel="noopener noreferrer"
      title="在 TRONSCAN 中查看交易"
    >
      <code>{{ value }}</code>
      <ExternalLink aria-hidden="true" class="size-3.5 shrink-0" />
    </a>
    <code v-else>{{ value }}</code>
    <button
      type="button"
      :aria-label="`复制${label}`"
      :title="copied ? '已复制' : `复制${label}`"
      :class="{ copied }"
      @click="copyValue"
    >
      <Check v-if="copied" aria-hidden="true" class="size-4" />
      <Copy v-else aria-hidden="true" class="size-4" />
    </button>
    <span v-if="failed" role="alert" class="error">
      复制失败，请手动选择并复制。
    </span>
    <span v-else class="sr-only" role="status">{{
      copied ? `${label}已复制` : ''
    }}</span>
  </div>
</template>

<style scoped>
.reference {
  display: grid;
  grid-template-columns: 5.5rem minmax(0, 1fr) auto;
  gap: 0.25rem 0.75rem;
  align-items: center;
  min-height: 2rem;
  font-size: 0.8125rem;
}
.ref-label {
  color: var(--bot-muted);
}
code {
  font:
    0.8125rem/1.55 ui-monospace,
    Menlo,
    monospace;
  overflow-wrap: anywhere;
  user-select: all;
}
a {
  display: flex;
  gap: 0.375rem;
  align-items: center;
  color: var(--bot-accent);
}
a:hover {
  text-decoration: underline;
}
button {
  display: grid;
  place-items: center;
  width: 2rem;
  height: 2rem;
  color: var(--bot-muted);
  cursor: pointer;
  border-radius: 0.5rem;
}
button:hover,
button:focus-visible {
  color: var(--bot-accent);
  background: var(--bot-accent-surface);
}
.copied {
  color: var(--receipt-ok);
}
.error {
  grid-column: 2 / -1;
  color: var(--bot-danger);
}
@media (max-width: 540px) {
  .reference {
    grid-template-columns: minmax(0, 1fr) auto;
    gap: 0.125rem 0.375rem;
  }
  .ref-label {
    grid-column: 1;
    font-size: 0.75rem;
  }
  .reference > a,
  .reference > code {
    grid-column: 1;
  }
  button {
    grid-column: 2;
    grid-row: 1/3;
  }
  .error {
    grid-column: 1/-1;
  }
}
</style>
