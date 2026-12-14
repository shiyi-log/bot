<script lang="ts" setup>
import type { EntityOption } from '../use-entity-options';

import type { RechargeBot } from '#/api/commerce-recharges';

import { computed, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { Alert, Button, Card } from 'ant-design-vue';

import { getRechargeBotsApi } from '#/api/commerce-recharges';
import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';
import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';
import RechargeAddressSettings from './recharge-address-settings.vue';
import RechargeOrders from './recharge-orders.vue';

const auth = useAuthStore();
const canRead = computed(() => auth.can('commerce.recharges'));
const route = useRoute();
const router = useRouter();
const bot = shallowRef<RechargeBot>();
const loginLink = computed(() => {
  const { href } = router.resolve({
    name: 'CommerceRechargeReview',
    query: { bot: route.query.bot },
  });
  // 正式构建使用哈希路由，本地开发使用路径路由。登录后均回到原机器人。
  const next = href.startsWith('#') ? `/${href}` : href;
  return `/admin/login/?next=${encodeURIComponent(next)}`;
});

const {
  error,
  hasMore,
  listLoading,
  loadMore,
  options,
  resolve,
  search,
  select,
  selectionLoading,
} = useEntityOptions({
  find: async (id) => {
    const result = await getRechargeBotsApi({ id });
    return result.results[0];
  },
  label: (item) => `${item.name} · #${item.id}`,
  list: getRechargeBotsApi,
});

const hint = computed(() => {
  if (error.value === 'invalid')
    return '链接指定的机器人不存在或 ID 无效，请重新选择。';
  if (error.value === 'unavailable') return '机器人加载失败，请重试。';
  return '尚未添加机器人。';
});

async function restoreBot() {
  bot.value = undefined;
  if (!canRead.value || route.name !== 'CommerceRechargeReview') {
    select(undefined);
    return;
  }
  const selected = await resolve(route.query.bot, true);
  if (selected) bot.value = selected;
}

function changeBot(option?: EntityOption) {
  if (!option) return;
  if (String(option.value) === route.query.bot) return restoreBot();
  return router.replace({
    path: route.path,
    query: { ...route.query, bot: String(option.value) },
  });
}

watch([() => route.name, () => route.query.bot, canRead], restoreBot, {
  immediate: true,
});
</script>

<template>
  <ManagementPage
    title="充值管理"
    description="系统按收款地址、币种和精确金额匹配充值订单。链上确认后自动入账，并向用户发送 Telegram 私聊通知。"
  >
    <Alert
      v-if="!canRead"
      show-icon
      type="info"
      message="请使用商城审核员或员工超级管理员账号登录后查看充值记录。"
    >
      <template v-if="auth.session?.local_access" #action>
        <Button :href="loginLink" type="primary">登录后台</Button>
      </template>
    </Alert>
    <template v-else>
      <Card class="mb-5">
        <div class="management-toolbar">
          <div class="management-toolbar-actions">
            <h2 class="mr-2 text-base font-semibold">机器人</h2>
            <EntitySelect
              class="w-56 max-w-full"
              :has-more="hasMore"
              :loading="listLoading || selectionLoading"
              :options="options"
              placeholder="选择机器人"
              :value="bot?.id"
              @load-more="loadMore"
              @search="search"
              @select="changeBot"
            />
          </div>
          <RechargeAddressSettings
            v-if="bot && auth.can('commerce.orders')"
            :key="bot.id"
            :bot="bot"
            @reload="restoreBot"
          />
        </div>
        <Alert
          v-if="!selectionLoading && !bot"
          class="mt-4"
          :message="hint"
          show-icon
          :type="error ? 'warning' : 'info'"
        >
          <template #action>
            <Button size="small" @click="restoreBot">重试</Button>
          </template>
        </Alert>
      </Card>
      <RechargeOrders v-if="bot" :key="bot.id" :bot="bot.id" />
    </template>
  </ManagementPage>
</template>
