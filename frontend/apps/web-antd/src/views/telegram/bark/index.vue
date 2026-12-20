<script lang="ts" setup>
import type { TelegramBot } from '#/api/telegram-bots';
import type {
  PrivateNoticeChannel,
  PrivateNoticeOverview,
} from '#/api/private-notices';

import { computed, onMounted, onUnmounted, shallowRef } from 'vue';

import { Copy, ExternalLink } from '@vben/icons';

import { Alert, Button, Card, Empty, Tag, message } from 'ant-design-vue';

import { getTelegramBotsApi } from '#/api/telegram-bots';
import { getPrivateNoticeOverviewApi } from '#/api/private-notices';

import ManagementPage from '../components/management-page.vue';

const overview = shallowRef<PrivateNoticeOverview>();
const bots = shallowRef<TelegramBot[]>([]);
const loading = shallowRef(false);
const failed = shallowRef(false);
const copied = shallowRef(false);
let disposed = false;

const barkChannel = computed<PrivateNoticeChannel | undefined>(() =>
  overview.value?.channels.find((channel) => channel.channel === 'bark'),
);
const activeBots = computed(() =>
  bots.value.filter((bot) => bot.enabled && bot.username),
);

function botUrl(bot: TelegramBot) {
  return 'https://t.me/' + bot.username.replace(/^@/, '');
}

async function copyCommand() {
  try {
    await navigator.clipboard.writeText('/bark');
    copied.value = true;
    message.success('已复制 /bark 命令');
    window.setTimeout(() => {
      copied.value = false;
    }, 1600);
  } catch {
    message.error('复制失败，请手动输入 /bark');
  }
}

async function loadActiveBots(): Promise<TelegramBot[]> {
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const results: TelegramBot[] = [];
      let expectedCount: number | undefined;
      for (let page = 1; ; page++) {
        if (expectedCount !== undefined && page > Math.ceil(expectedCount / 100)) {
          throw new Error('Bot 列表分页响应与总数不一致。');
        }
        const result = await getTelegramBotsApi({
          enabled: true,
          page,
          page_size: 100,
        });
        expectedCount ??= result.count;
        if (expectedCount !== result.count) {
          throw new Error('Bot 列表在分页读取期间发生变化。');
        }
        if (expectedCount > 0 && !result.results.length) {
          throw new Error('Bot 列表分页响应不完整。');
        }
        results.push(...result.results);
        if (results.length > expectedCount) {
          throw new Error('Bot 列表分页响应不完整。');
        }
        if (!result.next) {
          if (results.length !== expectedCount) {
            throw new Error('Bot 列表分页响应不完整。');
          }
          return results;
        }
        if (results.length >= expectedCount) {
          throw new Error('Bot 列表分页响应与总数不一致。');
        }
      }
    } catch (error) {
      if (attempt === 1) throw error;
      console.warn('[BarkPage] Bot 列表首次分页读取失败，准备重试。', error);
    }
  }
  throw new Error('Bot 列表分页响应不完整。');
}

async function load() {
  if (loading.value) return;
  loading.value = true;
  failed.value = false;
  overview.value = undefined;
  bots.value = [];
  try {
    const [noticeResult, botResult] = await Promise.all([
      getPrivateNoticeOverviewApi(),
      loadActiveBots(),
    ]);
    if (disposed) return;
    overview.value = noticeResult;
    bots.value = botResult;
  } catch {
    if (!disposed) {
      failed.value = true;
      overview.value = undefined;
      bots.value = [];
    }
  } finally {
    if (!disposed) loading.value = false;
  }
}

onMounted(load);
onUnmounted(() => {
  disposed = true;
});
</script>

