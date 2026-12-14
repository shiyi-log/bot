<script lang="ts" setup>
import { Alert, Button } from 'ant-design-vue';

defineProps<{
  dirty: boolean;
  label: string;
  status?: 'error' | 'saved' | 'saving' | 'thresholdMismatch';
}>();
</script>

<template>
  <div class="mt-4 flex flex-wrap items-center justify-end gap-3">
    <Alert
      v-if="status === 'thresholdMismatch'"
      message="后端未确认新的资源阈值，请刷新后核对。"
      show-icon
      type="warning"
    />
    <Alert
      v-else-if="status === 'error'"
      message="设置保存失败。修改仍在表单中，请重试。"
      show-icon
      type="error"
    />
    <span v-else-if="status === 'saved' && !dirty" role="status">
      设置已保存
    </span>
    <Button
      :aria-label="label"
      :disabled="!dirty || status === 'saving'"
      :loading="status === 'saving'"
      html-type="submit"
      type="primary"
    >
      保存设置
    </Button>
  </div>
</template>
