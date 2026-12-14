<script lang="ts" setup>
import type { CommerceSummary } from '#/api/commerce';

defineProps<{
  amountLabel: string;
  statuses: { label: string; value: string }[];
  summary: CommerceSummary;
  total: number;
}>();
</script>

<template>
  <section aria-label="筛选结果汇总" class="summary tabular-nums">
    <div>
      <div class="text-muted-foreground text-xs">筛选结果（含所有页）</div>
      <div class="mt-1 flex flex-wrap items-baseline gap-x-4 gap-y-1">
        <strong class="text-lg">{{ total }} 笔</strong>
        <span v-for="status in statuses" :key="status.value">
          {{ status.label }}
          <strong>{{ summary.status_counts[status.value] ?? 0 }}</strong>
        </span>
      </div>
    </div>
    <div v-for="currency in ['TRX', 'USDT'] as const" :key="currency">
      <div class="text-muted-foreground text-xs">
        {{ amountLabel }} · {{ currency }}
      </div>
      <div class="mt-1 break-all text-lg font-semibold">
        {{ summary.amounts[currency] }}
      </div>
    </div>
  </section>
</template>

<style scoped>
.summary {
  display: grid;
  grid-template-columns: 2fr repeat(2, minmax(0, 1fr));
  gap: 1rem;
  margin-bottom: 1.5rem;
}

@container (max-width: 58rem) {
  .summary {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .summary > :first-child {
    grid-column: 1 / -1;
  }
}
</style>
