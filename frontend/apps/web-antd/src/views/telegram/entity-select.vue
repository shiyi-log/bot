<script lang="ts" setup>
import type { VNode } from 'vue';

import type { EntityOption } from './use-entity-options';

import { shallowRef } from 'vue';

import { Button, Select } from 'ant-design-vue';

const props = defineProps<{
  allowClear?: boolean;
  disabled?: boolean;
  hasMore: boolean;
  loading: boolean;
  options: EntityOption[];
  placeholder: string;
  value?: number;
}>();
const emit = defineEmits<{
  loadMore: [];
  search: [value: string];
  select: [option: EntityOption | undefined];
}>();
const searchText = shallowRef('');

function Menu({ node }: { node: VNode }) {
  return node;
}

function change(value: unknown) {
  if (value === undefined) emit('select', undefined);
  if (typeof value !== 'number') return;
  const selected = props.options.find((option) => option.value === value);
  if (selected) emit('select', selected);
}

function search(value: string) {
  searchText.value = value;
  emit('search', value);
}

function changeVisibility(open: boolean) {
  if (open) emit('search', searchText.value);
  else searchText.value = '';
}
</script>

<template>
  <Select
    :allow-clear="allowClear"
    :aria-label="placeholder"
    :disabled="disabled"
    :filter-option="false"
    :loading="loading"
    :options="options"
    :placeholder="placeholder"
    :search-value="searchText"
    :value="value"
    show-search
    @change="change"
    @dropdown-visible-change="changeVisibility"
    @search="search"
  >
    <template #dropdownRender="{ menuNode }">
      <Menu :node="menuNode" />
      <div v-if="hasMore" class="border-t p-1">
        <Button
          block
          :loading="loading"
          type="text"
          @click="emit('loadMore')"
          @mousedown.prevent
        >
          加载更多
        </Button>
      </div>
    </template>
  </Select>
</template>
