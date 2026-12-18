<script lang="ts" setup>
import type {
  FormInstance,
  TableColumnsType,
  TablePaginationConfig,
} from 'ant-design-vue';

import type { EntityOption } from '../use-entity-options';

import type {
  ButtonPreset,
  TelegramBot,
  TelegramBotButton,
  TelegramBotButtonModule,
  TelegramBotButtonPayload,
  TelegramBotButtonVersion,
  TelegramButtonPresets,
} from '#/api/telegram-bots';

import {
  computed,
  onBeforeUnmount,
  reactive,
  ref,
  shallowReactive,
  shallowRef,
  watch,
} from 'vue';
import { useRoute, useRouter } from 'vue-router';

import { Link2, MessageSquareCode, Plus } from '@vben/icons';

import {
  Alert,
  Button,
  Card,
  Form,
  FormItem,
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

import { BotApiError, botApiErrorMessage } from '#/api/bot-api-error';
import {
  createTelegramBotButtonApi,
  deleteTelegramBotButtonApi,
  getTelegramBotApi,
  getTelegramBotButtonsApi,
  getTelegramBotsApi,
  getTelegramButtonPresetsApi,
  updateTelegramBotApi,
  updateTelegramBotButtonApi,
} from '#/api/telegram-bots';
import { useAuthStore } from '#/store';

import ListSearchToolbar from '../components/list-search-toolbar.vue';
import ManagementPage from '../components/management-page.vue';
import EntitySelect from '../entity-select.vue';
import { useEntityOptions } from '../use-entity-options';
import { useLatestList } from '../use-latest-list';
import ButtonContentFields from './button-content-fields.vue';
import {
  buttonAvailable,
  buttonModules,
  buttonPlacements,
  canHaveChildren,
  entryModules,
  loadButtonPages,
  maxPositions,
  maxRows,
  nextButtonSlot,
} from './button-options';
import ButtonParentSelect from './button-parent-select.vue';
import ButtonPresetModal from './button-preset-modal.vue';
import ButtonTypeSelect from './button-type-select.vue';
import SubmenuEditor from './submenu-editor.vue';
import { submenuError } from './submenu-validation';

const auth = useAuthStore();
function moduleAvailable(module: TelegramBotButtonModule = '') {
  return buttonAvailable(module, auth.moduleEnabled);
}
const placementOptions = Object.entries(buttonPlacements).map(
  ([value, label]) => ({ label, value }),
);
const visibilityOptions = [
  { field: 'reply_keyboard_visible', label: '显示底部键盘' },
  { field: 'inline_buttons_visible', label: '显示消息按钮' },
] as const;
type VisibilityField = (typeof visibilityOptions)[number]['field'];

const route = useRoute();
const router = useRouter();
const saving = ref(false);
const changingBot = ref(false);
const checkingKeyboard = ref(false);
const buttonsBusy = computed(
  () => changingBot.value || saving.value || checkingKeyboard.value,
);
const modalOpen = ref(false);
const editingButton = shallowRef<TelegramBotButton>();
const keyword = ref('');
const appliedKeyword = shallowRef('');
const actionError = shallowRef('');
const formRef = ref<FormInstance>();
const saveError = ref('');
const visibilityBot = shallowRef<TelegramBot>();
const visibilityError = shallowRef('');
const visibilitySaves = shallowReactive(
  new Map<
    number,
    { field: VisibilityField; result: Promise<TelegramBot | undefined> }
  >(),
);
const savingVisibility = computed(() =>
  visibilityBot.value
    ? visibilitySaves.get(visibilityBot.value.id)?.field
    : undefined,
);
const cloneLabel = '克隆机器人';
const buttonDefaults: Required<Omit<TelegramBotButtonPayload, 'bot'>> = {
  callback_text: '',
  enabled: true,
  module: '',
  parent: null,
  placement: 'inline',
  position: 1,
  preset: null,
  row: 1,
  submenu: {},
  text: '',
  url: '',
};
const form = reactive({ ...buttonDefaults });
const presetOpen = shallowRef(false);
const createdPresets = shallowRef<ButtonPreset[]>([]);
const missingPreset = computed(() => form.module === 'preset' && !form.preset);
const slotBlocked = shallowRef(false);
const suggestedText = shallowRef('');
const initialParent = shallowRef<TelegramBotButton>();
const sourceDraft = shallowRef<{
  button: TelegramBotButton;
  error: string;
  form: typeof buttonDefaults;
}>();
const presets = shallowRef<TelegramButtonPresets>();
const presetError = shallowRef(false);
const loadingPresets = shallowRef(false);
const activePresets = computed(() =>
  form.module === editingButton.value?.module &&
  editingButton.value.submenu_presets
    ? editingButton.value.submenu_presets
    : (presets.value?.[form.module] ?? {}),
);

async function loadPresets() {
  if (loadingPresets.value || presets.value) return;
  loadingPresets.value = true;
  presetError.value = false;
  try {
    presets.value = await getTelegramButtonPresetsApi();
  } catch {
    presetError.value = true;
  } finally {
    loadingPresets.value = false;
  }
}

function changeModule(module: TelegramBotButtonModule, preset?: ButtonPreset) {
  if (preset) {
    if (preset.bot !== formBot.value?.value) return;
    form.text = preset.text;
    form.callback_text = preset.callback_text;
    form.url = preset.url;
    suggestedText.value = preset.text;
  } else {
    // 切回普通功能时清除预设提供的回复和链接，保留手填的按钮文字。
    if (form.module === 'preset') {
      form.callback_text = '';
      form.url = '';
    }
    const nextLabel = module ? buttonModules[module].label : '';
    if (
      (!form.text.trim() && initialParent.value) ||
      form.text === suggestedText.value
    )
      form.text = nextLabel;
    suggestedText.value = nextLabel;
  }
  form.module = module;
  form.preset = preset?.id ?? null;
  form.submenu =
    module === editingButton.value?.module
      ? (editingButton.value.submenu ?? {})
      : {};
}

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
  label: (bot) => `${bot.name} #${bot.id}`,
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
  label: (bot) => `${bot.name} #${bot.id}`,
  list: getTelegramBotsApi,
});
const { clear, failure, items, load, loading, pagination } = useLatestList(
  (params) =>
    getTelegramBotButtonsApi({
      ...params,
      bot: selectedBot.value?.value,
      search: appliedKeyword.value,
    }),
  {
    isInvalidPage: (error) =>
      error instanceof BotApiError && error.status === 404,
  },
);
const modalTitle = computed(() => {
  if (editingButton.value) return '编辑按钮';
  if (sourceDraft.value) return '另存为入口';
  return initialParent.value ? '添加下级' : '新增按钮';
});
const standaloneEntries = computed(() => {
  const source = editingButton.value;
  if (
    !source ||
    source.bot !== formBot.value?.value ||
    source.module !== form.module
  )
    return;
  const entries = entryModules[form.module];
  if (!entries || !moduleAvailable(form.module)) return;
  return Object.fromEntries(
    Object.entries(entries).filter(([, module]) => moduleAvailable(module)),
  );
});
const selectedModule = computed(() => buttonModules[form.module]);
const isKeyboard = computed(() => form.placement === 'keyboard');
const keyboardHint = computed(() =>
  form.parent === null
    ? '同一机器人的键盘文字不能重复。发送 /start 可立即刷新。'
    : '同一机器人的键盘文字不能重复。子菜单会自动添加「↩️ 返回上级」。',
);
const supportsCallback = computed(() => !!form.module || isKeyboard.value);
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
  { title: '上级', dataIndex: 'parent_text', key: 'parent', width: 180 },
  { title: '显示位置', dataIndex: 'placement', key: 'placement', width: 120 },
  { title: '模块或链接', dataIndex: 'url', key: 'url', width: 240 },
  { title: '行', dataIndex: 'row', key: 'row', width: 80 },
  { title: '列', dataIndex: 'position', key: 'position', width: 80 },
  { title: '状态', dataIndex: 'enabled', key: 'enabled', width: 100 },
  { title: '操作', key: 'actions', fixed: 'right', width: 225 },
];

