<script setup lang="ts">
import { Button } from 'ant-design-vue';

import ManagementPage from '../components/management-page.vue';
</script>

<template>
  <ManagementPage
    description="核对链上到账记录与申请人归属后，处理待审核的商城充值申请。"
    title="商城充值审核"
  >
    <Button href="/admin/botcore/shoprechargerequest/" type="primary">
      打开充值申请审核
    </Button>
  </ManagementPage>
</template>
