<script setup lang="ts">
import type {
  TelegramBotButtonModule,
  TelegramButtonSubmenu,
} from '#/api/telegram-bots';

import { computed } from 'vue';

import {
  Button,
  FormItemRest,
  Input,
  InputNumber,
  Switch,
} from 'ant-design-vue';

import { submenuGroups } from './submenu-validation';

const { entryModules = {}, presets } = defineProps<{
  entryModules?: Partial<Record<string, TelegramBotButtonModule>>;
  presets: TelegramButtonSubmenu;
}>();
const emit = defineEmits<{
  saveEntry: [
    entry: { key: string; module: TelegramBotButtonModule; text: string },
  ];
}>();
const value = defineModel<TelegramButtonSubmenu>('value', { required: true });

const groups = computed(() =>
  submenuGroups(presets, value.value).map((group) => {
    const enabled = group.entries
      .filter(({ item }) => item.enabled)
      .map(({ item }) => item)
      .toSorted((a, b) => a.row - b.row || a.position - b.position);
    const rows = new Map<number, string[]>();
    for (const item of enabled) {
      const row = rows.get(item.row) ?? [];
      row.push(item.text.trim());
      rows.set(item.row, row);
    }
    const keys = group.entries.map(({ key }) => key);
    return {
      ...group,
      enabledCount: enabled.length,
      keys,
      modified: keys.some((key) => Object.hasOwn(value.value, key)),
      rows: [...rows],
    };
  }),
);

function resetGroup(keys: string[]) {
  const next = { ...value.value };
  for (const key of keys) delete next[key];
  value.value = next;
}

function saveEntry(key: string) {
  const module = entryModules?.[key];
  const preset = presets[key];
  if (module && preset) {
    emit('saveEntry', {
      key,
      module,
      text: value.value[key]?.text.trim() || preset.text,
    });
  }
}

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
  <details v-for="group in groups" :key="group.parentKey" class="submenu">
    <summary>
      {{ group.title }}
      <span class="submenu-count">
        {{ group.disabledAncestor ? '上级已停用 · 已选' : '已启用' }}
        {{ group.enabledCount }} / {{ group.entries.length }}
      </span>
    </summary>
    <FormItemRest>
      <div class="submenu-body">
        <div class="submenu-toolbar">
          <span>每组至少启用一个按钮，组内行列位置不能重复。</span>
          <Button
            :aria-label="`恢复${group.title}预设`"
            :disabled="!group.modified || undefined"
            html-type="button"
            size="small"
            type="link"
            @click="resetGroup(group.keys)"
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
          v-for="{ key, preset, item } in group.entries"
          :key="key"
          class="submenu-grid submenu-item"
        >
          <div class="submenu-label">
            {{ preset.text }}
            <Button
              v-if="entryModules[key]"
              :aria-label="`将${preset.text}另存为入口`"
              html-type="button"
              size="small"
              type="link"
              @click="saveEntry(key)"
            >
              另存为入口
            </Button>
          </div>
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
            :disabled="(item.enabled && group.enabledCount === 1) || undefined"
            @update:checked="(enabled) => update(key, { enabled: !!enabled })"
          />
        </div>
        <p v-if="group.error" class="ant-form-item-explain-error" role="alert">
          {{ group.error }}
        </p>
        <div
          v-else
          :aria-label="`${group.title}预览`"
          class="submenu-preview"
          role="group"
        >
          <span v-if="group.disabledAncestor">
            上级已停用，配置已保留。启用上级后将显示以下按钮。
          </span>
          <span v-else>布局预览</span>
          <div
            v-for="[row, labels] in group.rows"
            :key="row"
            class="submenu-preview-row"
          >
            <span v-for="(label, index) in labels" :key="index">
              {{ label }}
            </span>
          </div>
        </div>
      </div>
    </FormItemRest>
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
  overflow-wrap: anywhere;
  font-weight: 600;
  cursor: pointer;
}

.submenu-count {
  display: inline-block;
  margin-inline-start: 0.5rem;
  font-size: 0.8125rem;
  font-weight: 400;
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

.submenu-label button {
  display: block;
  padding-inline: 0;
  font-size: 0.8125rem;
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

.submenu-preview {
  margin-block-start: 0.875rem;
  font-size: 0.8125rem;
  color: var(--bot-muted);
}

.submenu-preview-row {
  display: flex;
  gap: 0.25rem;
  margin-block-start: 0.25rem;
}

.submenu-preview-row span {
  flex: 1;
  min-width: 0;
  padding: 0.375rem 0.25rem;
  overflow-wrap: anywhere;
  color: var(--bot-accent);
  text-align: center;
  background: var(--bot-accent-surface);
  border-radius: 0.375rem;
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
