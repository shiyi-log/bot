<script lang="ts" setup>
import type {
  FormInstance,
  FormItemProps,
  TableColumnsType,
  TablePaginationConfig,
} from 'ant-design-vue';

import type { EntityOption } from '../use-entity-options';

import type {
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

import { useMediaQuery } from '@vueuse/core';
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
import {
  buttonPlacements,
  entryModules,
  loadButtonPages,
  maxPositions,
  maxRows,
  nextButtonSlot,
} from './button-options';
import ButtonParentSelect from './button-parent-select.vue';
import SubmenuEditor from './submenu-editor.vue';
import { submenuError } from './submenu-validation';

const auth = useAuthStore();
const expandedModuleList = useMediaQuery(
  '(min-width: 640px) and (min-height: 840px)',
);
const buttonModules: Record<
  TelegramBotButtonModule,
  { hint?: string; label: string }
> = {
  '': { label: '自定义链接' },
  menu: {
    hint: '点击后显示回调文案和子按钮。保存后，可将其他按钮的上级设为此菜单。',
    label: '自定义菜单',
  },
  tron_monitor: {
    hint: '在私聊打开地址监控菜单。下方可配置内置按钮及「888价格监听」下的功能。',
    label: '地址监控',
  },
  tron_transfer: {
    hint: '在私聊直接提示用户输入 TRON 地址，开启转账监听。',
    label: '转账监听',
  },
  tron_resource: {
    hint: '在私聊直接提示用户输入 TRON 地址，开启资源监听。',
    label: '资源监听',
  },
  tron_gram: {
    hint: '目前仅在私聊提示输入 gram 地址，不会创建监听。',
    label: 'gram地址监听',
  },
  tron_price_888: {
    hint: '在私聊查看 +888 地板价和 TON/USD 汇率，按普通号码或无 4 号码设置 TON、美元到价提醒。',
    label: '888价格监听',
  },
  price_888_floor: {
    hint: '在私聊选择普通号码或无 4 号码，查看售价最低的三个 +888 号码。',
    label: '地板价',
  },
  price_888_rate: {
    hint: '在私聊查看 +888 号码美元估价所用的 TON/USD 汇率。',
    label: '汇率',
  },
  price_888_mine: {
    hint: '在私聊按 +888 号码类型分别设置、暂停或删除 TON 和美元到价提醒。',
    label: '我的监控',
  },
  tron_threshold: {
    hint: '在私聊选择监听地址，调整转账金额、能量和带宽的提醒阈值。',
    label: '监听阈值设置',
  },
  tron_addresses: {
    hint: '在私聊直接管理已监听地址，可修改备注、暂停、恢复或删除监听。',
    label: '地址管理',
  },
  tron_bark: {
    hint: '在私聊管理本人的 Bark 设备和通知，也可发送 /bark 打开。',
    label: 'Bark 通知',
  },
  usdt_price: {
    hint: '显示用户买入和卖出 USDT 的人民币场外参考价，也可发送 /uprice 查询。',
    label: '实时 U 价',
  },
  user_id: {
    hint: '查看自己的 Telegram 用户 ID。私聊转发显示来源的消息可查询原发送者的 ID。',
    label: '查询用户 ID',
  },
  group_id: {
    hint: '在群里查询当前群组的 ID，也可在私聊中选择群组。',
    label: '查询群组 ID',
  },
  channel_id: {
    hint: '在私聊中选择频道，或转发带来源的频道消息查询 ID。',
    label: '查询频道 ID',
  },
  notifications: {
    hint: '在私聊中查看本人通知设置，可逐项关闭提醒。也可发送 /notifications 打开。',
    label: '通知管理',
  },
  profile: {
    hint: '在私聊查看个人资料、本人监听地址数、商城余额和订单数，打开我的钱包、充值、余额明细或我的订单。',
    label: '个人中心',
  },
  recharge: {
    hint: '请先为此机器人启用收款地址。用户可在私聊提交交易哈希，人工审核通过后入账。',
    label: '充值',
  },
  balance: {
    hint: '在私聊查看本人的 TRX 和 USDT 储值余额、充值入账和订单扣款明细。',
    label: '余额明细',
  },
  orders: {
    hint: '在私聊查看本人的订单、商品、实付金额和交付状态。',
    label: '我的订单',
  },
  shop: {
    hint: '在 Telegram 私聊浏览商品、查看储值、下单与查询订单。',
    label: '商城',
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
const moduleOptions = Object.entries(buttonModules).map(
  ([value, { label }]) => ({
    label,
    value,
  }),
);
const presetOptions = moduleOptions.filter((item) => item.value !== '');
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
  row: 1,
  submenu: {},
  text: '',
  url: '',
};
const form = reactive({ ...buttonDefaults });
const addingPreset = shallowRef(false);
const slotBlocked = shallowRef(false);
const suggestedText = shallowRef('');
const presetParent = shallowRef<TelegramBotButton>();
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

function changeModule(module: TelegramBotButtonModule) {
  if (addingPreset.value) {
    const nextLabel = buttonModules[module].label;
    if (!form.text.trim() || form.text === suggestedText.value)
      form.text = nextLabel;
    suggestedText.value = nextLabel;
  }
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
  return addingPreset.value ? '添加预设入口' : '新增按钮';
});
const standaloneEntries = computed(() => {
  const source = editingButton.value;
  if (
    !source ||
    source.bot !== formBot.value?.value ||
    source.module !== form.module
  )
    return;
  return entryModules[form.module];
});
const selectedModule = computed(() => buttonModules[form.module]);
const isKeyboard = computed(() => form.placement === 'keyboard');
const keyboardHint = computed(() =>
  form.parent === null
    ? '同一机器人的键盘文字不能重复。发送 /start 可立即刷新。'
    : '同一机器人的键盘文字不能重复。子菜单会自动添加「↩️ 返回上级」。',
);
const supportsCallback = computed(() => !!form.module || isKeyboard.value);
const callbackHint = computed(() => {
  if (!form.module) return '留空时只回复链接。可用 {content} 指定链接的位置。';
  if (['menu', 'tron_monitor', 'welcome'].includes(form.module))
    return '填写后替换入口回复，保留菜单。可用 {content} 插入默认回复。';
  return '文案显示在模块内容前。可用 {content} 指定原有内容的位置。';
});
const callbackRules: FormItemProps['rules'] = [
  {
    validator: async (_rule, value: string) => {
      if (value.length > 4096) throw new Error('回调文案不能超过 4096 个字符');
      if (value.indexOf('{content}') !== value.lastIndexOf('{content}'))
        throw new Error('{content} 只能使用一次');
    },
  },
];
const textRules = computed<FormItemProps['rules']>(() => [
  ...(form.module
    ? []
    : [{ required: true, whitespace: true, message: '请输入按钮文字' }]),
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
  slotBlocked.value = true;
  selectFormBot(bot);
  saveError.value = '';
}

function assignSlot(slot: ReturnType<typeof nextButtonSlot>) {
  slotBlocked.value = !slot;
  if (slot) Object.assign(form, slot);
}

function openCreate(preset?: {
  module: TelegramBotButtonModule;
  parent?: TelegramBotButton;
  text?: string;
}) {
  const bot = selectedBot.value;
  if (!auth.can('buttons.manage') || !bot || buttonsBusy.value) return;
  if (
    preset?.parent &&
    (preset.parent.bot !== bot.value ||
      !preset.parent.module ||
      preset.parent.url)
  )
    return;
  actionError.value = '';
  editingButton.value = undefined;
  selectFormBot(bot);
  Object.assign(form, buttonDefaults);
  addingPreset.value = !!preset;
  slotBlocked.value = !!preset;
  presetParent.value = preset?.parent;
  if (preset) {
    form.module = preset.module;
    form.parent = preset.parent?.id ?? null;
    suggestedText.value = preset.text || buttonModules[preset.module].label;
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
  addingPreset.value = false;
  slotBlocked.value = false;
  presetParent.value = undefined;
  selectFormBot(selectedBot.value);
  editingButton.value = draft.button;
  Object.assign(form, draft.form);
  saveError.value = draft.error;
}

async function openCloneKeyboard() {
  const bot = selectedBot.value?.value;
  if (
    !auth.can('buttons.manage') ||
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
    if (!keys || scope !== routeRequest) return;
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
  addingPreset.value = false;
  slotBlocked.value = false;
  presetParent.value = undefined;
  void loadPresets();
  selectFormBot(selectedBot.value);
  Object.assign(form, {
    callback_text: record.callback_text ?? '',
    enabled: record.enabled,
    module: record.module ?? '',
    parent: record.parent ?? null,
    placement: record.placement ?? 'inline',
    position: record.position,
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
      row: form.row,
      submenu: form.submenu,
      text: form.text.trim() || selectedModule.value.label,
      url: form.module ? '' : form.url.trim(),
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
              v-if="auth.can('buttons.manage') && visibilityBot?.clone_enabled"
              :disabled="!selectedBot || buttonsBusy || loading"
              :loading="checkingKeyboard"
              @click="openCloneKeyboard"
            >
              添加克隆键盘
            </Button>
            <Button
              v-if="auth.can('buttons.manage')"
              :disabled="!selectedBot || buttonsBusy"
              @click="openCreate({ module: 'menu' })"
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
            <Tag :color="record.enabled ? 'success' : 'default'">
              {{ record.enabled ? '已启用' : '已停用' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'actions'">
            <Space v-if="auth.can('buttons.manage')">
              <Button
                v-if="record.module && !record.url"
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

    <Modal
      v-if="auth.can('buttons.manage')"
      :open="modalOpen"
      centered
      :body-style="{ maxHeight: 'calc(100dvh - 160px)', overflowY: 'auto' }"
      :closable="!saving"
      :mask-closable="!saving"
      :cancel-button-props="{ disabled: saving }"
      :confirm-loading="saving"
      :ok-button-props="{ disabled: !formBot || slotBlocked }"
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
        <p v-if="addingPreset" class="mb-4">
          选择自定义菜单或已有功能。保存后可继续添加下级，也可更换上级。
          <span v-if="sourceDraft">原按钮草稿需另行保存。</span>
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
          :auto-place="addingPreset || slotBlocked"
          :bot="formBot.value"
          :editing="editingButton"
          :parent-text="presetParent?.text ?? editingButton?.parent_text"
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
          <FormItem label="按钮类型" name="module" :extra="selectedModule.hint">
            <Select
              v-model:value="form.module"
              :list-height="expandedModuleList ? 380 : 256"
              :options="addingPreset ? presetOptions : moduleOptions"
              :virtual="false"
              option-filter-prop="label"
              show-search
              @change="changeModule(form.module)"
            />
          </FormItem>
        </div>
        <FormItem
          label="按钮文字"
          name="text"
          :extra="isKeyboard ? keyboardHint : undefined"
          :rules="textRules"
        >
          <Input
            v-model:value="form.text"
            :maxlength="64"
            :placeholder="
              form.module ? selectedModule.label : '例如：打开帮助中心'
            "
            show-count
          />
        </FormItem>
        <FormItem
          v-if="!form.module"
          label="链接"
          name="url"
          :extra="
            isKeyboard
              ? '点击后，机器人会回复此链接。'
              : '消息中的链接按钮直接打开网址，不触发机器人回复。'
          "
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
        <FormItem
          v-if="supportsCallback"
          label="回调文案"
          name="callback_text"
          :extra="callbackHint"
          :rules="callbackRules"
        >
          <Input.TextArea
            v-model:value="form.callback_text"
            :auto-size="{ minRows: 3, maxRows: 7 }"
            :maxlength="4096"
            placeholder="用户点击按钮后收到的回复，留空使用默认文案"
            show-count
          />
        </FormItem>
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
            !(
              editingButton?.module === form.module &&
              editingButton?.submenu_presets
            )
          "
          class="mb-4"
          type="warning"
          message="按钮预设加载失败"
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
