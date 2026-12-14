import type {
  TelegramBotButton,
  TelegramBotButtonPlacement,
} from '#/api/telegram-bots';

import { BotApiError } from '#/api/bot-api-error';
import { getTelegramBotButtonsApi } from '#/api/telegram-bots';

export const buttonPlacements: Record<TelegramBotButtonPlacement, string> = {
  inline: '消息按钮',
  keyboard: '底部键盘',
};

// 上级选择与克隆键盘均需要完整列表，不能受表格分页、搜索或旧请求影响。
export async function loadButtonPages(
  bot: number,
  isCurrent: () => boolean,
  placement?: TelegramBotButtonPlacement,
) {
  const buttons = new Map<number, TelegramBotButton>();
  const changed = () =>
    new BotApiError(
      409,
      placement ? '底部键盘列表已变更，请重试。' : '按钮列表已变更，请重试。',
    );
  let count: number | undefined;
  for (let page = 1; ; page++) {
    const result = await getTelegramBotButtonsApi({
      bot,
      page,
      page_size: 100,
      ...(placement && { placement }),
    });
    if (!isCurrent()) return;
    count ??= result.count;
    if (count !== result.count) throw changed();
    for (const item of result.results) {
      if (
        item.bot !== bot ||
        (placement && item.placement !== placement) ||
        buttons.has(item.id)
      )
        throw changed();
      buttons.set(item.id, item);
    }
    if (!result.next) {
      if (buttons.size !== count) throw changed();
      return [...buttons.values()];
    }
    if (result.results.length === 0 || buttons.size >= count) throw changed();
  }
}

export function parentButtonOptions(
  buttons: TelegramBotButton[],
  editingId?: number,
) {
  const children = new Map<null | number, TelegramBotButton[]>();
  for (const item of buttons) {
    if (item.id === editingId || !item.module || item.url) continue;
    const parent = item.parent ?? null;
    const group = children.get(parent) ?? [];
    group.push(item);
    children.set(parent, group);
  }

  // 只从 /start 向下遍历，跳过当前按钮时，其整棵子树也不会成为候选。
  const options: { label: string; value: number }[] = [];
  const stack = (children.get(null) ?? []).toReversed().map((item) => ({
    item,
    inactive: false,
    path: '',
  }));
  while (stack.length > 0) {
    const { item, inactive, path } = stack.pop()!;
    const label = path ? `${path} › ${item.text}` : item.text;
    const placement = buttonPlacements[item.placement ?? 'inline'];
    let status = '';
    if (!item.enabled) status = '（已停用）';
    else if (inactive) status = '（上级已停用）';
    options.push({
      label: `${label} · ${placement} #${item.id}${status}`,
      value: item.id,
    });
    for (const child of (children.get(item.id) ?? []).toReversed()) {
      stack.push({
        item: child,
        inactive: inactive || !item.enabled,
        path: label,
      });
    }
  }
  return options;
}
