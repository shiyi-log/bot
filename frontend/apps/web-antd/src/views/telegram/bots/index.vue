<script lang="ts" setup>
import type { TelegramBot, TelegramBotPayload } from '#/api/telegram';
import type {
  FormInstance,
  TableColumnsType,
  TablePaginationConfig,
} from 'ant-design-vue';

import { computed, onMounted, reactive, ref } from 'vue';
import { useRouter } from 'vue-router';

import { Page } from '@vben/common-ui';

import {
  Alert,
  Button,
  Card,
  Checkbox,
  Form,
  FormItem,
  Input,
  Modal,
  Popconfirm,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  message,
} from 'ant-design-vue';
import dayjs from 'dayjs';

import {
  createTelegramBotApi,
  cloneTelegramBotApi,
  deleteTelegramBotApi,
  getTelegramBotsApi,
  updateTelegramBotApi,
} from '#/api/telegram';

const router = useRouter();
const loading = ref(false);
const saving = ref(false);
const modalOpen = ref(false);
const editingId = ref<null | number>(null);
const keyword = ref('');
const enabledFilter = ref<'' | 'disabled' | 'enabled'>('');
const items = ref<TelegramBot[]>([]);
const formRef = ref<FormInstance>();
const tokenInput = ref('');
const clearStoredToken = ref(false);
const pagination = reactive({ page: 1, pageSize: 20, total: 0 });
const form = reactive<TelegramBotPayload>({
  clone_enabled: true,
  enabled: false,
  name: '',
  telegram_id: null,
  username: '',
  welcome_enabled: true,
  welcome_message: '欢迎 {first_name} 加入 {group_title}！',
});

const modalTitle = computed(() =>
  editingId.value ? '编辑机器人' : '新增机器人',
);
const editingBot = computed(() =>
  items.value.find((bot) => bot.id === editingId.value),
);
const columns: TableColumnsType<TelegramBot> = [
  { title: '名称', dataIndex: 'name', key: 'name', fixed: 'left', width: 180 },
  { title: '用户名', dataIndex: 'username', key: 'username', width: 170 },
  {
    title: 'Telegram ID',
    dataIndex: 'telegram_id',
    key: 'telegram_id',
    width: 180,
  },
  {
    title: '机器人令牌',
    dataIndex: 'credential_configured',
    key: 'credential_configured',
    width: 150,
  },
  { title: '运行状态', dataIndex: 'enabled', key: 'enabled', width: 110 },
  {
    title: '欢迎消息',
    dataIndex: 'welcome_enabled',
    key: 'welcome_enabled',
    width: 110,
  },
  {
    title: '克隆权限',
    dataIndex: 'clone_enabled',
    key: 'clone_enabled',
    width: 110,
  },
  {
    title: '按钮数',
    dataIndex: 'button_count',
    key: 'button_count',
    width: 90,
  },
  { title: '更新时间', dataIndex: 'updated_at', key: 'updated_at', width: 180 },
  { title: '操作', key: 'actions', fixed: 'right', width: 260 },
];

async function loadData() {
  loading.value = true;
  try {
    const result = await getTelegramBotsApi({
      enabled:
        enabledFilter.value === ''
          ? undefined
          : enabledFilter.value === 'enabled',
      page: pagination.page,
      page_size: pagination.pageSize,
      search: keyword.value.trim(),
    });
    items.value = result.results;
    pagination.total = result.count;
  } finally {
    loading.value = false;
  }
}

function openCreate() {
  resetTokenForm();
  editingId.value = null;
  Object.assign(form, {
    clone_enabled: true,
    enabled: false,
    name: '',
    telegram_id: null,
    username: '',
    welcome_enabled: true,
    welcome_message: '欢迎 {first_name} 加入 {group_title}！',
  });
  formRef.value?.clearValidate();
  modalOpen.value = true;
}

function openEdit(record: Record<string, any>) {
  resetTokenForm();
  editingId.value = record.id;
  Object.assign(form, {
    clone_enabled: record.clone_enabled,
    enabled: record.enabled,
    name: record.name,
    telegram_id:
      record.telegram_id === null ? null : String(record.telegram_id),
    username: record.username,
    welcome_enabled: record.welcome_enabled,
    welcome_message: record.welcome_message,
  });
  formRef.value?.clearValidate();
  modalOpen.value = true;
}

function tokenStatus(
  configured: boolean,
  source: TelegramBot['credential_source'],
) {
  if (source === 'stored') {
    return configured ? '已保存' : '已保存，当前不可用';
  }
  return configured ? '使用环境变量' : '未配置';
}

