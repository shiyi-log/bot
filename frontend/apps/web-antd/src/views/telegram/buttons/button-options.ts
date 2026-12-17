import type { DrfPaginatedResponse } from '#/api/pagination';
import type {
  TelegramBotButton,
  TelegramBotButtonModule,
  TelegramBotButtonPlacement,
} from '#/api/telegram-bots';

import { BotApiError } from '#/api/bot-api-error';
import {
  getButtonPresetsApi,
  getTelegramBotButtonsApi,
} from '#/api/telegram-bots';

export const buttonModules: Record<
  TelegramBotButtonModule,
  { hint?: string; label: string }
> = {
  '': { label: '自定义链接' },
  preset: {
    hint: '可单独修改这个按钮的内容，原预设会保留。',
    label: '预设按钮',
  },
  menu: {
    hint: '点击后显示回调文案和子按钮。保存后，可将其他按钮的上级设为此菜单。',
    label: '自定义菜单',
  },
  tron_monitor: {
    hint: '在私聊打开地址监控菜单。下方可配置内置按钮及「888价格监听」下的功能。',
    label: '地址监控',
  },
  tron_transfer: {
    hint: '在私聊直接提示用户输入 TRON 地址，开启转账监听。',
    label: '转账监听',
  },
  tron_resource: {
    hint: '在私聊直接提示用户输入 TRON 地址，开启资源监听。',
    label: '资源监听',
  },
  tron_gram: {
    hint: '目前仅在私聊提示输入 gram 地址，不会创建监听。',
    label: 'gram地址监听',
  },
  tron_price_888: {
    hint: '在私聊查看 +888 地板价和 TON/USD 汇率，按普通号码或无 4 号码设置 TON、美元到价提醒。',
    label: '888价格监听',
  },
  price_888_floor: {
    hint: '在私聊选择普通号码或无 4 号码，查看售价最低的三个 +888 号码。',
    label: '地板价',
  },
  price_888_rate: {
    hint: '在私聊查看 +888 号码美元估价所用的 TON/USD 汇率。',
    label: '汇率',
  },
  price_888_mine: {
    hint: '在私聊按 +888 号码类型分别设置、暂停或删除 TON 和美元到价提醒。',
    label: '我的监控',
  },
  tron_threshold: {
    hint: '在私聊选择监听地址，调整转账金额、能量和带宽的提醒阈值。',
    label: '监听阈值设置',
  },
  tron_addresses: {
    hint: '在私聊直接管理已监听地址，可修改备注、暂停、恢复或删除监听。',
    label: '地址管理',
  },
  tron_bark: {
    hint: '在私聊管理本人的 Bark 设备和通知，也可发送 /bark 打开。',
    label: 'Bark 通知',
  },
  usdt_price: {
    hint: '显示用户买入和卖出 USDT 的人民币场外参考价，也可发送 /uprice 查询。',
    label: '实时 U 价',
  },
  user_id: {
    hint: '查看自己的 Telegram 用户 ID。私聊转发显示来源的消息可查询原发送者的 ID。',
    label: '查询用户 ID',
  },
  group_id: {
    hint: '在群里查询当前群组的 ID，也可在私聊中选择群组。',
    label: '查询群组 ID',
  },
  channel_id: {
    hint: '在私聊中选择频道，或转发带来源的频道消息查询 ID。',
    label: '查询频道 ID',
  },
  notifications: {
    hint: '在私聊中查看本人通知设置，可逐项关闭提醒。也可发送 /notifications 打开。',
    label: '通知管理',
  },
  profile: {
    hint: '在私聊查看个人资料、本人监听地址数、商城余额和订单数，打开我的钱包、充值、余额明细或我的订单。',
    label: '个人中心',
  },
  recharge: {
    hint: '请先为此机器人启用收款地址。用户可在私聊提交交易哈希，人工审核通过后入账。',
    label: '充值',
  },
  balance: {
    hint: '在私聊查看本人的 TRX 和 USDT 储值余额、充值入账和订单扣款明细。',
    label: '余额明细',
  },
  orders: {
    hint: '在私聊查看本人的订单、商品、实付金额和交付状态。',
    label: '我的订单',
  },
  shop: {
    hint: '在 Telegram 私聊浏览商品、查看储值、下单与查询订单。',
    label: '商城',
  },
  welcome: {
    hint: '在 Telegram 发送此机器人配置的欢迎消息。',
    label: '欢迎消息',
  },
  clone: {
    hint: '在 Telegram 私聊确认后创建一个停用的机器人副本。',
    label: '机器人克隆',
  },
};

export const buttonPlacements: Record<TelegramBotButtonPlacement, string> = {
  inline: '消息按钮',
  keyboard: '底部键盘',
};

