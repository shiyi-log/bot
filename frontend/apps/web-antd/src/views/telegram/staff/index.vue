<script lang="ts" setup>
import type { FormInstance, TableColumnsType } from 'ant-design-vue';

import type { StaffMember, StaffPayload } from '#/api/staff';

import { computed, onMounted, reactive, ref, shallowRef } from 'vue';
import { RouterLink } from 'vue-router';

import { LOGIN_PATH } from '@vben/constants';

import {
  Alert,
  Button,
  Card,
  Form,
  FormItem,
  Input,
  Modal,
  Popconfirm,
  Select,
  SelectOption,
  Space,
  Table,
  Tag,
  message,
} from 'ant-design-vue';

import { botApiErrorMessage } from '#/api/bot-api-error';
import {
  createStaffApi,
  deactivateStaffApi,
  getStaffApi,
  STAFF_ROLES,
  updateStaffApi,
} from '#/api/staff';
import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';

const auth = useAuthStore();
const allowed = computed(() => auth.can('staff.manage'));
const localAccess = computed(() => auth.session?.local_access === true);
const hasActiveSuperuser = shallowRef<boolean>();
const rows = shallowRef<StaffMember[]>([]);
const loading = ref(false);
const error = ref('');
const modalOpen = ref(false);
const saving = ref(false);
const editing = shallowRef<StaffMember>();
const formRef = ref<FormInstance>();
const form = reactive<StaffPayload>({ username: '', name: '', email: '', password: '', roles: [] });

const columns: TableColumnsType<StaffMember> = [
  { title: '用户名', dataIndex: 'username', key: 'username', width: 180 },
  { title: '姓名', dataIndex: 'name', key: 'name', width: 150 },
  { title: '角色', dataIndex: 'roles', key: 'roles', width: 310 },
  { title: '状态', dataIndex: 'is_active', key: 'is_active', width: 100 },
  { title: '操作', key: 'action', fixed: 'right', width: 180 },
];

async function load() {
  if (!allowed.value) return;
  loading.value = true;
  error.value = '';
  try {
    const data = await getStaffApi({ page: 1, page_size: 100 });
    rows.value = data.results;
    hasActiveSuperuser.value = data.has_active_superuser;
  } catch (cause) {
    error.value = botApiErrorMessage(cause, '无法读取员工列表。');
  } finally {
    loading.value = false;
  }
}

function openCreate() {
  editing.value = undefined;
  Object.assign(form, {
    username: '',
    name: '',
    email: '',
    password: '',
    roles: [],
  });
  modalOpen.value = true;
}

function openEdit(member: StaffMember) {
  editing.value = member;
  Object.assign(form, {
    username: member.username,
    name: member.name,
    email: member.email,
    password: '',
    roles: [...member.roles],
  });
  modalOpen.value = true;
}

async function save() {
  await formRef.value?.validate();
  saving.value = true;
  try {
    const payload = { ...form };
    if (!payload.password) delete payload.password;
    if (editing.value) {
      await updateStaffApi(editing.value.id, payload);
    } else {
      await createStaffApi(payload);
    }
    modalOpen.value = false;
    message.success(editing.value ? '员工信息已保存。' : '员工已创建。');
    await load();
  } catch (cause) {
    message.error(botApiErrorMessage(cause, '保存员工失败，请核对后重试。'));
  } finally {
    saving.value = false;
  }
}

async function deactivate(member: StaffMember) {
  try {
    await deactivateStaffApi(member.id);
    message.success('员工已停用。');
    await load();
  } catch (cause) {
    message.error(botApiErrorMessage(cause, '停用员工失败，请刷新后重试。'));
  }
}

onMounted(load);
</script>

