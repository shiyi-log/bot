<script setup lang="ts">
import type {
  LightsailCatalog,
  LightsailOperation,
  LightsailScope,
} from '#/api/lightsail';

import { computed, shallowRef, watch } from 'vue';

import {
  Alert,
  Button,
  Checkbox,
  Input,
  Modal,
  Select,
  Spin,
} from 'ant-design-vue';

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import {
  createLightsailInstance,
  getLightsailCatalog,
  isUncertainWrite,
  lightsailRequestId,
} from '#/api/lightsail';

const props = defineProps<{ scope: LightsailScope }>();
const emit = defineEmits<{
  cancel: [];
  submitted: [result: LightsailOperation];
  uncertain: [message: string];
}>();

const catalog = shallowRef<LightsailCatalog>();
const loading = shallowRef(false);
const retry = shallowRef(0);
const error = shallowRef('');
const saving = shallowRef(false);
const reviewing = shallowRef(false);
const accepted = shallowRef(false);
const name = shallowRef('');
const zone = shallowRef<string>();
const blueprintId = shallowRef<string>();
const bundleId = shallowRef<string>();

watch(
  [
    () => props.scope.account.id,
    () => props.scope.account.version,
    () => props.scope.region,
    retry,
  ],
  async (_, __, onCleanup) => {
    const controller = new AbortController();
    onCleanup(() => controller.abort());
    catalog.value = undefined;
    reviewing.value = false;
    accepted.value = false;
    blueprintId.value = undefined;
    bundleId.value = undefined;
    zone.value = undefined;
    name.value = '';
    error.value = '';
    loading.value = true;
    try {
      const result = await getLightsailCatalog(props.scope, controller.signal);
      if (controller.signal.aborted) return;
      if (
        result.zones.length === 0 ||
        result.blueprints.length === 0 ||
        result.bundles.length === 0
      ) {
        error.value = '该区域缺少可用区、镜像或双栈套餐，请切换区域后重试。';
        return;
      }
      catalog.value = result;
      zone.value = result.zones[0];
    } catch (error_) {
      if (!controller.signal.aborted)
        error.value = botApiErrorMessage(error_, '未能获取该区域的实例配置。');
    } finally {
      if (!controller.signal.aborted) loading.value = false;
    }
  },
  { immediate: true },
);

const images = computed(() =>
  catalog.value?.blueprints.map((item) => ({
    value: item.id,
    label: [item.name, item.version, item.id].filter(Boolean).join(' · '),
  })),
);
const plans = computed(() => {
  const image = catalog.value?.blueprints.find(
    (item) => item.id === blueprintId.value,
  );
  if (!image || !catalog.value) return [];
  return catalog.value.bundles
    .filter(
      (plan) =>
        plan.platforms.includes(image.platform) &&
        plan.power >= image.min_power,
    )
    .toSorted((a, b) => a.price - b.price);
});
watch(blueprintId, () => {
  bundleId.value = undefined;
});
const plan = computed(() =>
  plans.value.find((item) => item.id === bundleId.value),
);
const validName = computed(() =>
  /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,253}[a-zA-Z0-9]$/u.test(name.value.trim()),
);
const ready = computed(
  () =>
    props.scope.account.enabled &&
    validName.value &&
    !!plan.value &&
    !!zone.value &&
    catalog.value?.zones.includes(zone.value),
);

function review() {
  if (!ready.value || saving.value) return;
  error.value = '';
  accepted.value = false;
  reviewing.value = true;
}

async function submit() {
  if (
    !ready.value ||
    !reviewing.value ||
    !accepted.value ||
    saving.value ||
    !zone.value ||
    !blueprintId.value ||
    !plan.value
  )
    return;
  saving.value = true;
  try {
    const result = await createLightsailInstance(props.scope, {
      blueprint_id: blueprintId.value,
      bundle_id: plan.value.id,
      confirm: true,
      name: name.value.trim(),
      price: plan.value.price,
      request_id: lightsailRequestId(),
      zone: zone.value,
    });
    emit('submitted', result);
  } catch (error_) {
    if (isUncertainWrite(error_)) {
      emit(
        'uncertain',
        botApiErrorMessage(
          error_,
          '创建结果未知，请刷新实例列表核对，避免重复创建。',
        ),
      );
      return;
    }
    saving.value = false;
    reviewing.value = false;
    accepted.value = false;
    if (error_ instanceof BotApiError && error_.status === 409) {
      // 账号或套餐价格已变化，旧目录不得再次用于确认。
      catalog.value = undefined;
    }
    error.value = botApiErrorMessage(error_, '未能创建实例，请检查配置后重试。');
  }
}
</script>

