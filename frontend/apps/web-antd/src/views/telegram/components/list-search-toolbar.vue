<script lang="ts" setup>
import { ref } from 'vue';

import { Ellipsis, Search } from '@vben/icons';

import { Button, Dropdown, Input, Menu, MenuItem } from 'ant-design-vue';

defineProps<{
  label: string;
  placeholder: string;
}>();

const emit = defineEmits<{
  refresh: [];
  reset: [];
  search: [];
}>();

defineSlots<{
  default?: () => unknown;
}>();

const keyword = defineModel<string>({ required: true });
const menuOpen = ref(false);
</script>

<template>
  <div class="list-search-toolbar">
    <Input.Search
      v-model:value="keyword"
      allow-clear
      :aria-label="label"
      :placeholder="placeholder"
      class="management-search"
      @search="emit('search')"
    >
      <template #enterButton>
        <Button aria-label="搜索" title="搜索">
          <Search aria-hidden="true" class="list-search-icon size-4" />
          <span class="list-search-label">搜索</span>
        </Button>
      </template>
    </Input.Search>
    <Button class="list-search-action" @click="emit('reset')">重置</Button>
    <Button class="list-search-action" @click="emit('refresh')">刷新</Button>
    <Dropdown
      v-model:open="menuOpen"
      :trigger="['click']"
      autofocus
      placement="bottomRight"
    >
      <Button
        :aria-expanded="menuOpen"
        aria-haspopup="menu"
        aria-label="更多操作"
        class="list-search-more"
        title="更多操作"
      >
        <template #icon>
          <Ellipsis aria-hidden="true" class="inline size-4" />
        </template>
      </Button>
      <template #overlay>
        <Menu @click="menuOpen = false">
          <MenuItem key="reset" @click="emit('reset')">重置</MenuItem>
          <MenuItem key="refresh" @click="emit('refresh')">刷新</MenuItem>
        </Menu>
      </template>
    </Dropdown>
    <slot></slot>
  </div>
</template>

<style scoped>
.list-search-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: center;
  width: max-content;
  min-width: 0;
  max-width: 100%;
}

.list-search-toolbar > .management-search {
  flex: 1 1 14rem;
  width: 22rem;
  min-width: min(9rem, 100%);
}

.list-search-toolbar > :deep(.ant-btn) {
  flex: none;
}

.list-search-toolbar > .list-search-more,
.list-search-icon {
  display: none;
}

@container (max-width: 44rem) {
  .list-search-toolbar {
    width: 100%;
  }
}

@container (max-width: 32rem) {
  .list-search-toolbar {
    gap: 0.375rem;
  }

  .list-search-toolbar > .list-search-action {
    display: none;
  }

  .list-search-toolbar > .list-search-more {
    display: inline-flex;
    align-items: center;
    justify-content: center;
  }

  .list-search-toolbar :deep(.ant-btn) {
    min-width: 44px;
    padding-inline: 0.5rem;
  }

  .list-search-toolbar :deep(.ant-input-affix-wrapper) {
    padding-inline: 0.375rem;
  }

  .list-search-icon {
    display: inline-block;
    vertical-align: middle;
  }

  .list-search-label {
    display: none;
  }
}
</style>
