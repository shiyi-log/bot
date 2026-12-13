<script setup lang="ts">
import type { TelegramButtonSubmenu } from '#/api/telegram-bots';

import { computed } from 'vue';

import {
  Button,
  FormItemRest,
  Input,
  InputNumber,
  Switch,
} from 'ant-design-vue';

import { submenuError } from './submenu-validation';

const { presets } = defineProps<{ presets: TelegramButtonSubmenu }>();
const value = defineModel<TelegramButtonSubmenu>('value', { required: true });

const entries = computed(() =>
  Object.entries(presets)
    .map(([key, preset]) => ({ key, preset, item: value.value[key] ?? preset }))
    .toSorted(
      (a, b) =>
        a.preset.row - b.preset.row || a.preset.position - b.preset.position,
    ),
);
const enabledCount = computed(
  () => entries.value.filter(({ item }) => item.enabled).length,
);
const error = computed(() => submenuError(presets, value.value));
const modified = computed(() => Object.keys(value.value).length > 0);

function update(key: string, patch: Partial<TelegramButtonSubmenu[string]>) {
  const preset = presets[key];
  if (!preset) return;
  const item = { ...(value.value[key] ?? preset), ...patch };
  const next = { ...value.value };
  // 清除和预设完全相同的覆盖项，未修改的功能继续跟随服务端预设。
  if (
    item.text === preset.text &&
    item.row === preset.row &&
    item.position === preset.position &&
    item.enabled === preset.enabled
  ) {
    delete next[key];
  } else {
    next[key] = item;
  }
  value.value = next;
}
</script>

<template>
  <details v-if="entries.length > 0" class="submenu">
    <summary>
      二级按钮
      <span class="submenu-count">
        已启用 {{ enabledCount }} / {{ entries.length }}
      </span>
    </summary>
    <FormItemRest>
      <div class="submenu-body">
        <div class="submenu-toolbar">
          <span>至少启用一个按钮，行列位置不能重复。</span>
          <Button
            :disabled="!modified || undefined"
            html-type="button"
            size="small"
            type="link"
            @click="value = {}"
          >
            恢复预设
          </Button>
        </div>
        <div class="submenu-grid submenu-heading" aria-hidden="true">
          <span>预设功能</span>
          <span>按钮文字</span>
          <span>行号</span>
          <span>列号</span>
          <span>启用</span>
        </div>
        <div
          v-for="{ key, preset, item } in entries"
          :key="key"
          class="submenu-grid submenu-item"
        >
          <span class="submenu-label">{{ preset.text }}</span>
          <Input
            :aria-label="`${preset.text}的按钮文字`"
            :placeholder="preset.text"
            :value="item.text"
            @update:value="(text) => update(key, { text })"
          />
          <div class="submenu-coordinate">
            <span>行号</span>
            <InputNumber
              :aria-label="`${preset.text}的行号`"
              :max="20"
              :min="1"
              :precision="0"
              :value="item.row"
              @update:value="(row) => update(key, { row: Number(row) })"
            />
          </div>
          <div class="submenu-coordinate">
            <span>列号</span>
            <InputNumber
              :aria-label="`${preset.text}的列号`"
              :max="8"
              :min="1"
              :precision="0"
              :value="item.position"
              @update:value="
                (position) => update(key, { position: Number(position) })
              "
            />
          </div>
          <Switch
            :aria-label="`启用${preset.text}`"
            :checked="item.enabled"
            :disabled="(item.enabled && enabledCount === 1) || undefined"
            @update:checked="(enabled) => update(key, { enabled: !!enabled })"
          />
        </div>
      </div>
    </FormItemRest>
    <p v-if="error" class="ant-form-item-explain-error" role="alert">
      {{ error }}
    </p>
  </details>
</template>

<style scoped>
.submenu {
  padding: 0 0.75rem;
  margin-block-end: 1rem;
  container-type: inline-size;
  border: 1px solid var(--bot-border);
  border-radius: 0.75rem;
}

.submenu summary {
  padding-block: 0.75rem;
  font-weight: 600;
  cursor: pointer;
}

.submenu-count {
  float: right;
  color: var(--bot-accent);
}

.submenu-body {
  padding-block-end: 0.75rem;
}

.submenu-toolbar,
.submenu-heading,
.submenu-coordinate span {
  font-size: 0.8125rem;
  color: var(--bot-muted);
}

.submenu-toolbar {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  justify-content: space-between;
  margin-block-end: 0.5rem;
}

.submenu-grid {
  display: grid;
  grid-template-columns: 6rem minmax(0, 1fr) 4.125rem 4.125rem 2.75rem;
  gap: 0.5rem;
  align-items: center;
}

.submenu-label {
  overflow-wrap: anywhere;
}

.submenu-item {
  margin-block-start: 0.5rem;
}

.submenu-coordinate :deep(.ant-input-number) {
  width: 100%;
}

.submenu-coordinate span {
  display: none;
}

@container (max-width: 27rem) {
  .submenu-heading {
    display: none;
  }

  .submenu-item {
    grid-template-columns: repeat(2, minmax(0, 1fr)) 2.75rem;
    padding-block-start: 0.5rem;
    border-block-start: 1px solid var(--bot-border);
  }

  .submenu-label {
    grid-column: 1 / 3;
  }

  .submenu-item > :deep(.ant-switch) {
    grid-area: 1 / 3;
  }

  .submenu-item > :deep(.ant-input) {
    grid-column: 1 / -1;
  }

  .submenu-coordinate {
    display: flex;
    grid-column: span 1;
    gap: 0.375rem;
    align-items: center;
  }

  .submenu-coordinate span {
    display: inline;
    flex-shrink: 0;
  }
}
</style>
