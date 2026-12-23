<script lang="ts" setup>
import { computed } from 'vue';
import { RouterLink, useRoute, useRouter } from 'vue-router';

import { Fallback } from '@vben/common-ui';

import { routeRestriction } from '#/router/access';
import { useAuthStore } from '#/store';

const route = useRoute();
const router = useRouter();
const auth = useAuthStore();
const target = computed(() => {
  const name = route.query.blocked;
  if (!auth.canEnter || typeof name !== 'string') return;
  const record = router.getRoutes().find((item) => item.name === name);
  if (
    !record?.path.startsWith('/admin/') ||
    record.redirect ||
    record.path.includes(':')
  )
    return;
  const destination = router.resolve({ name });
  if (
    !destination.matched.some(({ meta }) => typeof meta.moduleKey === 'string')
  )
    return;
  const restriction = routeRestriction(
    destination.matched,
    auth.capabilities,
    auth.disabledModules,
  );
  if (restriction?.type === 'permission') return;
  return { name, title: destination.meta.title, reason: restriction?.reason };
});
</script>

<template>
  <Fallback v-if="!target" status="403" />
  <Fallback
    v-else-if="target.reason"
    status="403"
    :title="target.reason"
    :description="
      auth.can('modules.manage')
        ? '请在模块管理中核对相关开关和依赖，按需重新开启。'
        : '请联系管理员在模块管理中核对开关和依赖，按需重新开启。'
    "
  >
    <template #action>
      <div class="flex gap-4">
        <RouterLink
          v-if="auth.can('modules.manage')"
          class="text-primary underline"
          to="/admin/modules"
        >
          前往模块管理
        </RouterLink>
        <RouterLink class="text-primary underline" to="/">返回首页</RouterLink>
      </div>
    </template>
  </Fallback>
  <Fallback
    v-else
    status="coming-soon"
    title="页面已恢复访问"
    description="相关模块和页面权限已满足，请重新进入。"
  >
    <template #action>
      <RouterLink class="text-primary underline" :to="{ name: target.name }">
        进入{{ target.title }}
      </RouterLink>
    </template>
  </Fallback>
</template>