function resetTokenForm() {
  tokenInput.value = '';
  clearStoredToken.value = false;
}

async function saveBot() {
  if (saving.value) return;
  saving.value = true;
  try {
    await formRef.value?.validate();
    const telegramId = String(form.telegram_id ?? '').trim();
    const token = tokenInput.value.trim();
    const payload: TelegramBotPayload = {
      clone_enabled: form.clone_enabled,
      enabled: form.enabled,
      name: form.name.trim(),
      telegram_id: telegramId || null,
      username: form.username.trim().replace(/^@/, ''),
      welcome_enabled: form.welcome_enabled,
      welcome_message: form.welcome_message.trim(),
    };
    if (clearStoredToken.value) {
      payload.token = '';
    } else if (token) {
      payload.token = token;
    }
    if (editingId.value) {
      await updateTelegramBotApi(editingId.value, payload);
    } else {
      await createTelegramBotApi(payload);
    }
    message.success(editingId.value ? '机器人已更新' : '机器人已创建');
    resetTokenForm();
    modalOpen.value = false;
    await loadData();
  } catch {
    // 表单和请求拦截器已提示错误，避免向控制台抛出可能带令牌的请求对象。
  } finally {
    saving.value = false;
  }
}

async function removeBot(id: number) {
  await deleteTelegramBotApi(id);
  message.success('机器人已删除');
  if (items.value.length === 1 && pagination.page > 1) pagination.page -= 1;
  await loadData();
}

async function cloneBot(record: Record<string, any>) {
  await cloneTelegramBotApi(record.id, { billing_plan: 'standard' });
  message.success('机器人已克隆，默认停用且未复制令牌配置');
  await loadData();
}

function openButtons(bot: Record<string, any>) {
  router.push({
    path: '/admin/telegram-buttons',
    query: { bot: String(bot.id) },
  });
}

function search() {
  pagination.page = 1;
  loadData();
}

function resetFilters() {
  keyword.value = '';
  enabledFilter.value = '';
  pagination.page = 1;
  loadData();
}

function handleTableChange(next: TablePaginationConfig) {
  pagination.page = next.current || 1;
  pagination.pageSize = next.pageSize || 20;
  loadData();
}

function formatDate(value: string) {
  return dayjs(value).format('YYYY-MM-DD HH:mm:ss');
}

onMounted(loadData);
</script>

