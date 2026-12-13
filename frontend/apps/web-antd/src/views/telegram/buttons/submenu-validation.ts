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

export function submenuError(
  presets: TelegramButtonSubmenu,
  value: TelegramButtonSubmenu,
) {
  if (Object.keys(value).some((key) => !Object.hasOwn(presets, key))) {
    return '二级按钮预设已变更，请恢复预设后重试。';
  }
  const slots = new Set<string>();
  let enabled = false;
  for (const [key, preset] of Object.entries(presets)) {
    const item = value[key] ?? preset;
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
      return `二级按钮位置重复，请调整第 ${item.row} 行第 ${item.position} 列。`;
    slots.add(slot);
    enabled ||= item.enabled;
  }
  return slots.size > 0 && !enabled ? '请至少启用一个二级按钮。' : '';
}