<template>
  <ManagementPage
    description="Bark 设备由本人在 Telegram Bot 私聊中管理，后台只提供安全入口和投递状态。"
    title="Bark 通知"
  >
    <Card :aria-busy="loading" class="bark-entry-card">
      <template #title>
        <div class="management-toolbar">
          <h2 class="text-base font-semibold">设备设置入口</h2>
          <Tag
            v-if="!failed && overview"
            :color="overview.bark_worker_enabled ? 'blue' : 'default'"
          >
            {{
              overview.bark_worker_enabled
                ? 'Bark worker 已开启'
                : 'Bark worker 已关闭'
            }}
          </Tag>
          <Tag v-else-if="failed">状态不可用</Tag>
        </div>
      </template>

      <Alert
        message="设备密钥不会在后台展示或保存为可读文本。请只在本人和 Bot 的私聊中发送绑定命令。"
        show-icon
        type="info"
      />

      <section class="bark-steps" aria-label="Bark 设置步骤">
        <p>1. 打开一个已启用的 Bot 私聊。</p>
        <p>2. 发送 <code>/bark</code> 和 Bark 设备密钥或官方 Bark 链接。</p>
        <p>3. 在 Bot 返回的菜单中测试、暂停、恢复或解除设备绑定。</p>
      </section>

      <div class="bark-command">
        <code>/bark</code>
        <Button size="small" @click="copyCommand">
          <template #icon>
            <Copy :size="14" aria-hidden="true" />
          </template>
          {{ copied ? '已复制' : '复制命令' }}
        </Button>
      </div>

      <div v-if="activeBots.length" class="bark-bot-list">
        <div v-for="bot in activeBots" :key="bot.id" class="bark-bot-row">
          <div>
            <strong>{{ bot.name }}</strong>
            <span v-if="bot.username" class="bark-bot-username">
              @{{ bot.username.replace(/^@/, '') }}
            </span>
          </div>
          <a
            :href="botUrl(bot)"
            rel="noreferrer"
            target="_blank"
            :aria-label="'打开 ' + bot.name + ' 的 Telegram 私聊'"
          >
            <ExternalLink :size="14" aria-hidden="true" />
            打开 Bot 私聊
          </a>
        </div>
      </div>
      <Empty
        v-else-if="!loading"
        description="没有已同步用户名的启用 Bot，请先在机器人管理中确认 Bot 身份。"
      />
    </Card>

    <Card class="mt-5" title="Bark 投递状态">
      <div v-if="!failed" class="bark-status-grid">
        <div>
          <span>已启用绑定</span>
          <strong>{{ barkChannel?.enabled ?? 0 }}</strong>
        </div>
        <div>
          <span>待投递</span>
          <strong>{{ barkChannel?.pending ?? 0 }}</strong>
        </div>
        <div>
          <span>近 24 小时成功</span>
          <strong>{{ barkChannel?.sent_24h ?? 0 }}</strong>
        </div>
        <div>
          <span>近 24 小时失败</span>
          <strong>{{ barkChannel?.failed_24h ?? 0 }}</strong>
        </div>
      </div>
      <Alert
        v-if="failed"
        class="mt-4"
        message="无法读取 Bark 状态，请刷新页面重试。"
        show-icon
        type="error"
      />
      <p class="bark-status-note">
        状态统计不会展示设备密钥、用户身份、聊天正文或接收地址。
      </p>
    </Card>
  </ManagementPage>
</template>

<style scoped>
.bark-steps {
  display: grid;
  gap: 0.55rem;
  margin: 1.25rem 0;
  color: var(--bot-muted, var(--management-secondary));
  line-height: 1.65;
}

.bark-steps p {
  margin: 0;
}

.bark-command {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: center;
  padding: 0.8rem 1rem;
  background: var(--bot-canvas, var(--management-canvas));
  border: 1px solid var(--bot-border, var(--management-divider));
}

.bark-command code {
  color: var(--bot-accent, inherit);
  font-weight: 650;
}

.bark-bot-list {
  display: grid;
  gap: 0.75rem;
  margin-top: 1.25rem;
}

.bark-bot-row {
  display: flex;
  gap: 1rem;
  align-items: center;
  justify-content: space-between;
  padding: 0.8rem 0;
  border-top: 1px solid var(--bot-border, var(--management-divider));
}

.bark-bot-row > div {
  display: grid;
  gap: 0.2rem;
  min-width: 0;
}

.bark-bot-row a {
  display: inline-flex;
  flex: 0 0 auto;
  gap: 0.35rem;
  align-items: center;
  color: var(--bot-accent, inherit);
  font-weight: 600;
  white-space: nowrap;
}

.bark-bot-username,
.bark-status-note {
  color: var(--bot-muted, var(--management-secondary));
  font-size: 0.8125rem;
}

.bark-status-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 1rem;
}

.bark-status-grid > div {
  display: grid;
  gap: 0.3rem;
  min-width: 0;
}

.bark-status-grid span {
  color: var(--bot-muted, var(--management-secondary));
  font-size: 0.8125rem;
}

.bark-status-grid strong {
  font-size: 1.2rem;
  font-variant-numeric: tabular-nums;
}

.bark-status-note {
  margin: 1rem 0 0;
}

@media (max-width: 640px) {
  .bark-bot-row {
    align-items: flex-start;
    flex-direction: column;
  }

  .bark-status-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
