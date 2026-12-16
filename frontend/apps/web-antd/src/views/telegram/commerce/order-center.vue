<script lang="ts" setup>
import type { EntityOption } from '../use-entity-options';

import type { CommerceCurrency, CommerceDates } from '#/api/commerce';

import { computed, shallowRef, watch } from 'vue';

import {
  Card,
  Checkbox,
  RadioButton,
  RadioGroup,
  Select,
} from 'ant-design-vue';

import { getRechargeBotsApi } from '#/api/commerce-recharges';
import { useAuthStore } from '#/store';

import ListSearchToolbar from '../components/list-search-toolbar.vue';
import ManagementPage from '../components/management-page.vue';
import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';
import CommerceDateFilter from './commerce-date-filter.vue';
import OrderResults from './order-results.vue';

const auth = useAuthStore();
const canShop = computed(
  () => auth.can('commerce.orders.read') || auth.can('commerce.orders'),
);
const canRecharge = computed(() => auth.can('commerce.recharges'));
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
const mobileTab = shallowRef<'recharge' | 'shop'>('shop');
const shopCount = shallowRef('');
const rechargeCount = shallowRef('');

function filters() {
  return {
    ...dates.value,
    bot: selected.value?.value,
    currency: currency.value,
    pending: pending.value,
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

// 角色变更后清空上一身份的检索条件和机器人候选。
watch([() => auth.session?.user?.id, canShop, canRecharge], () => {
  mobileTab.value = 'shop';
  reset();
});
</script>

<template>
  <ManagementPage title="订单中心">
    <template #description>
      <p v-if="!canShop && !canRecharge">当前账号无权查看订单。</p>
      <p v-else-if="auth.session?.local_access && !canShop">
        本地服务当前仅支持查询充值订单。更新并重启本地后端后，刷新页面即可查询商城订单。
      </p>
      <p v-else-if="auth.session?.local_access">
        本地只读 · 点击订单查看详情和流水。交付、审核与收款设置需要员工权限。
      </p>
      <p v-else-if="canShop && canRecharge">
        按订单号或用户 ID 同时查找商城和充值记录。点击订单查看详情。
      </p>
      <p v-else-if="canRecharge">查询充值记录，核对到账状态和历史申请。</p>
      <p v-else>按订单号、用户 ID 或商品名查询商城订单。</p>
    </template>
    <template v-if="canShop || canRecharge">
      <Card>
        <div class="management-toolbar">
          <div class="management-toolbar-actions">
            <EntitySelect
              v-if="canRecharge"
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
              仅待处理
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
      </Card>
      <RadioGroup
        v-if="canShop && canRecharge"
        v-model:value="mobileTab"
        aria-label="订单类型"
        class="order-switch"
      >
        <RadioButton value="shop">商城订单 {{ shopCount }}</RadioButton>
        <RadioButton value="recharge">充值订单 {{ rechargeCount }}</RadioButton>
      </RadioGroup>
      <div :key="auth.session?.user?.id ?? 'local'" class="order-results">
        <OrderResults
          v-if="canShop"
          :class="{ 'mobile-hidden': canRecharge && mobileTab !== 'shop' }"
          kind="shop"
          :query="query"
          :refresh="refresh"
          @count="shopCount = $event"
        />
        <OrderResults
          v-if="canRecharge"
          :class="{ 'mobile-hidden': canShop && mobileTab !== 'recharge' }"
          kind="recharge"
          :query="query"
          :refresh="refresh"
          @count="rechargeCount = $event"
        />
      </div>
    </template>
  </ManagementPage>
</template>

<style scoped>
.order-results {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 28rem), 1fr));
  gap: 1.25rem;
  align-items: start;
  margin-top: 1.25rem;
}

.order-switch.ant-radio-group {
  display: none;
}

@container (max-width: 57.25rem) {
  .order-switch.ant-radio-group {
    display: flex;
    margin-top: 1.25rem;
  }

  .order-switch :deep(.ant-radio-button-wrapper) {
    flex: 1;
    height: auto;
    padding-inline: 0.25rem;
    line-height: 2.625rem;
    text-align: center;
  }

  .order-results {
    grid-template-columns: minmax(0, 1fr);
    margin-top: 0.875rem;
  }

  .order-results .mobile-hidden {
    display: none;
  }
}
</style>