<template>
  <Page
    description="每个机器人独立配置运行状态、令牌和欢迎消息"
    title="机器人管理"
  >
    <Card>
      <template #title>
        <div class="flex flex-wrap items-center justify-between gap-3">
          <span>机器人列表</span>
          <Space wrap>
            <Select
              v-model:value="enabledFilter"
              allow-clear
              placeholder="运行状态"
              style="width: 130px"
              @change="search"
            >
              <Select.Option value="enabled">已启用</Select.Option>
              <Select.Option value="disabled">已停用</Select.Option>
            </Select>
            <Input.Search
              v-model:value="keyword"
              allow-clear
              enter-button="搜索"
              placeholder="搜索名称、用户名或 Telegram ID"
              style="width: 320px"
              @search="search"
            />
            <Button @click="resetFilters">重置</Button>
            <Button @click="loadData">刷新</Button>
            <Button type="primary" @click="openCreate">新增机器人</Button>
          </Space>
        </div>
      </template>
      <Table
        :columns="columns"
        :data-source="items"
        :loading="loading"
        :pagination="{
          current: pagination.page,
          pageSize: pagination.pageSize,
          total: pagination.total,
          showSizeChanger: true,
          showTotal: (total: number) => `共 ${total} 条`,
        }"
        row-key="id"
        :scroll="{ x: 1550 }"
        sticky
        @change="handleTableChange"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'username'">
            {{ record.username ? `@${record.username}` : '-' }}
          </template>
          <template v-else-if="column.key === 'telegram_id'">
            {{ record.telegram_id ?? '-' }}
          </template>
          <template v-else-if="column.key === 'credential_configured'">
            <Tag :color="record.credential_configured ? 'success' : 'warning'">
              {{
                tokenStatus(
                  record.credential_configured,
                  record.credential_source,
                )
              }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'enabled'">
            <Tag :color="record.enabled ? 'success' : 'default'">
              {{ record.enabled ? '已启用' : '已停用' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'welcome_enabled'">
            <Tag :color="record.welcome_enabled ? 'processing' : 'default'">
              {{ record.welcome_enabled ? '发送' : '关闭' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'clone_enabled'">
            <Tag :color="record.clone_enabled ? 'processing' : 'default'">
              {{ record.clone_enabled ? '允许' : '禁止' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'button_count'">
            <Button size="small" type="link" @click="openButtons(record)">
              {{ record.button_count }}
            </Button>
          </template>
          <template v-else-if="column.key === 'updated_at'">
            {{ formatDate(record.updated_at) }}
          </template>
          <template v-else-if="column.key === 'actions'">
            <Space>
              <Button size="small" type="link" @click="openEdit(record)"
                >编辑</Button
              >
              <Popconfirm
                v-if="record.clone_enabled"
                title="复制欢迎配置和按钮并创建一个停用机器人？"
                @confirm="cloneBot(record)"
              >
                <Button size="small" type="link">克隆</Button>
              </Popconfirm>
              <Button size="small" type="link" @click="openButtons(record)"
                >按钮</Button
              >
              <Popconfirm
                title="删除机器人会同时删除它的按钮配置，确认继续？"
                @confirm="removeBot(record.id)"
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
      :after-close="resetTokenForm"
      :cancel-button-props="{ disabled: saving }"
      :closable="!saving"
      :confirm-loading="saving"
      :keyboard="!saving"
      :mask-closable="!saving"
      :title="modalTitle"
      ok-text="保存"
      width="680px"
      @ok="saveBot"
    >
      <Form ref="formRef" :disabled="saving" :model="form" layout="vertical">
        <FormItem
          label="名称"
          name="name"
          :rules="[{ required: true, message: '请输入机器人名称' }]"
        >
          <Input
            v-model:value="form.name"
            :maxlength="128"
            placeholder="例如：主服务机器人"
          />
        </FormItem>
        <FormItem label="用户名" name="username">
          <Input
            v-model:value="form.username"
            :maxlength="64"
            placeholder="不含或包含 @ 均可"
          />
        </FormItem>
        <FormItem label="Telegram ID" name="telegram_id">
          <Input
            :value="form.telegram_id ?? ''"
            placeholder="可选，使用文本输入避免 64 位精度丢失"
            @update:value="form.telegram_id = $event || null"
          />
        </FormItem>
        <FormItem html-for="telegram-bot-token" label="机器人令牌">
          <Input.Password
            id="telegram-bot-token"
            v-model:value="tokenInput"
            :disabled="clearStoredToken"
            :visibility-toggle="false"
            autocomplete="new-password"
            :placeholder="
              editingBot
                ? '输入新令牌，留空则保留当前配置'
                : '粘贴 BotFather 提供的令牌（可选）'
            "
          />
          <div v-if="editingBot" class="mt-2">
            <Tag
              :color="editingBot.credential_configured ? 'success' : 'warning'"
            >
              {{
                tokenStatus(
                  editingBot.credential_configured,
                  editingBot.credential_source,
                )
              }}
            </Tag>
            <Checkbox
              v-if="editingBot.credential_source === 'stored'"
              v-model:checked="clearStoredToken"
            >
              保存时清除已存令牌
            </Checkbox>
          </div>
          <div class="mt-2 text-sm text-gray-500">
            <template v-if="clearStoredToken && editingBot?.token_env_var">
              清除后会使用仍有效的环境变量令牌。
            </template>
            已启动的轮询进程在重启后读取令牌变更。
          </div>
        </FormItem>
        <FormItem label="启用机器人">
          <Switch v-model:checked="form.enabled" />
        </FormItem>
        <FormItem label="发送欢迎消息">
          <Switch v-model:checked="form.welcome_enabled" />
        </FormItem>
        <FormItem label="允许克隆">
          <Switch v-model:checked="form.clone_enabled" />
        </FormItem>
        <FormItem
          label="欢迎消息"
          name="welcome_message"
          :rules="[{ required: true, message: '请输入欢迎消息' }]"
        >
          <Input.TextArea
            v-model:value="form.welcome_message"
            :auto-size="{ minRows: 4, maxRows: 10 }"
            :disabled="!form.welcome_enabled"
            :maxlength="2000"
            placeholder="欢迎 {first_name} 加入 {group_title}！"
            show-count
          />
        </FormItem>
        <Alert
          message="可用变量：{first_name}、{last_name}、{username}、{user_id}、{group_title}、{group_id}"
          show-icon
          type="info"
        />
      </Form>
    </Modal>
  </Page>
</template>
