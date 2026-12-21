<script setup lang="ts">
import { RouterLink } from 'vue-router';

import { useAuthStore } from '#/store';

const auth = useAuthStore();
</script>

<template>
  <RouterLink
    v-if="auth.can('settings.manage') && auth.moduleEnabled('settings')"
    class="text-primary underline"
    to="/admin/settings?tab=network"
  >
    <slot>运行设置 → 网络调用</slot>
  </RouterLink>
  <span v-else><slot>运行设置 → 网络调用</slot></span>
</template>