// 独立入口和菜单中的同一动作共享开关。+888 与 Bark 不依赖 TRON 监控。
export function buttonAvailable(
  module: TelegramBotButtonModule,
  enabled: (key: string) => boolean,
) {
  switch (module) {
    case '':
    case 'menu':
    case 'preset':
      return enabled('buttons');
    case 'balance':
      return enabled('profile') && enabled('commerce');
    case 'channel_id':
    case 'group_id':
    case 'user_id':
      return enabled('id_query');
    case 'price_888_floor':
    case 'price_888_mine':
    case 'price_888_rate':
    case 'tron_price_888':
      return enabled('price_888');
    case 'shop':
      return enabled('commerce');
    case 'tron_bark':
      return enabled('bark');
    default:
      return enabled(module.startsWith('tron_') ? 'tron' : module);
  }
}

// 只提供有独立模块的动作。克隆确认等依赖原流程的回调不能单独创建。
export const entryModules: Partial<
  Record<
    TelegramBotButtonModule,
    Record<string, Exclude<TelegramBotButtonModule, ''>>
  >
> = {
  profile: { deposit: 'recharge', ledger: 'balance', orders: 'orders' },
  shop: { orders: 'orders' },
  tron_monitor: {
    addresses: 'tron_addresses',
    bark: 'tron_bark',
    gram: 'tron_gram',
    price_888: 'tron_price_888',
    'price_888.floor': 'price_888_floor',
    'price_888.mine': 'price_888_mine',
    'price_888.rate': 'price_888_rate',
    resource: 'tron_resource',
    threshold: 'tron_threshold',
    transfer: 'tron_transfer',
  },
  tron_price_888: {
    floor: 'price_888_floor',
    mine: 'price_888_mine',
    rate: 'price_888_rate',
  },
};

export const maxRows = 20;
export const maxPositions = 8;

export function nextButtonSlot(
  buttons: TelegramBotButton[],
  parent: null | number,
  placement: TelegramBotButtonPlacement,
  editingId?: number,
) {
  // 同一上级和显示位置单独排版，停用项仍占位。优先追加一行，满行后从末行向前补空位。
  let lastRow = 0;
  const occupied = new Set<string>();
  for (const item of buttons) {
    if (
      item.id === editingId ||
      (item.parent ?? null) !== parent ||
      (item.placement ?? 'inline') !== placement
    )
      continue;
    lastRow = Math.max(lastRow, item.row);
    occupied.add(`${item.row}-${item.position}`);
  }
  if (lastRow < maxRows) return { position: 1, row: lastRow + 1 };
  for (let row = maxRows; row >= 1; row--) {
    for (let position = 1; position <= maxPositions; position++) {
      if (!occupied.has(`${row}-${position}`)) return { position, row };
    }
  }
}

// 选项和自动排版需要完整的同机器人列表，不能混入旧请求或只取第一页。
async function loadOptions<T extends { bot: number; id: number }>(
  fetchPage: (page: number) => Promise<DrfPaginatedResponse<T>>,
  isCurrent: () => boolean,
  matches: (item: T) => boolean,
  label: string,
) {
  const buttons = new Map<number, T>();
  const changed = () => new BotApiError(409, `${label}列表已变更，请重试。`);
  let count: number | undefined;
  for (let page = 1; ; page++) {
    const result = await fetchPage(page);
    if (!isCurrent()) return;
    count ??= result.count;
    if (count !== result.count) throw changed();
    for (const item of result.results) {
      if (!matches(item) || buttons.has(item.id)) throw changed();
      buttons.set(item.id, item);
    }
    if (!result.next) {
      if (buttons.size !== count) throw changed();
      return [...buttons.values()];
    }
    if (result.results.length === 0 || buttons.size >= count) throw changed();
  }
}

export function loadButtonPages(
  bot: number,
  isCurrent: () => boolean,
  placement?: TelegramBotButtonPlacement,
) {
  return loadOptions(
    (page) =>
      getTelegramBotButtonsApi({
        bot,
        page,
        page_size: 100,
        ...(placement && { placement }),
      }),
    isCurrent,
    (item) => item.bot === bot && (!placement || item.placement === placement),
    placement ? '底部键盘' : '按钮',
  );
}

export function loadPresetPages(bot: number, isCurrent: () => boolean) {
  return loadOptions(
    (page) => getButtonPresetsApi({ bot, page, page_size: 100 }),
    isCurrent,
    (item) => item.bot === bot,
    '预设按钮',
  );
}

export function canHaveChildren(button: TelegramBotButton) {
  return !!button.module && (!button.url || button.module === 'preset');
}

export function parentButtonOptions(
  buttons: TelegramBotButton[],
  editingId?: number,
) {
  const children = new Map<null | number, TelegramBotButton[]>();
  for (const item of buttons) {
    if (item.id === editingId || !canHaveChildren(item)) continue;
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
  for (let entry = stack.pop(); entry; entry = stack.pop()) {
    const { item, inactive, path } = entry;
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
