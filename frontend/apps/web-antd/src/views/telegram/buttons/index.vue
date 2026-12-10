<script lang="ts" setup>
import type {
  FormInstance,
  FormItemProps,
  TableColumnsType,
  TablePaginationConfig,
} from 'ant-design-vue';

import type { EntityOption } from '../use-entity-options';

import type {
  TelegramBotButton,
  TelegramBotButtonModule,
  TelegramBotButtonPayload,
  TelegramBotButtonPlacement,
} from '#/api/telegram-bots';

import { computed, reactive, ref, shallowRef, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { Link2, MessageSquareCode, Plus } from '@vben/icons';

import {
  Alert,
  Button,
  Card,
  Form,
  FormItem,
  Input,
  InputNumber,
  message,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
} from 'ant-design-vue';

import {
  createTelegramBotButtonApi,
  deleteTelegramBotButtonApi,
  getTelegramBotApi,
  getTelegramBotButtonsApi,
  getTelegramBotsApi,
  updateTelegramBotButtonApi,
} from '#/api/telegram-bots';

import ListSearchToolbar from '../components/list-search-toolbar.vue';
import ManagementPage from '../components/management-page.vue';
import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';
import { useLatestList } from '../use-latest-list';

const buttonModules: Record<
  TelegramBotButtonModule,
  { hint?: string; label: string }
> = {
  '': { label: '自定义链接' },
  tron_monitor: {
    hint: '引导用户在 Telegram 私聊查询已监控的地址。',
    label: '地址监控',
  },
  welcome: {
    hint: '在 Telegram 发送此机器人配置的欢迎消息。',
    label: '欢迎消息',
  },
  clone: {
    hint: '在 Telegram 私聊确认后创建一个停用的机器人副本。',
    label: '机器人克隆',
  },
};
const moduleOptions = Object.entries(buttonModules).map(([value, { label }]) => ({
  label,
  value,
}));

const route = useRoute();
const router = useRouter();
const saving = ref(false);
const changingBot = ref(false);
const modalOpen = ref(false);
const editingId = ref<null | number>(null);
const originalBotId = ref<number>();
const keyword = ref('');
const saveError = shallowRef('');
const formRef = ref<FormInstance>();
const form = reactive<Required<Omit<TelegramBotButtonPayload, 'bot'>>>({
  enabled: true,
  module: '',
  placement: 'inline',
  position: 1,
  row: 1,
  text: '',
  url: '',
});

const {
  error: botError,
  hasMore: moreBots,
  listLoading: botListLoading,
  loadMore: loadMoreBots,
  options: bots,
  resolve: resolveBot,
  search: searchBots,
  select: selectBot,
  selected: selectedBot,
  selectionLoading: resolvingBot,
} = useEntityOptions({
  find: getTelegramBotApi,
  label: (bot) => bot.name,
  list: getTelegramBotsApi,
});
const {
  hasMore: moreFormBots,
  listLoading: formBotLoading,
  loadMore: loadMoreFormBots,
  options: formBots,
  search: searchFormBots,
  select: selectFormBot,
  selected: formBot,
} = useEntityOptions({
  label: (bot) => bot.name,
  list: getTelegramBotsApi,
});
const { clear, items, load, loading, pagination } = useLatestList((params) =>
  getTelegramBotButtonsApi({
    ...params,
    bot: selectedBot.value?.value,
    search: keyword.value.trim(),
  }),
);
const isKeyboard = computed(() => form.placement === 'keyboard');
const editorLabel = computed(() => (isKeyboard.value ? '底部键盘' : '按钮'));
const modalTitle = computed(
  () => `${editingId.value ? '编辑' : '添加'}${editorLabel.value}`,
);
const selectedModule = computed(() => buttonModules[form.module]);
const textRules = computed<FormItemProps['rules']>(() => [
  { required: !form.module, whitespace: true, message: '请输入按钮文字' },
  ...(isKeyboard.value
    ? [{ pattern: /^(?!\s*\/)/u, message: '底部键盘文字不能以 / 开头' }]
    : []),
]);
const botErrorMessage = computed(() =>
  botError.value === 'invalid'
    ? '链接指定的机器人不存在或 ID 无效，请选择机器人。'
    : '无法验证机器人，请刷新或选择机器人。',
);
const columns: TableColumnsType<TelegramBotButton> = [
  {
    title: '机器人',
    dataIndex: 'bot_name',
    key: 'bot_name',
    fixed: 'left',
    width: 180,
  },
  { title: '按钮文字', dataIndex: 'text', key: 'text', width: 180 },
  { title: '显示位置', dataIndex: 'placement', key: 'placement', width: 112 },
  { title: '模块或链接', dataIndex: 'url', key: 'url', width: 360 },
  { title: '行', dataIndex: 'row', key: 'row', width: 80 },
  { title: '列', dataIndex: 'position', key: 'position', width: 80 },
  { title: '状态', dataIndex: 'enabled', key: 'enabled', width: 100 },
  { title: '操作', key: 'actions', fixed: 'right', width: 150 },
];

function loadData() {
  if (selectedBot.value) return load();
  clear();
}

let routeRequest = 0;
async function restoreBot() {
  const request = ++routeRequest;
  clear();
  pagination.page = 1;
  if (route.name !== 'TelegramBotButtons') {
    selectBot(undefined);
    modalOpen.value = false;
    return;
  }
  await resolveBot(route.query.bot, true);
  if (request === routeRequest) await loadData();
}

async function changeBot(option: EntityOption | undefined) {
  if (!option) return;
  const id = String(option.value);
  changingBot.value = true;
  try {
    await (route.query.bot === id
      ? restoreBot()
      : router.replace({
          path: route.path,
          query: { ...route.query, bot: id },
        }));
  } finally {
    changingBot.value = false;
  }
}

function openCreate(placement: TelegramBotButtonPlacement) {
  const bot = selectedBot.value;
  if (!bot || changingBot.value || saving.value) return;
  editingId.value = null;
  originalBotId.value = undefined;
  selectFormBot(bot);
  Object.assign(form, {
    enabled: true,
    module: '',
    placement,
    position: 1,
    row: 1,
    text: '',
    url: '',
  });
  saveError.value = '';
  formRef.value?.clearValidate();
  modalOpen.value = true;
}

function openEdit(id: number) {
  const record = items.value.find((item) => item.id === id);
  if (
    !record ||
    record.bot !== selectedBot.value?.value ||
    changingBot.value ||
    loading.value ||
    saving.value
  )
    return;
  editingId.value = record.id;
  originalBotId.value = record.bot;
  selectFormBot(selectedBot.value);
  Object.assign(form, {
    enabled: record.enabled,
    module: record.module ?? '',
    placement: record.placement ?? 'inline',
    position: record.position,
    row: record.row,
    text: record.text,
    url: record.url,
  });
  saveError.value = '';
  formRef.value?.clearValidate();
  modalOpen.value = true;
}

function getButtonSaveError(error: unknown): string {
  if (!error || typeof error !== 'object') {
    return '';
  }
  if ('detail' in error && typeof error.detail === 'string') {
    return error.detail;
  }
  for (const [field, errors] of Object.entries(error)) {
    if (
      (field === 'non_field_errors' ||
        field === 'bot' ||
        Object.hasOwn(form, field)) &&
      Array.isArray(errors) &&
      typeof errors[0] === 'string'
    ) {
      return errors[0];
    }
  }
  return '';
}

async function saveButton() {
  const target = formBot.value;
  const id = editingId.value;
  const originalId = originalBotId.value;
  if (!target || !formRef.value || saving.value) return;
  saving.value = true;
  saveError.value = '';
  try {
    const valid = await formRef.value.validate().then(
      () => true,
      () => false,
    );
    if (!valid) {
      return;
    }
    const payload: TelegramBotButtonPayload = {
      bot: target.value,
      enabled: form.enabled,
      module: form.module,
      placement: form.placement,
      position: form.position,
      row: form.row,
      text: form.text.trim() || selectedModule.value.label,
      url: form.module ? '' : form.url.trim(),
    };
    await (id
      ? updateTelegramBotButtonApi(id, payload)
      : createTelegramBotButtonApi(payload));
    message.success(`${editorLabel.value}${id ? '已更新' : '已添加'}`);
    modalOpen.value = false;
    const displayedBotId = selectedBot.value?.value;
    if (
      displayedBotId &&
      (displayedBotId === payload.bot || displayedBotId === originalId)
    ) {
      await loadData();
    }
  } catch (error) {
    saveError.value =
      getButtonSaveError(error) || `保存${editorLabel.value}失败，请重试。`;
  } finally {
    saving.value = false;
  }
}

async function removeButton(id: number) {
  const record = items.value.find((item) => item.id === id);
  if (
    !record ||
    record.bot !== selectedBot.value?.value ||
    changingBot.value ||
    loading.value
  )
    return;
  const page = pagination.page;
  await deleteTelegramBotButtonApi(record.id);
  message.success(
    record.placement === 'keyboard' ? '底部键盘已删除' : '按钮已删除',
  );
  if (record.bot !== selectedBot.value?.value) return;
  if (
    page > 1 &&
    pagination.page === page &&
    items.value.length === 1 &&
    items.value[0]?.id === record.id
  ) {
    pagination.page -= 1;
  }
  await loadData();
}

function search() {
  pagination.page = 1;
  loadData();
}

function resetSearch() {
  keyword.value = '';
  pagination.page = 1;
  loadData();
}

function handleTableChange(next: TablePaginationConfig) {
  pagination.page = next.current || 1;
  pagination.pageSize = next.pageSize || 20;
  loadData();
}

watch([() => route.name, () => route.query.bot], restoreBot, {
  immediate: true,
});
</script>

<template>
  <ManagementPage
    description="为每个机器人配置消息下方的内联按钮和私聊底部键盘。"
    title="按钮设置"
  >
    <div class="button-scope">
      <div class="scope-label">
        <MessageSquareCode aria-hidden="true" class="size-5" />
        <span>当前机器人</span>
      </div>
      <EntitySelect
        :disabled="changingBot"
        :has-more="moreBots"
        :loading="botListLoading || changingBot || resolvingBot"
        :options="bots"
        :value="selectedBot?.value"
        class="scope-select"
        placeholder="选择机器人"
        @load-more="loadMoreBots"
        @search="searchBots"
        @select="changeBot"
      />
    </div>
    <Alert
      v-if="botError"
      class="mb-4"
      :message="botErrorMessage"
      show-icon
      type="warning"
    />
    <Card>
      <template #title>
        <div class="management-toolbar">
          <h2 class="text-base font-semibold">
            {{ selectedBot ? `${selectedBot.label} 的按钮` : '按钮列表' }}
          </h2>
          <ListSearchToolbar
            v-model="keyword"
            label="搜索按钮"
            placeholder="搜索按钮文字或链接"
            @refresh="selectedBot ? loadData() : restoreBot()"
            @reset="resetSearch"
            @search="search"
          >
            <div class="button-add-actions">
              <Button
                :disabled="!selectedBot || changingBot || saving"
                type="primary"
                @click="openCreate('inline')"
              >
                <template #icon>
                  <Plus aria-hidden="true" class="inline size-4" />
                </template>
                添加按钮
              </Button>
              <Button
                :disabled="!selectedBot || changingBot || saving"
                @click="openCreate('keyboard')"
              >
                添加底部键盘
              </Button>
            </div>
          </ListSearchToolbar>
        </div>
      </template>
      <Table
        :columns="columns"
        :data-source="items"
        :loading="loading || resolvingBot"
        :locale="{
          emptyText: !selectedBot
            ? '选择机器人后查看按钮'
            : keyword.trim()
              ? '未找到符合条件的按钮'
              : '该机器人暂无按钮',
        }"
        :pagination="{
          current: pagination.page,
          pageSize: pagination.pageSize,
          total: pagination.total,
          showSizeChanger: true,
          showTotal: (total: number) => `共 ${total} 条`,
        }"
        row-key="id"
        :scroll="{ x: 1242 }"
        sticky
        @change="handleTableChange"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'bot_name'">
            {{ record.bot_name }}
          </template>
          <template v-else-if="column.key === 'placement'">
            {{ record.placement === 'keyboard' ? '底部键盘' : '内联按钮' }}
          </template>
          <template v-else-if="column.key === 'url'">
            <Tag v-if="record.module" color="processing">
              {{ buttonModules[record.module as TelegramBotButtonModule].label }}
            </Tag>
            <a
              v-else
              :href="record.url"
              class="button-url"
              rel="noopener noreferrer"
              target="_blank"
            >
              <Link2 aria-hidden="true" class="inline size-3.5" />
              {{ record.url }}
            </a>
          </template>
          <template v-else-if="column.key === 'enabled'">
            <Tag :color="record.enabled ? 'success' : 'default'">
              {{ record.enabled ? '已启用' : '已停用' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'actions'">
            <Space>
              <Button size="small" type="link" @click="openEdit(record.id)">
                编辑
              </Button>
              <Popconfirm
                :title="
                  record.placement === 'keyboard'
                    ? '确认删除这个底部键盘项？'
                    : '确认删除这个按钮？'
                "
                @confirm="removeButton(record.id)"
              >
                <Button danger size="small" type="link">删除</Button>
              </Popconfirm>
            </Space>
          </template>
        </template>
      </Table>
    </Card>

    <Modal
      v-model:open="modalOpen"
      :confirm-loading="saving"
      :ok-button-props="{ disabled: !formBot }"
      :title="modalTitle"
      ok-text="保存"
      width="600px"
      @ok="saveButton"
    >
      <Alert
        v-if="saveError"
        :message="saveError"
        class="mb-4"
        show-icon
        type="error"
      />
      <Form ref="formRef" :disabled="saving" :model="form" layout="vertical">
        <FormItem label="机器人" required>
          <EntitySelect
            :disabled="saving"
            :has-more="moreFormBots"
            :loading="formBotLoading"
            :options="formBots"
            :value="formBot?.value"
            placeholder="选择机器人"
            @load-more="loadMoreFormBots"
            @search="searchFormBots"
            @select="selectFormBot"
          />
        </FormItem>
        <FormItem label="按钮类型" name="module" :extra="selectedModule.hint">
          <Select v-model:value="form.module" :options="moduleOptions" />
        </FormItem>
        <FormItem
          label="按钮文字"
          name="text"
          :extra="
            isKeyboard
              ? '点击时发送这段文字。同一机器人下不得重复。'
              : undefined
          "
          :rules="textRules"
        >
          <Input
            v-model:value="form.text"
            :maxlength="64"
            :placeholder="form.module ? selectedModule.label : '例如：帮助中心'"
            show-count
          />
        </FormItem>
        <FormItem
          v-if="!form.module"
          label="链接"
          name="url"
          :extra="isKeyboard ? '点击后，机器人将回复此链接。' : undefined"
          :rules="[
            { required: true, message: '请输入链接' },
            { type: 'url', message: '请输入完整的 http 或 https 链接' },
          ]"
        >
          <Input
            v-model:value="form.url"
            :maxlength="500"
            placeholder="https://example.com"
          />
        </FormItem>
        <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <FormItem
            label="行号"
            name="row"
            :rules="[{ required: true, message: '请输入行号' }]"
          >
            <InputNumber
              v-model:value="form.row"
              :max="20"
              :min="1"
              class="w-full"
            />
          </FormItem>
          <FormItem
            label="列号"
            name="position"
            :rules="[{ required: true, message: '请输入列号' }]"
          >
            <InputNumber
              v-model:value="form.position"
              :max="8"
              :min="1"
              class="w-full"
            />
          </FormItem>
        </div>
        <FormItem label="启用按钮">
          <Switch v-model:checked="form.enabled" />
        </FormItem>
      </Form>
    </Modal>
  </ManagementPage>
</template>

<style scoped>
.button-scope {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 1.25rem;
  align-items: center;
  padding: 0.875rem clamp(0.875rem, 2vw, 1.5rem);
  margin-block-end: 1rem;
  background: var(--bot-accent-surface);
  border: 1px solid var(--bot-border);
  border-radius: 0.875rem;
}

.scope-label {
  display: inline-flex;
  gap: 0.625rem;
  align-items: center;
  font-size: 0.9375rem;
  font-weight: 650;
}

.scope-label svg,
.button-url {
  color: var(--bot-accent);
}

.scope-select {
  width: min(21rem, 100%);
  max-width: 100%;
}

.button-url {
  line-height: 1.6;
  overflow-wrap: anywhere;
  text-decoration: underline;
  text-underline-offset: 0.2em;
}

.button-url svg {
  margin-inline-end: 0.25rem;
  vertical-align: -0.15em;
}

.button-add-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}

@media (pointer: coarse) {
  .scope-select :deep(.ant-select-selector) {
    min-height: 44px;
  }
}
</style>
