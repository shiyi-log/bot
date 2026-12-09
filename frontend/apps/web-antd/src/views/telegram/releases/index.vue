<script lang="ts" setup>
import { Button, Card } from 'ant-design-vue';

import ManagementPage from '../components/management-page.vue';
</script>

<template>
  <ManagementPage
    description="Docker 托管实例可通过 Fuwu 在线升级和回退版本。"
    title="版本管理"
  >
    <Card>
      <div class="release-entry">
        <p>请使用 Django 超级管理员账号登录版本操作台。</p>
        <Button href="/operator/releases/" type="primary">打开版本管理</Button>
      </div>
    </Card>
  </ManagementPage>
</template>

<style scoped>
.release-entry {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 1rem;
  align-items: center;
  justify-content: space-between;
}

.release-entry p {
  margin: 0;
  color: var(--management-secondary);
}
</style>