function loadData() {
  actionError.value = '';
  if (selectedBot.value) return load();
  clear();
}

let routeRequest = 0;
async function restoreBot() {
  const request = ++routeRequest;
  presetOpen.value = false;
  createdPresets.value = [];
  modalOpen.value = false;
  sourceDraft.value = undefined;
  checkingKeyboard.value = false;
  actionError.value = '';
  visibilityBot.value = undefined;
  visibilityError.value = '';
  clear();
  pagination.page = 1;
  if (route.name !== 'TelegramBotButtons') {
    selectBot(undefined);
    return;
  }
  // 读回同一机器人时保留进行中的保存，避免用较早的查询结果覆盖已保存的状态。
  const pendingSaves = new Map(visibilitySaves);
  const bot = await resolveBot(route.query.bot, true);
  if (request !== routeRequest) return;
  const data = loadData();
  const pending = bot && pendingSaves.get(bot.id);
  const saved = pending ? await pending.result : undefined;
  if (request === routeRequest) visibilityBot.value = saved ?? bot;
  await data;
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

async function changeVisibility(
  field: VisibilityField,
  checked: boolean | number | string,
) {
  const bot = visibilityBot.value;
  if (
    !auth.can('bots.operate') ||
    !bot ||
    bot.id !== selectedBot.value?.value ||
    changingBot.value ||
    visibilitySaves.has(bot.id) ||
    typeof checked !== 'boolean' ||
    checked === bot[field]
  ) {
    return;
  }
  visibilityError.value = '';
  const result = updateTelegramBotApi(bot.id, { [field]: checked }).catch(
    (error) => {
      if (selectedBot.value?.value === bot.id) {
        visibilityError.value = botApiErrorMessage(
          error,
          '保存显示设置失败，请重试。',
        );
      }
      return undefined;
    },
  );
  visibilitySaves.set(bot.id, { field, result });
  try {
    const saved = await result;
    if (saved && visibilityBot.value?.id === bot.id)
      visibilityBot.value = saved;
  } finally {
    visibilitySaves.delete(bot.id);
  }
}

function changeFormBot(bot: EntityOption | undefined) {
  if (saving.value || bot?.value === formBot.value?.value) return;
  form.parent = null;
  if (form.module === 'preset') {
    form.preset = null;
    form.text = '';
    form.callback_text = '';
    form.url = '';
  }
  slotBlocked.value = true;
  selectFormBot(bot);
  saveError.value = '';
}

function assignSlot(slot: ReturnType<typeof nextButtonSlot>) {
  slotBlocked.value = !slot;
  if (slot) Object.assign(form, slot);
}

function presetSaved(preset: ButtonPreset) {
  if (preset.bot !== selectedBot.value?.value) return;
  createdPresets.value = [
    preset,
    ...createdPresets.value.filter((item) => item.id !== preset.id),
  ];
  presetOpen.value = false;
  message.success('预设已保存，可在「按钮类型」中选择');
}

function openCreate(entry?: {
  module: TelegramBotButtonModule;
  parent: TelegramBotButton;
  text?: string;
}) {
  const bot = selectedBot.value;
  if (!auth.can('buttons.manage') || !bot || buttonsBusy.value) return;
  if (
    entry &&
    (entry.parent.bot !== bot.value || !canHaveChildren(entry.parent))
  )
    return;
  actionError.value = '';
  editingButton.value = undefined;
  selectFormBot(bot);
  Object.assign(form, buttonDefaults);
  slotBlocked.value = !!entry;
  initialParent.value = entry?.parent;
  suggestedText.value = '';
  if (entry) {
    form.module = entry.module;
    form.parent = entry.parent.id;
    suggestedText.value = entry.text || buttonModules[entry.module].label;
    form.text = suggestedText.value;
  }
  void loadPresets();
  saveError.value = '';
  formRef.value?.clearValidate();
  modalOpen.value = true;
}

function addChild(id: number) {
  const parent = items.value.find((item) => item.id === id);
  if (!parent || loading.value || modalOpen.value) return;
  openCreate({ module: 'menu', parent });
}

function saveEntry(entry: { module: TelegramBotButtonModule; text: string }) {
  const source = editingButton.value;
  if (
    !source ||
    !standaloneEntries.value ||
    buttonsBusy.value ||
    slotBlocked.value
  )
    return;
  // 内置动作只提供初值。另存或取消后继续编辑来源按钮，绝不隐式提交原草稿。
  sourceDraft.value = {
    button: source,
    error: saveError.value,
    form: { ...form },
  };
  openCreate({ module: entry.module, parent: source, text: entry.text });
}

function closeEditor() {
  const draft = sourceDraft.value;
  if (!draft) {
    modalOpen.value = false;
    return;
  }
  sourceDraft.value = undefined;
  suggestedText.value = '';
  slotBlocked.value = false;
  initialParent.value = undefined;
  selectFormBot(selectedBot.value);
  editingButton.value = draft.button;
  Object.assign(form, draft.form);
  saveError.value = draft.error;
}

async function openCloneKeyboard() {
  const bot = selectedBot.value?.value;
  if (
    !auth.can('buttons.manage') ||
    !auth.moduleEnabled('clone') ||
    !bot ||
    visibilityBot.value?.id !== bot ||
    !visibilityBot.value.clone_enabled ||
    buttonsBusy.value ||
    loading.value ||
    modalOpen.value
  )
    return;

  const scope = routeRequest;
  checkingKeyboard.value = true;
  actionError.value = '';
  let keys: TelegramBotButton[] | undefined;
  try {
    keys = await loadButtonPages(
      bot,
      () => scope === routeRequest && !!visibilityBot.value?.clone_enabled,
      'keyboard',
    );
    if (!keys || scope !== routeRequest || !auth.moduleEnabled('clone')) return;
  } catch (error) {
    if (scope === routeRequest)
      actionError.value = botApiErrorMessage(
        error,
        '读取底部键盘失败，请重试。',
      );
    return;
  } finally {
    if (scope === routeRequest) checkingKeyboard.value = false;
  }

  if (
    keys.some(
      (key) =>
        key.text === cloneLabel && (key.enabled || key.module === 'clone'),
    )
  ) {
    actionError.value = `该机器人已有「${cloneLabel}」底部键盘按钮，请搜索并编辑原按钮。`;
    return;
  }
  const slot = nextButtonSlot(keys, null, 'keyboard');
  if (!slot) {
    actionError.value = '底部键盘已满，请先腾出一个位置。';
    return;
  }
  openCreate();
  if (modalOpen.value)
    Object.assign(form, {
      ...slot,
      module: 'clone',
      placement: 'keyboard',
      text: cloneLabel,
    });
}

function openEdit(id: number) {
  const record = items.value.find((item) => item.id === id);
  if (
    !auth.can('buttons.manage') ||
    !record ||
    record.bot !== selectedBot.value?.value ||
    buttonsBusy.value ||
    loading.value
  )
    return;
  actionError.value = '';
  editingButton.value = record;
  suggestedText.value = '';
  slotBlocked.value = false;
  initialParent.value = undefined;
  void loadPresets();
  selectFormBot(selectedBot.value);
  Object.assign(form, {
    callback_text: record.callback_text ?? '',
    enabled: record.enabled,
    module: record.module ?? '',
    parent: record.parent ?? null,
    placement: record.placement ?? 'inline',
    position: record.position,
    preset: record.preset ?? null,
    row: record.row,
    submenu: record.submenu ?? {},
    text: record.text,
    url: record.url,
  });
  saveError.value = '';
  formRef.value?.clearValidate();
  modalOpen.value = true;
}

function buttonVersion(record: TelegramBotButton): TelegramBotButtonVersion {
  // 保留原始时间字符串的微秒精度，移交按钮时也必须校验原来的归属。
  if (!record.updated_at) throw new BotApiError(409, '');
  return { bot: record.bot, expected_updated_at: record.updated_at };
}

function buttonMutationError(error: unknown, fallback: string) {
  if (error instanceof BotApiError) {
    if (error.status === 404) return '按钮已删除或移交，请刷新列表。';
    if (error.status === 409) return '按钮配置已变更，请刷新列表后重试。';
  }
  return botApiErrorMessage(error, fallback);
}

async function saveButton() {
  const target = formBot.value;
  const original = editingButton.value;
  const scopeRequest = routeRequest;
  if (
    !auth.can('buttons.manage') ||
    !target ||
    !formRef.value ||
    missingPreset.value ||
    saving.value ||
    slotBlocked.value
  )
    return;
  saving.value = true;
  saveError.value = '';
  try {
    const valid = await formRef.value.validate().then(
      () => true,
      () => false,
    );
    if (
      !valid ||
      !modalOpen.value ||
      scopeRequest !== routeRequest ||
      target.value !== formBot.value?.value
    )
      return;
    saveError.value = submenuError(activePresets.value, form.submenu);
    if (saveError.value) return;
    const payload: TelegramBotButtonPayload = {
      bot: target.value,
      callback_text: supportsCallback.value ? form.callback_text.trim() : '',
      enabled: form.enabled,
      module: form.module,
      parent: form.parent,
      placement: form.placement,
      position: form.position,
      ...(form.preset || original?.preset ? { preset: form.preset } : {}),
      row: form.row,
      submenu: form.submenu,
      text: form.text.trim() || selectedModule.value.label,
      url: !form.module || form.module === 'preset' ? form.url.trim() : '',
    };
    await (original
      ? updateTelegramBotButtonApi(
          original.id,
          payload,
          buttonVersion(original),
        )
      : createTelegramBotButtonApi(payload));
    if (scopeRequest !== routeRequest) return;
    message.success(original ? '按钮已更新' : '按钮已创建');
    closeEditor();
    if (original || selectedBot.value?.value === target.value) await loadData();
  } catch (error) {
    if (scopeRequest === routeRequest) {
      saveError.value = buttonMutationError(error, '保存按钮失败，请重试。');
    }
  } finally {
    saving.value = false;
  }
}

async function removeButton(id: number) {
  if (!auth.can('buttons.manage') || buttonsBusy.value) return;
  const record = items.value.find((item) => item.id === id);
  if (!record || record.bot !== selectedBot.value?.value || loading.value)
    return;
  const scopeRequest = routeRequest;
  const page = pagination.page;
  saving.value = true;
  actionError.value = '';
  try {
    await deleteTelegramBotButtonApi(record.id, buttonVersion(record));
    if (scopeRequest !== routeRequest) return;
    message.success('按钮已删除');
    if (
      page > 1 &&
      pagination.page === page &&
      items.value.length === 1 &&
      items.value[0]?.id === record.id
    ) {
      pagination.page -= 1;
    }
    await loadData();
  } catch (error) {
    if (scopeRequest === routeRequest) {
      actionError.value = buttonMutationError(error, '删除按钮失败，请重试。');
    }
  } finally {
    saving.value = false;
  }
}

function search() {
  appliedKeyword.value = keyword.value.trim();
  pagination.page = 1;
  loadData();
}

function resetSearch() {
  keyword.value = '';
  search();
}

function handleTableChange(next: TablePaginationConfig) {
  pagination.page = next.current || 1;
  pagination.pageSize = next.pageSize || 20;
  loadData();
}

watch([() => route.name, () => route.query.bot], restoreBot, {
  immediate: true,
});
onBeforeUnmount(() => {
  routeRequest += 1;
});
</script>

<template>
  <ManagementPage
    description="选择上级按钮即可逐层添加菜单，层数不限。发送 /start 回到首页。"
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
      <div
        v-if="visibilityBot"
        aria-label="显示设置"
        class="scope-visibility"
        role="group"
      >
        <div
          v-for="{ field, label } in visibilityOptions"
          :key="field"
          class="scope-switch"
        >
          <span>{{ label }}</span>
          <Switch
            :aria-label="label"
            :checked="visibilityBot[field]"
            :disabled="
              !auth.can('bots.operate') || changingBot || !!savingVisibility
            "
            :loading="savingVisibility === field"
            @change="(checked) => changeVisibility(field, checked)"
          />
        </div>
      </div>
    </div>
    <Alert
      v-if="botError"
      class="mb-4"
      :message="botErrorMessage"
      show-icon
      type="warning"
    />
    <Alert
      v-if="visibilityError"
      :message="visibilityError"
      class="mb-4"
      show-icon
      type="error"
    />
    <Card>
      <template #title>
        <div class="management-toolbar management-toolbar--single-row">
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
            <Button
              v-if="
                auth.can('buttons.manage') &&
                auth.moduleEnabled('clone') &&
                visibilityBot?.clone_enabled
              "
              :disabled="!selectedBot || buttonsBusy || loading"
              :loading="checkingKeyboard"
              @click="openCloneKeyboard"
            >
              添加克隆键盘
            </Button>
            <Button
              v-if="auth.can('buttons.manage')"
              :disabled="!selectedBot || buttonsBusy"
              @click="presetOpen = true"
            >
              添加预设入口
            </Button>
            <Button
              v-if="auth.can('buttons.manage')"
              :disabled="!selectedBot || buttonsBusy"
              aria-label="新增按钮"
              title="新增按钮"
              type="primary"
              @click="openCreate()"
            >
              <template #icon>
                <Plus aria-hidden="true" class="inline size-4" />
              </template>
              <span class="button-add-label">新增按钮</span>
            </Button>
          </ListSearchToolbar>
        </div>
      </template>
      <Alert
        v-if="actionError"
        :message="actionError"
        class="mb-4"
        show-icon
        type="error"
      />
      <Alert
        v-if="failure"
        :description="botApiErrorMessage(failure.cause, '请刷新后重试。')"
        message="加载按钮列表失败"
        show-icon
        type="error"
      />
      <Table
        v-else
        :columns="columns"
        :data-source="items"
        :loading="loading || resolvingBot"
        :locale="{
          emptyText: !selectedBot
            ? '选择机器人后查看按钮'
            : appliedKeyword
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
        :scroll="{ x: 1400 }"
        sticky
        @change="handleTableChange"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'bot_name'">
            {{ record.bot_name }} #{{ record.bot }}
          </template>
          <template v-else-if="column.key === 'parent'">
            <template v-if="record.parent != null">
              {{ record.parent_text }} #{{ record.parent }}
            </template>
            <template v-else>/start</template>
          </template>
          <template v-else-if="column.key === 'placement'">
            {{
              buttonPlacements[
                (record as TelegramBotButton).placement ?? 'inline'
              ]
            }}
          </template>
          <template v-else-if="column.key === 'url'">
            <Tag v-if="record.module" color="processing">
              {{
                buttonModules[record.module as TelegramBotButtonModule].label
              }}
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
            <Tag v-if="!moduleAvailable(record.module)">模块停用</Tag>
            <Tag v-else :color="record.enabled ? 'success' : 'default'">
              {{ record.enabled ? '已启用' : '已停用' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'actions'">
            <Space v-if="auth.can('buttons.manage')">
              <Button
                v-if="
                  moduleAvailable(record.module) &&
                  canHaveChildren(record as TelegramBotButton)
                "
                size="small"
                type="link"
                :disabled="buttonsBusy || loading"
                @click="addChild(record.id)"
              >
                添加下级
              </Button>
              <Button
                size="small"
                type="link"
                :disabled="buttonsBusy || loading"
                @click="openEdit(record.id)"
              >
                编辑
              </Button>
              <Popconfirm
                :key="record.updated_at"
                :disabled="buttonsBusy || loading"
                title="确认删除这个按钮？"
                @confirm="removeButton(record.id)"
              >
                <Button
                  danger
                  size="small"
                  type="link"
                  :disabled="buttonsBusy || loading"
                >
                  删除
                </Button>
              </Popconfirm>
            </Space>
          </template>
        </template>
      </Table>
    </Card>

    <ButtonPresetModal
      v-if="presetOpen && selectedBot && auth.can('buttons.manage')"
      :bot="selectedBot"
      @close="presetOpen = false"
      @saved="presetSaved"
    />
    <Modal
      v-if="auth.can('buttons.manage')"
      destroy-on-close
      :open="modalOpen"
      centered
      :body-style="{ maxHeight: 'calc(100dvh - 160px)', overflowY: 'auto' }"
      :closable="!saving"
      :mask-closable="!saving"
      :cancel-button-props="{ disabled: saving }"
      :confirm-loading="saving"
      :ok-button-props="{ disabled: !formBot || slotBlocked || missingPreset }"
      :title="modalTitle"
      ok-text="保存"
      width="600px"
      @cancel="!saving && closeEditor()"
      @ok="saveButton"
    >
      <Alert
        v-if="saveError"
        :message="saveError"
        class="mb-4"
        show-icon
        type="error"
      />
      <Form
        :key="modalTitle"
        ref="formRef"
        :disabled="saving"
        :model="form"
        layout="vertical"
      >
        <p v-if="sourceDraft" class="mb-4 text-sm text-muted-foreground">
          另存后会回到原按钮，原草稿需另行保存。
        </p>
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
            @select="changeFormBot"
          />
        </FormItem>
        <ButtonParentSelect
          v-if="modalOpen && formBot"
          :key="formBot.value"
          v-model:value="form.parent"
          :auto-place="!!initialParent || slotBlocked"
          :new-preset="!editingButton && !!form.preset"
          :bot="formBot.value"
          :editing="editingButton"
          :parent-text="initialParent?.text ?? editingButton?.parent_text"
          :placement="form.placement"
          @slot="assignSlot"
        />
        <div class="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
          <FormItem label="显示位置" name="placement">
            <Select
              v-model:value="form.placement"
              :options="placementOptions"
            />
          </FormItem>
          <ButtonTypeSelect
            v-if="modalOpen && formBot"
            :key="formBot.value"
            :bot="formBot.value"
            :created="createdPresets"
            :module="form.module"
            :preset="form.preset"
            @change="changeModule"
          />
        </div>
        <ButtonContentFields
          v-model:text="form.text"
          v-model:callback-text="form.callback_text"
          v-model:url="form.url"
          :keyboard-hint="isKeyboard ? keyboardHint : undefined"
          :module="form.module"
        />
        <div class="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
          <FormItem
            label="行号"
            name="row"
            :rules="[{ required: true, message: '请输入行号' }]"
          >
            <InputNumber
              v-model:value="form.row"
              :disabled="saving || slotBlocked"
              :max="maxRows"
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
              :disabled="saving || slotBlocked"
              :max="maxPositions"
              :min="1"
              class="w-full"
            />
          </FormItem>
        </div>
        <Alert
          v-if="
            presetError &&
            form.module &&
            form.module !== 'preset' &&
            !(
              editingButton?.module === form.module &&
              editingButton?.submenu_presets
            )
          "
          class="mb-4"
          type="warning"
          message="内置按钮加载失败"
        >
          <template #action>
            <Button size="small" @click="loadPresets">重新加载</Button>
          </template>
        </Alert>
        <SubmenuEditor
          :key="form.module"
          v-model:value="form.submenu"
          :entry-modules="standaloneEntries"
          :presets="activePresets"
          @save-entry="saveEntry"
        />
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

.scope-visibility {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 1.25rem;
  align-items: center;
}

.scope-switch {
  display: inline-flex;
  gap: 0.5rem;
  align-items: center;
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

@container (max-width: 32rem) {
  .button-add-label {
    display: none;
  }
}

@media (pointer: coarse) {
  .scope-select :deep(.ant-select-selector) {
    min-height: 44px;
  }
}
</style>