<template>
  <Modal
    open
    :title="reviewing ? '确认创建并计费' : '新建光帆实例'"
    :width="560"
    :closable="!saving"
    :keyboard="!saving"
    :mask-closable="false"
    @cancel="!saving && emit('cancel')"
  >
    <div class="grid grid-cols-1 gap-4">
      <div class="flex flex-wrap justify-between gap-2">
        <strong class="break-all">{{ scope.account.name }} · #{{ scope.account.id }}</strong>
        <span>{{ scope.region }}</span>
      </div>
      <Alert v-if="error" type="error" :message="error" show-icon />
      <Spin v-if="loading" class="py-10" />
      <template v-else-if="catalog">
        <template v-if="!reviewing">
          <div class="grid grid-cols-1 gap-1">
            <label for="lightsail-name">实例名称</label>
            <Input
              id="lightsail-name"
              v-model:value="name"
              aria-label="实例名称"
              :maxlength="255"
              autocomplete="off"
              placeholder="例如 web-01"
              :status="name && !validName ? 'error' : undefined"
            />
            <small>2–255 个字符，首尾为英文字母或数字，中间也可用点、下划线或连字符。</small>
          </div>
          <div class="grid grid-cols-1 gap-1">
            <label for="lightsail-zone">可用区</label>
            <Select
              id="lightsail-zone"
              v-model:value="zone"
              aria-label="可用区"
              :options="catalog.zones.map((value) => ({ value }))"
            />
          </div>
          <div class="grid grid-cols-1 gap-1">
            <label for="lightsail-image">镜像</label>
            <Select
              id="lightsail-image"
              v-model:value="blueprintId"
              aria-label="镜像"
              show-search
              option-filter-prop="label"
              placeholder="搜索或选择镜像"
              :options="images"
            />
          </div>
          <div class="grid grid-cols-1 gap-1">
            <label for="lightsail-bundle">双栈套餐</label>
            <Select
              id="lightsail-bundle"
              v-model:value="bundleId"
              aria-label="双栈套餐"
              :disabled="plans.length === 0"
              :placeholder="
                !blueprintId
                  ? '请先选择镜像'
                  : plans.length > 0
                    ? '选择套餐'
                    : '没有兼容的套餐，请更换镜像'
              "
              :options="
                plans.map((item) => ({
                  value: item.id,
                  label: `${item.price} 美元/月 · ${item.cpu} vCPU · ${item.ram_gb} GB 内存 · ${item.disk_gb} GB 磁盘`,
                }))
              "
            />
          </div>
        </template>
        <div v-else class="grid grid-cols-1 gap-2 break-all">
          <strong>{{ name.trim() }} · {{ zone }}</strong>
          <span>{{
            images?.find((item) => item.value === blueprintId)?.label
          }}</span>
          <span>{{ plan?.id }} · {{ plan?.cpu }} vCPU · {{ plan?.ram_gb }} GB 内存
            · {{ plan?.disk_gb }} GB 磁盘</span>
        </div>
        <div v-if="plan" class="grid grid-cols-1 gap-1 border-t pt-3">
          <strong class="text-base">{{ plan.price }} 美元/月</strong>
          <span>含每月 {{ plan.transfer_gb }} GB 流量，使用 IPv4/IPv6
            双栈和本区域默认密钥对。Linux 使用 SSH 登录。</span>
        </div>
        <template v-if="reviewing">
          <Alert
            type="warning"
            show-icon
            message="创建后 AWS 开始计费，停机仍会收费。超额流量和税费等可能另计，以 AWS 账单为准。"
          />
          <Checkbox v-model:checked="accepted" :disabled="saving">
            已核对账号、实例配置和费用，确认创建 1 台实例
          </Checkbox>
        </template>
      </template>
    </div>
    <template #footer>
      <Button :disabled="saving" @click="emit('cancel')">取消</Button>
      <template v-if="reviewing">
        <Button :disabled="saving" @click="reviewing = false">返回修改</Button>
        <Button
          type="primary"
          :disabled="!ready || !accepted"
          :loading="saving"
          @click="submit"
        >
          确认创建
        </Button>
      </template>
      <Button
        v-else-if="catalog"
        type="primary"
        :disabled="!ready"
        @click="review"
      >
        核对配置与费用
      </Button>
      <Button v-else type="primary" :loading="loading" @click="retry++">
        重新加载
      </Button>
    </template>
  </Modal>
</template>
