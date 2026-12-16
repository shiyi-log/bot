<script lang="ts" setup>
import type { EntityOption } from '../use-entity-options';

import type { RechargeBot } from '#/api/commerce-recharges';

import { shallowRef, watch } from 'vue';

import { getRechargeBotsApi } from '#/api/commerce-recharges';

import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';

defineProps<{ disabled?: boolean; filter?: boolean }>();
const selection = defineModel<EntityOption>();
const failed = shallowRef(false);
let revision = 0;

const bots = useEntityOptions<RechargeBot>({
  label: (bot) => `${bot.name} · #${bot.id}`,
  async list(params) {
    const current = ++revision;
    failed.value = false;
    try {
      return await getRechargeBotsApi(params);
    } catch (error) {
      if (current === revision) failed.value = true;
      throw error;
    }
  },
});
const { hasMore, listLoading, options } = bots;
watch(selection, bots.select, { immediate: true });
</script>

<template>
  <div>
    <EntitySelect
      class="w-full"
      :allow-clear="filter"
      :disabled="disabled"
      :has-more="hasMore"
      :loading="listLoading"
      :options="options"
      :placeholder="filter ? '筛选机器人' : '选择机器人'"
      :value="selection?.value"
      @load-more="bots.loadMore"
      @search="bots.search"
      @select="selection = $event"
    />
    <div v-if="failed" class="text-destructive text-xs" role="alert">
      机器人加载失败，请重新搜索。
    </div>
  </div>
</template>
