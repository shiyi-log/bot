import type { TelegramButtonSubmenu } from '#/api/telegram-bots';

function isContent(char: string) {
  // Python 的 str.strip() 还会去除首尾的四个 ASCII 分隔符。
  return !/\p{White_Space}/u.test(char) && (char < '\u001C' || char > '\u001F');
}

function validButtonText(text: string) {
  // 与后端一致按 Unicode 码点计数，避免把一个 emoji 拆成两个 UTF-16 单元。
  const chars = [...text];
  const start = chars.findIndex((char) => isContent(char));
  const end = chars.findLastIndex((char) => isContent(char));
  if (start === -1 || end - start >= 64) return false;
  return !chars
    .slice(start, end + 1)
    .some((char) => /[\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/u.test(char));
}

interface SubmenuEntry {
  item: TelegramButtonSubmenu[string];
  key: string;
  preset: TelegramButtonSubmenu[string];
}

// 预设动作共用一份覆盖配置，只有同一父项下的按钮共享行列和启用限制。
export function submenuGroups(
  presets: TelegramButtonSubmenu,
  value: TelegramButtonSubmenu,
) {
  const groups = new Map<string, SubmenuEntry[]>();
  for (const [key, preset] of Object.entries(presets)) {
    const separator = key.lastIndexOf('.');
    const parentKey = separator === -1 ? '' : key.slice(0, separator);
    const entries = groups.get(parentKey) ?? [];
    entries.push({ item: value[key] ?? preset, key, preset });
    groups.set(parentKey, entries);
  }
  const result = [];
  for (const [parentKey, entries] of groups) {
    const path: string[] = [];
    let disabledAncestor = false;
    let prefix = '';
    // 预设按动作路径分组，外层菜单移动或改名时不依赖固定的层数。
    for (const action of parentKey ? parentKey.split('.') : []) {
      prefix = prefix ? `${prefix}.${action}` : action;
      const ancestor = value[prefix] ?? presets[prefix];
      disabledAncestor ||= ancestor?.enabled === false;
      path.push(ancestor?.text.trim() || presets[prefix]?.text || action);
    }
    const title =
      path.length > 0 ? `内置按钮 · ${path.join(' › ')}` : '内置按钮';
    result.push({
      depth: path.length,
      disabledAncestor,
      entries: entries.toSorted(
        (a, b) =>
          a.preset.row - b.preset.row || a.preset.position - b.preset.position,
      ),
      error: groupError(entries, title),
      parentKey,
      title,
    });
  }
  return result.toSorted((a, b) => a.depth - b.depth);
}

function groupError(entries: SubmenuEntry[], title: string) {
  const slots = new Set<string>();
  let enabled = false;
  for (const { item, preset } of entries) {
    if (!validButtonText(item.text)) {
      return `「${preset.text}」的按钮文字应为 1 至 64 个字符的单行文本。`;
    }
    if (!Number.isInteger(item.row) || item.row < 1 || item.row > 20) {
      return `「${preset.text}」的行号应为 1 至 20 的整数。`;
    }
    if (
      !Number.isInteger(item.position) ||
      item.position < 1 ||
      item.position > 8
    ) {
      return `「${preset.text}」的列号应为 1 至 8 的整数。`;
    }
    const slot = `${item.row}-${item.position}`;
    if (slots.has(slot))
      return `「${title}」位置重复，请调整第 ${item.row} 行第 ${item.position} 列。`;
    slots.add(slot);
    enabled ||= item.enabled;
  }
  return enabled ? '' : `请在「${title}」中至少启用一个按钮。`;
}

export function submenuError(
  presets: TelegramButtonSubmenu,
  value: TelegramButtonSubmenu,
) {
  if (Object.keys(value).some((key) => !Object.hasOwn(presets, key))) {
    return '按钮预设已变更，请刷新列表并重新编辑。';
  }
  return (
    submenuGroups(presets, value).find((group) => group.error)?.error ?? ''
  );
}
