<script lang="ts" setup>
import type { CommerceProduct } from '#/api/commerce-products';

import { computed, onDeactivated, shallowRef, watch } from 'vue';

import { Button } from 'ant-design-vue';

import { useAuthStore } from '#/store';

import CdkGenerateDialog from './cdk-generate-dialog.vue';
import { pendingCdk } from './cdk-pending';

const props = defineProps<{
  bot: number;
  disabled: boolean;
  enabled: boolean;
  product?: CommerceProduct;
  telegramBotId: null | string;
}>();
const emit = defineEmits<{ closed: [] }>();
const auth = useAuthStore();
const open = shallowRef(false);
const pending = shallowRef(false);
const slot = computed(() =>
  pendingCdk(
    auth.session?.user?.id,
    props.bot,
    props.telegramBotId,
    props.product?.id,
  ),
);

function reset() {
  open.value = false;
  pending.value = Boolean(slot.value.read());
}

function closed() {
  reset();
  emit('closed');
}

watch(slot, reset, { immediate: true });
onDeactivated(reset);
</script>

<template>
  <Button
    v-if="product || enabled || pending"
    :type="product ? 'link' : 'primary'"
    :size="product ? 'small' : 'middle'"
    :disabled="disabled || !telegramBotId || (!enabled && !pending)"
    @click="open = true"
  >
    {{ pending ? '核对上次请求' : product ? '生成' : '生成充值码' }}
  </Button>
  <CdkGenerateDialog
    v-if="open"
    :bot="bot"
    :telegram-bot-id="telegramBotId"
    :product="product"
    :kind="product ? 'product' : 'recharge'"
    :verify-only="pending || !enabled"
    @close="closed"
  />
</template>
