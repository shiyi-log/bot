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
import { useAuthStore } from '#/store';

import ManagementPage from '../components/management-page.vue';

const auth = useAuthStore();
const canManageContent = computed(
  () =>
    auth.can('directory.read') &&
    auth.can('settings.manage') &&
    auth.moduleEnabled('directory') &&
    auth.moduleEnabled('accounts') &&
    auth.moduleEnabled('bark'),
);

// 两个接口独立加载。undefined 表示尚未返回，null 表示读取失败。
const overview = shallowRef<null | PrivateNoticeOverview>();
const bots = shallowRef<null | TelegramBot[]>();
const copied = shallowRef(false);
let disposed = false;

const barkChannel = computed<PrivateNoticeChannel | undefined>(() =>
  overview.value?.channels.find((channel) => channel.channel === 'bark'),
);
const activeBots = computed(
  () => bots.value?.filter((bot) => bot.enabled && bot.username) ?? [],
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
        if (
          expectedCount !== undefined &&
          page > Math.ceil(expectedCount / 100)
        ) {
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
    }
  }
  throw new Error('Bot 列表分页响应不完整。');
}

onMounted(async () => {
  const result = await getPrivateNoticeOverviewApi().catch(() => null);
  if (!disposed) overview.value = result;
});
onMounted(async () => {
  const result = await loadActiveBots().catch(() => null);
  if (!disposed) bots.value = result;
});
onUnmounted(() => {
  disposed = true;
});
</script>

<template>
  <ManagementPage
    description="Bark 设备由本人在 Telegram Bot 私聊中管理。个人私聊提醒和秘书模式分别设置。"
    title="Bark 通知"
  >
    <Card :aria-busy="bots === undefined" class="bark-entry-card">
      <template #title>
        <div class="management-toolbar">
          <h2 class="text-base font-semibold">设备设置入口</h2>
          <Tag
            v-if="overview"
            :color="overview.bark_worker_enabled ? 'blue' : 'default'"
          >
            {{
              overview.bark_worker_enabled
                ? '个人 Bark 推送开关已开启'
                : '个人 Bark 推送开关已关闭'
            }}
          </Tag>
          <Tag v-else-if="overview === null">个人 Bark 推送状态不可用</Tag>
        </div>
      </template>

      <Alert
        message="设备密钥不会在后台展示或保存为可读文本。请勿将密钥发给客服或发送到群聊。"
        show-icon
        type="info"
      />

      <section class="bark-steps" aria-label="Bark 设置步骤">
        <p>1. 打开 Bot 私聊，发送 <code>/bark</code>，点击「设置设备密钥」。</p>
        <p>
          2. 在 10 分钟内直接以纯文本发送设备密钥或官方 Bark
          链接，请勿转发消息。
        </p>
        <p>3. 在 Bot 返回的菜单中测试、暂停、恢复或解除设备绑定。</p>
        <p v-if="auth.moduleEnabled('accounts') && auth.moduleEnabled('bark')">
          4. 要接收个人私聊提醒，请在后台登录同一 Telegram 账号，再到
          <code>/bark</code> 开启私聊提醒，选择「推送内容」。
        </p>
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

      <p v-if="canManageContent" class="bark-status-note">
        在用户列表打开对应用户的「通知参数」，即可设置「Bark 私聊推送内容」。
        若要显示更多信息，须由本人在 <code>/bark</code> 中确认。
        <RouterLink
          v-if="bots !== undefined && !activeBots.length"
          class="text-primary underline"
          :to="{ name: 'TelegramUsers' }"
        >
          前往用户列表
        </RouterLink>
      </p>
      <div v-if="activeBots.length" class="bark-bot-list">
        <div v-for="bot in activeBots" :key="bot.id" class="bark-bot-row">
          <div class="bark-bot-name">
            <strong>{{ bot.name }}</strong>
            <span v-if="bot.username" class="bark-bot-username">
              @{{ bot.username.replace(/^@/, '') }}
            </span>
          </div>
          <div class="management-toolbar-actions">
            <RouterLink
              v-if="canManageContent"
              :to="{ name: 'TelegramUsers', query: { bot: String(bot.id) } }"
              :aria-label="'设置 ' + bot.name + ' 的私聊推送内容'"
            >
              设置推送内容
            </RouterLink>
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
      </div>
      <Alert
        v-else-if="bots === null"
        class="mt-4"
        message="无法读取 Bot 列表，请刷新页面重试。"
        show-icon
        type="error"
      />
      <Empty
        v-else-if="bots"
        description="没有已同步用户名的启用 Bot，请先在机器人管理中确认 Bot 身份。"
      />
    </Card>

    <Card :aria-busy="overview === undefined" class="mt-5">
      <template #title>
        <div class="management-toolbar">
          <h2 class="text-base font-semibold">秘书模式 Bark 投递状态</h2>
          <Tag
            v-if="overview"
            :color="overview.bark_network_enabled ? 'blue' : 'default'"
          >
            {{
              overview.bark_network_enabled
                ? '秘书模式 Bark 网络已开启'
                : '秘书模式 Bark 网络已关闭'
            }}
          </Tag>
        </div>
      </template>
      <div v-if="barkChannel" class="bark-status-grid">
        <div>
          <span>已启用绑定</span>
          <strong>{{ barkChannel.enabled }}</strong>
        </div>
        <div>
          <span>待投递</span>
          <strong>{{ barkChannel.pending }}</strong>
        </div>
        <div>
          <span>近 24 小时成功</span>
          <strong>{{ barkChannel.sent_24h }}</strong>
        </div>
        <div>
          <span>近 24 小时失败</span>
          <strong>{{ barkChannel.failed_24h }}</strong>
        </div>
      </div>
      <Alert
        v-else-if="overview !== undefined"
        message="无法读取 Bark 状态，请确认秘书模式已启用并刷新页面。"
        show-icon
        type="error"
      />
      <p class="bark-status-note">
        统计仅涵盖秘书模式的 Bark 渠道，不含个人设备绑定和个人推送。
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

.bark-bot-name {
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
