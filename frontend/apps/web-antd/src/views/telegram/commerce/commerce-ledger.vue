<script setup lang="ts">
import type { CommerceLedgerEntry } from '#/api/commerce';

import { formatCommerceTime } from './commerce-display';

defineProps<{ ledger: CommerceLedgerEntry | null }>();
</script>

<template>
  <div v-if="ledger" class="tabular-nums">
    <strong>{{ ledger.amount }} {{ ledger.currency }}</strong>
    <div class="text-muted-foreground text-xs">
      {{ formatCommerceTime(ledger.created_at) }}
    </div>
  </div>
  <span v-else class="text-destructive">未找到匹配的流水，请核对账目。</span>
</template>
