<script lang="ts" setup>
import type { EntityOption } from '../use-entity-options';

import type { CommerceCurrency, CommerceDates } from '#/api/commerce';

import { computed, shallowRef, watch } from 'vue';

import { Card, Checkbox, Select } from 'ant-design-vue';

import { getRechargeBotsApi } from '#/api/commerce-recharges';
import { useAuthStore } from '#/store';

import ListSearchToolbar from '../components/list-search-toolbar.vue';
import ManagementPage from '../components/management-page.vue';
import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';
import CommerceDateFilter from './commerce-date-filter.vue';
import OrderResults from './order-results.vue';

const auth = useAuthStore();
const centerEnabled = computed(() => auth.moduleEnabled('order_center'));
const canShop = computed(
  () =>
    centerEnabled.value &&
    auth.moduleEnabled('orders') &&
    (auth.can('commerce.orders.read') || auth.can('commerce.orders')),
);
const canRecharge = computed(
  () =>
    centerEnabled.value &&
    auth.moduleEnabled('recharge') &&
    auth.can('commerce.recharges'),
);
const keyword = shallowRef('');
const currency = shallowRef<CommerceCurrency>();
const dates = shallowRef<CommerceDates>({});
const pending = shallowRef(false);
const bots = useEntityOptions({
  label: (bot) => `${bot.name} · #${bot.id}`,
  list: getRechargeBotsApi,
});
const { selected, listLoading, hasMore, options } = bots;
const query = shallowRef(filters());
const refresh = shallowRef(0);
function filters() {
  return {
    ...dates.value,
    bot: selected.value?.value,
    currency: currency.value,
    pending: pending.value || undefined,
    search: keyword.value.trim() || undefined,
  };
}

function apply() {
  query.value = filters();
}

function selectBot(option?: EntityOption) {
  bots.select(option);
  apply();
}

function reset() {
  keyword.value = '';
  currency.value = undefined;
  dates.value = {};
  pending.value = false;
  bots.reset();
  apply();
}

// 身份或可用订单来源变化时清空检索条件、详情和上次的汇总。
watch([() => auth.session?.user?.id, canShop, canRecharge], () => {
  reset();
});
</script>

<template>
  <ManagementPage title="订单中心">
    <template #description>
      <p v-if="!canShop && !canRecharge">当前账号无权查看订单。</p>
      <p v-else>
        按下单时间从新到旧排列，点击订单查看详情和流水。
        <span
          v-if="
            (canShop && auth.can('commerce.orders.handle')) ||
            (canRecharge && auth.can('commerce.recharges.handle'))
          "
        >
          标记人工处理进度不会改变交易状态。
        </span>
        <span v-else-if="auth.session?.local_access">本地仅可查看。</span>
      </p>
    </template>
    <template v-if="canShop || canRecharge">
      <Card>
        <div class="management-toolbar">
          <div class="management-toolbar-actions">
            <EntitySelect
              v-if="auth.can('commerce.recharges')"
              allow-clear
              class="w-52 max-w-full"
              :has-more="hasMore"
              :loading="listLoading"
              :options="options"
              placeholder="全部机器人"
              :value="selected?.value"
              @load-more="bots.loadMore"
              @search="bots.search"
              @select="selectBot"
            />
            <Select
              v-model:value="currency"
              allow-clear
              aria-label="订单币种"
              class="w-28"
              :options="[{ value: 'TRX' }, { value: 'USDT' }]"
              placeholder="全部币种"
              @change="apply"
            />
            <Checkbox v-model:checked="pending" @change="apply">
              仅交易待处理
            </Checkbox>
          </div>
          <ListSearchToolbar
            v-model="keyword"
            label="统一查单"
            :placeholder="
              canShop && canRecharge
                ? '订单号、用户 ID、商品或哈希'
                : canShop
                  ? '订单号、用户 ID 或商品名'
                  : '订单号、用户 ID、哈希或地址'
            "
            @refresh="refresh++"
            @reset="reset"
            @search="apply"
          />
        </div>
        <CommerceDateFilter v-model="dates" class="mt-4" @change="apply" />
        <OrderResults
          :key="auth.session?.user?.id ?? 'local'"
          :can-shop="canShop"
          :can-recharge="canRecharge"
          :query="query"
          :refresh="refresh"
        />
      </Card>
    </template>
  </ManagementPage>
</template>