<template>
  <ManagementPage title="员工与权限" description="创建和停用后台员工，并分配可用的后台角色。">
    <Alert
      v-if="allowed && localAccess && !loading && !error && hasActiveSuperuser !== undefined"
      class="mb-4"
      show-icon
      :type="hasActiveSuperuser ? 'info' : 'warning'"
    >
      <template #message>
        {{ hasActiveSuperuser ? '修改网络设置需要登录超级管理员账号' : '创建首个超级管理员' }}
      </template>
      <template #description>
        <template v-if="!hasActiveSuperuser">
          当前没有可用的员工超级管理员。请在项目根目录使用当前开发数据库运行
          <code class="break-words">uv run --locked python manage.py createsuperuser</code>，
          按提示设置用户名和密码，完成后刷新页面。
        </template>
        <template v-else>
          本地开发身份只能查看超级管理员。普通角色不能授予超级管理员权限。
          <RouterLink
            :to="{ path: LOGIN_PATH, query: { redirect: '/admin/settings?tab=network' } }"
          >
            登录超级管理员并前往网络调用
          </RouterLink>
        </template>
      </template>
    </Alert>
    <Card v-if="allowed">
      <template #title>
        <div class="management-toolbar">
          <h2 class="text-base font-semibold">员工列表</h2>
          <Button type="primary" @click="openCreate">新增员工</Button>
        </div>
      </template>
      <p v-if="error" class="text-red-500">{{ error }}</p>
      <Table :columns="columns" :data-source="rows" :loading="loading" row-key="id" :pagination="false">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'roles'">
            <Tag v-if="record.is_superuser" color="purple">超级管理员</Tag>
            <Tag v-for="role in record.roles" :key="role" color="blue">{{ role }}</Tag>
            <span v-if="!record.is_superuser && !record.roles.length">未分配</span>
          </template>
          <template v-else-if="column.key === 'is_active'">
            <Tag :color="record.is_active ? 'success' : 'default'">
              {{ record.is_active ? '启用' : '停用' }}
            </Tag>
          </template>
          <template v-else-if="column.key === 'action'">
            <span v-if="record.is_superuser && localAccess">只读</span>
            <Space v-else>
              <Button size="small" @click="openEdit(record as StaffMember)">编辑</Button>
              <Popconfirm
                v-if="record.is_active && !record.is_superuser"
                title="确认停用这名员工？"
                ok-text="确认停用"
                cancel-text="取消"
                @confirm="deactivate(record as StaffMember)"
              >
                <Button danger size="small">停用</Button>
              </Popconfirm>
            </Space>
          </template>
        </template>
      </Table>
    </Card>
    <Card v-else><p>当前账号无权管理员工。</p></Card>
    <Modal
      v-model:open="modalOpen"
      :confirm-loading="saving"
      :title="editing ? '编辑员工' : '新增员工'"
      @ok="save"
    >
      <Form ref="formRef" :model="form" layout="vertical">
        <FormItem
          label="用户名"
          name="username"
          :rules="[{ required: true, message: '请输入用户名。' }]"
          :disabled="Boolean(editing)"
        >
          <Input v-model:value="form.username" :disabled="Boolean(editing)" />
        </FormItem>
        <FormItem label="姓名" name="name">
          <Input v-model:value="form.name" />
        </FormItem>
        <FormItem label="邮箱" name="email">
          <Input v-model:value="form.email" />
        </FormItem>
        <FormItem
          label="密码"
          name="password"
          :rules="editing ? [] : [{ required: true, min: 10, message: '新密码至少 10 位。' }]"
        >
          <Input.Password
            v-model:value="form.password"
            :placeholder="editing ? '留空则保持原密码' : '至少 10 位'"
          />
        </FormItem>
        <FormItem label="角色" name="roles">
          <Select v-model:value="form.roles" mode="multiple" placeholder="请选择角色">
            <SelectOption v-for="role in STAFF_ROLES" :key="role" :value="role">
              {{ role }}
            </SelectOption>
          </Select>
        </FormItem>
      </Form>
    </Modal>
  </ManagementPage>
</template>
