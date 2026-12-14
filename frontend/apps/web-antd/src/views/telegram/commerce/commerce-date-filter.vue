<script setup lang="ts">
import type { CommerceDates } from '#/api/commerce';

import { Button, DatePicker } from 'ant-design-vue';

import { formatCommerceTime } from './commerce-display';

const emit = defineEmits<{ change: [] }>();
const dates = defineModel<CommerceDates>({ required: true });

function change(field: keyof CommerceDates, date: string) {
  dates.value = { ...dates.value, [field]: date || undefined };
  emit('change');
}

function today() {
  const date = formatCommerceTime(new Date().toISOString(), 'YYYY-MM-DD');
  dates.value = { created_from: date, created_to: date };
  emit('change');
}
</script>

<template>
  <div class="management-toolbar-actions">
    <span class="text-muted-foreground text-sm font-normal">
      下单日期（北京时间）
    </span>
    <DatePicker
      aria-label="下单开始日期"
      class="w-36"
      :disabled-date="
        (date) =>
          !!dates.created_to && date.format('YYYY-MM-DD') > dates.created_to
      "
      placeholder="开始日期"
      :show-today="false"
      :value="dates.created_from"
      value-format="YYYY-MM-DD"
      @change="(_, date) => change('created_from', date)"
    />
    <DatePicker
      aria-label="下单结束日期"
      class="w-36"
      :disabled-date="
        (date) =>
          !!dates.created_from && date.format('YYYY-MM-DD') < dates.created_from
      "
      placeholder="结束日期"
      :show-today="false"
      :value="dates.created_to"
      value-format="YYYY-MM-DD"
      @change="(_, date) => change('created_to', date)"
    />
    <Button @click="today">今天</Button>
  </div>
</template>
