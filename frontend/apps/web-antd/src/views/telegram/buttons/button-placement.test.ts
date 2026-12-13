import type {
  TelegramBot,
  TelegramBotButton,
  TelegramBotButtonPayload,
} from '#/api/telegram-bots';

import { createApp, nextTick } from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';

import { afterEach, describe, expect, it, vi } from 'vitest';

import { BotApiError } from '#/api/bot-api-error';

import ButtonSettings from './index.vue';

const api = vi.hoisted(() => ({
  createTelegramBotButtonApi: vi.fn(),
  deleteTelegramBotButtonApi: vi.fn(),
  getTelegramBotApi: vi.fn(),
  getTelegramBotButtonsApi: vi.fn(),
  getTelegramBotsApi: vi.fn(),
  updateTelegramBotApi: vi.fn(),
  updateTelegramBotButtonApi: vi.fn(),
}));
const can = vi.hoisted(() => vi.fn((_permission: string) => true));
vi.mock('#/api/telegram-bots', () => api);
vi.mock('#/store', () => ({ useAuthStore: () => ({ can }) }));

let unmount: (() => void) | undefined;

afterEach(() => {
  unmount?.();
  unmount = undefined;
  document.body.replaceChildren();
  vi.resetAllMocks();
});

function page<T>(results: T[]) {
  return { count: results.length, next: null, previous: null, results };
}

async function mountSettings(bot?: number) {
  const path = '/admin/telegram-buttons';
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ component: ButtonSettings, name: 'TelegramBotButtons', path }],
  });
  await router.push({ path, query: bot === undefined ? {} : { bot } });
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(ButtonSettings).use(router);
  app.mount(host);
  unmount = () => app.unmount();
  return router;
}

function pendingSave<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((accept) => {
    resolve = accept;
  });
  return { promise, resolve };
}

function button(name: string) {
  const result = [...document.querySelectorAll('button')].find(
    (item) => item.textContent?.replaceAll(/\s+/gu, '') === name,
  );
  if (!result) throw new Error(`找不到按钮 ${name}`);
  return result;
}

function visibilitySwitch(label: string) {
  const result = document.querySelector<HTMLButtonElement>(
    `button[role="switch"][aria-label="${label}"]`,
  );
  if (!result) throw new Error(`找不到开关 ${label}`);
  return result;
}

function visibilityChecked(label: string) {
  return visibilitySwitch(label).getAttribute('aria-checked');
}

const visibilityBot: Pick<
  TelegramBot,
  'id' | 'inline_buttons_visible' | 'name' | 'reply_keyboard_visible'
> = {
  id: 19,
  inline_buttons_visible: true,
  name: '测试机器人',
  reply_keyboard_visible: true,
};

const keyboardButton: TelegramBotButton = {
  bot: visibilityBot.id,
  bot_name: visibilityBot.name,
  created_at: '',
  enabled: true,
  id: 23,
  placement: 'keyboard',
  position: 1,
  row: 1,
  text: '打开帮助',
  updated_at: '2026-12-13T11:55:22.012345+08:00',
  url: 'https://example.com/help',
};

const originalVersion = {
  bot: keyboardButton.bot,
  expected_updated_at: keyboardButton.updated_at,
};

function field(labelText: string) {
  const label = [...document.querySelectorAll('label')].find(
    (item) => item.textContent?.trim() === labelText,
  );
  const result = label?.closest('.ant-form-item');
  if (!result) throw new Error(`找不到表单项 ${labelText}`);
  return result;
}

async function chooseOption(label: string, name: string) {
  const trigger = field(label).querySelector('.ant-select-selector');
  if (!trigger) throw new Error(`找不到选择器 ${label}`);
  trigger.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
  const option = await vi.waitFor(() => {
    const result = [
      ...document.querySelectorAll<HTMLElement>('.ant-select-item-option'),
    ].find((item) => item.textContent?.trim() === name);
    if (!result) throw new Error(`找不到选项 ${name}`);
    return result;
  });
  option.click();
  await nextTick();
}

async function enterText(labelText: string, value: string) {
  const input = field(labelText).querySelector('input');
  if (!input) throw new Error(`找不到输入框 ${labelText}`);
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();
}

describe('Telegram 按钮显示位置', () => {
  it(
    '新增底部键盘项并显示保存错误，重新编辑时读取已存位置',
    { timeout: 45_000 },
    async () => {
      const duplicateError = '该机器人已启用相同文字的底部键盘按钮。';
      let saved: TelegramBotButton | undefined;
      api.getTelegramBotsApi.mockResolvedValue(
        page([{ id: 19, name: '测试机器人' }]),
      );
      api.getTelegramBotButtonsApi.mockImplementation(() =>
        Promise.resolve(page(saved ? [saved] : [])),
      );
      api.createTelegramBotButtonApi.mockRejectedValueOnce(
        new BotApiError(400, duplicateError),
      );
      api.createTelegramBotButtonApi.mockImplementation(
        (payload: TelegramBotButtonPayload) => {
          saved = {
            ...payload,
            bot_name: '测试机器人',
            created_at: '',
            id: 1,
            updated_at: keyboardButton.updated_at,
          };
          return Promise.resolve(saved);
        },
      );
      api.updateTelegramBotButtonApi.mockResolvedValue({});
      await mountSettings();

      await vi.waitFor(() => expect(button('新增按钮').disabled).toBe(false));
      button('新增按钮').click();
      await vi.waitFor(() =>
        expect(field('显示位置').textContent).toContain('消息按钮'),
      );
      await chooseOption('显示位置', '底部键盘');
      expect(field('链接').textContent).toContain('机器人会回复此链接');

      await enterText('按钮文字', '帮助');
      await enterText('链接', 'https://example.com/help');
      button('保存').click();
      await vi.waitFor(() =>
        expect(document.body.textContent).toContain(duplicateError),
      );
      expect(api.createTelegramBotButtonApi).toHaveBeenCalledWith(
        expect.objectContaining({
          bot: 19,
          placement: 'keyboard',
          text: '帮助',
        }),
      );

      await enterText('按钮文字', '帮助中心');
      button('保存').click();
      await vi.waitFor(() =>
        expect(document.querySelector('tbody')?.textContent).toContain(
          '底部键盘',
        ),
      );
      button('编辑').click();
      await vi.waitFor(() =>
        expect(field('显示位置').textContent).toContain('底部键盘'),
      );
      await chooseOption('显示位置', '消息按钮');
      button('保存').click();
      await vi.waitFor(() =>
        expect(api.updateTelegramBotButtonApi).toHaveBeenCalledWith(
          1,
          expect.objectContaining({ placement: 'inline', text: '帮助中心' }),
          originalVersion,
        ),
      );
    },
  );

  it.each([
    {
      hint: '我的钱包、充值、余额明细或我的订单',
      label: '个人中心',
      module: 'profile',
    },
    { hint: '人工审核通过后入账', label: '充值', module: 'recharge' },
    { hint: '充值入账和订单扣款', label: '余额明细', module: 'balance' },
    { hint: '实付金额和交付状态', label: '我的订单', module: 'orders' },
    { hint: '查看储值、下单与查询订单', label: '商城', module: 'shop' },
  ])(
    '配置 $label 模块时使用默认按键文字并清空链接',
    async ({ hint, label, module }) => {
      api.getTelegramBotApi.mockResolvedValue(visibilityBot);
      api.getTelegramBotButtonsApi.mockResolvedValue(page([]));
      api.createTelegramBotButtonApi.mockResolvedValue({});
      await mountSettings(19);

      await vi.waitFor(() => expect(button('新增按钮').disabled).toBe(false));
      button('新增按钮').click();
      await vi.waitFor(() =>
        expect(field('按钮类型').textContent).toContain('自定义链接'),
      );
      await enterText('链接', 'https://example.com/help');
      await chooseOption('按钮类型', label);
      await chooseOption('显示位置', '底部键盘');
      expect(document.body.textContent).toContain(hint);
      button('保存').click();

      await vi.waitFor(() =>
        expect(api.createTelegramBotButtonApi).toHaveBeenCalledWith(
          expect.objectContaining({
            bot: 19,
            module,
            placement: 'keyboard',
            text: label,
            url: '',
          }),
        ),
      );
    },
  );
});

describe('Telegram 按钮显示开关', () => {
  it('独立保存显示开关，失败时保留已保存的状态', async () => {
    api.getTelegramBotApi.mockResolvedValue(visibilityBot);
    api.getTelegramBotButtonsApi.mockResolvedValue(page([]));
    api.updateTelegramBotApi
      .mockResolvedValueOnce({
        ...visibilityBot,
        reply_keyboard_visible: false,
      })
      .mockRejectedValueOnce(new Error('保存失败'))
      .mockResolvedValueOnce({
        ...visibilityBot,
        inline_buttons_visible: false,
        reply_keyboard_visible: false,
      });
    await mountSettings(19);

    const keyboardLabel = '显示底部键盘';
    const inlineLabel = '显示消息按钮';
    await vi.waitFor(() =>
      expect(visibilityChecked(keyboardLabel)).toBe('true'),
    );
    visibilitySwitch(keyboardLabel).click();
    await vi.waitFor(() =>
      expect(visibilityChecked(keyboardLabel)).toBe('false'),
    );
    expect(api.updateTelegramBotApi).toHaveBeenNthCalledWith(1, 19, {
      reply_keyboard_visible: false,
    });
    expect(visibilityChecked(inlineLabel)).toBe('true');

    visibilitySwitch(inlineLabel).click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('保存显示设置失败，请重试。'),
    );
    expect(visibilityChecked(inlineLabel)).toBe('true');
    expect(api.updateTelegramBotApi).toHaveBeenNthCalledWith(2, 19, {
      inline_buttons_visible: false,
    });

    visibilitySwitch(inlineLabel).click();
    await vi.waitFor(() =>
      expect(visibilityChecked(inlineLabel)).toBe('false'),
    );
    expect(document.body.textContent).not.toContain('保存显示设置失败');
  });

  it('切换机器人时使开关跟随已核实的机器人和各自的保存结果', async () => {
    const otherBot = {
      ...visibilityBot,
      id: 20,
      inline_buttons_visible: false,
    };
    const operation = pendingSave<typeof visibilityBot>();
    api.getTelegramBotApi.mockImplementation((id: number) =>
      Promise.resolve(id === 19 ? visibilityBot : otherBot),
    );
    api.getTelegramBotButtonsApi.mockResolvedValue(page([]));
    api.updateTelegramBotApi.mockReturnValue(operation.promise);
    const router = await mountSettings(19);
    const keyboardLabel = '显示底部键盘';
    const inlineLabel = '显示消息按钮';

    await vi.waitFor(() => expect(visibilityChecked(inlineLabel)).toBe('true'));
    visibilitySwitch(keyboardLabel).click();
    await router.replace({ query: { bot: '20' } });
    await vi.waitFor(() =>
      expect(visibilityChecked(inlineLabel)).toBe('false'),
    );
    expect(visibilityChecked(keyboardLabel)).toBe('true');

    await router.replace({ query: { bot: '19' } });
    await vi.waitFor(() =>
      expect(api.getTelegramBotApi).toHaveBeenCalledTimes(3),
    );
    operation.resolve({ ...visibilityBot, reply_keyboard_visible: false });
    await vi.waitFor(() =>
      expect(visibilityChecked(keyboardLabel)).toBe('false'),
    );
    expect(visibilityChecked(inlineLabel)).toBe('true');
  });

  it('无效的机器人链接无法修改显示开关', async () => {
    api.getTelegramBotApi.mockRejectedValue({ status: 404 });
    await mountSettings(19);

    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('链接指定的机器人不存在'),
    );
    expect(document.querySelector('[role="switch"]')).toBeNull();
    expect(api.getTelegramBotButtonsApi).not.toHaveBeenCalled();
  });
});

describe('Telegram 按钮文案快捷编辑', () => {
  it('回显现有文案，显示服务端校验错误并只重试写入目标按钮的文案', async () => {
    const duplicateError = '该机器人已启用相同文字的底部键盘按钮。';
    let saved = keyboardButton;
    api.getTelegramBotApi.mockResolvedValue(visibilityBot);
    api.getTelegramBotButtonsApi.mockImplementation(() =>
      Promise.resolve(page([saved])),
    );
    api.updateTelegramBotButtonApi
      .mockRejectedValueOnce(new BotApiError(400, duplicateError))
      .mockImplementationOnce((_id: number, { text }: { text: string }) => {
        saved = { ...saved, text };
        return Promise.resolve(saved);
      });
    await mountSettings(visibilityBot.id);

    await vi.waitFor(() => expect(button('编辑文案').disabled).toBe(false));
    button('编辑文案').click();
    await vi.waitFor(() =>
      expect(field('按钮文字').querySelector('input')?.value).toBe(saved.text),
    );
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain(
      '编辑按钮文案',
    );
    expect(
      document.querySelector('[role="dialog"]')?.textContent,
    ).not.toContain('显示位置');

    await enterText('按钮文字', ' 已占用名称 ');
    button('保存').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain(duplicateError),
    );
    expect(field('按钮文字').querySelector('input')?.value).toBe(
      ' 已占用名称 ',
    );
    expect(api.updateTelegramBotButtonApi).toHaveBeenNthCalledWith(
      1,
      keyboardButton.id,
      { text: '已占用名称' },
      originalVersion,
    );

    await enterText('按钮文字', '帮助中心');
    button('保存').click();
    await vi.waitFor(() =>
      expect(document.querySelector('tbody')?.textContent).toContain(
        '帮助中心',
      ),
    );
    expect(api.updateTelegramBotButtonApi).toHaveBeenNthCalledWith(
      2,
      keyboardButton.id,
      { text: '帮助中心' },
      originalVersion,
    );
  });

  it('清空模块按钮文案后保存模块的默认文字', async () => {
    const moduleButton: TelegramBotButton = {
      ...keyboardButton,
      module: 'tron_monitor',
      text: '自定义监听入口',
      url: '',
    };
    api.getTelegramBotApi.mockResolvedValue(visibilityBot);
    api.getTelegramBotButtonsApi.mockResolvedValue(page([moduleButton]));
    api.updateTelegramBotButtonApi.mockResolvedValue({
      ...moduleButton,
      text: '地址监控',
    });
    await mountSettings(visibilityBot.id);

    await vi.waitFor(() => expect(button('编辑文案').disabled).toBe(false));
    button('编辑文案').click();
    await vi.waitFor(() =>
      expect(field('按钮文字').querySelector('input')?.value).toBe(
        moduleButton.text,
      ),
    );
    await enterText('按钮文字', '');
    button('保存').click();

    await vi.waitFor(() =>
      expect(api.updateTelegramBotButtonApi).toHaveBeenCalledWith(
        moduleButton.id,
        { text: '地址监控' },
        originalVersion,
      ),
    );
  });

  it('未获按钮管理权限时不显示编辑文案入口', async () => {
    can.mockImplementation((permission) => permission !== 'buttons.manage');
    api.getTelegramBotApi.mockResolvedValue(visibilityBot);
    api.getTelegramBotButtonsApi.mockResolvedValue(page([keyboardButton]));
    await mountSettings(visibilityBot.id);

    await vi.waitFor(() =>
      expect(document.querySelector('tbody')?.textContent).toContain(
        keyboardButton.text,
      ),
    );
    expect(document.querySelector('tbody')?.textContent).not.toContain(
      '编辑文案',
    );
    expect(api.updateTelegramBotButtonApi).not.toHaveBeenCalled();
  });

  it('保存期间切换机器人，旧请求仍绑定原按钮且不刷新新列表', async () => {
    const otherBot = { ...visibilityBot, id: 20, name: '另一个机器人' };
    const otherButton = {
      ...keyboardButton,
      bot: otherBot.id,
      bot_name: otherBot.name,
      id: 31,
      text: '联系我们',
    };
    const operation = pendingSave<TelegramBotButton>();
    api.getTelegramBotApi.mockImplementation((id: number) =>
      Promise.resolve(id === otherBot.id ? otherBot : visibilityBot),
    );
    api.getTelegramBotButtonsApi.mockImplementation(
      ({ bot }: { bot: number }) =>
        Promise.resolve(
          page([bot === otherBot.id ? otherButton : keyboardButton]),
        ),
    );
    api.updateTelegramBotButtonApi.mockReturnValue(operation.promise);
    const router = await mountSettings(visibilityBot.id);

    await vi.waitFor(() => expect(button('编辑文案').disabled).toBe(false));
    button('编辑文案').click();
    await vi.waitFor(() =>
      expect(field('按钮文字').querySelector('input')?.value).toBe(
        keyboardButton.text,
      ),
    );
    await enterText('按钮文字', '帮助中心');
    button('保存').click();
    await vi.waitFor(() =>
      expect(api.updateTelegramBotButtonApi).toHaveBeenCalledWith(
        keyboardButton.id,
        { text: '帮助中心' },
        originalVersion,
      ),
    );

    await router.replace({ query: { bot: String(otherBot.id) } });
    await vi.waitFor(() =>
      expect(document.querySelector('tbody')?.textContent).toContain(
        otherButton.text,
      ),
    );
    expect(button('编辑文案').disabled).toBe(true);
    expect(api.getTelegramBotButtonsApi).toHaveBeenCalledTimes(2);

    operation.resolve({ ...keyboardButton, text: '帮助中心' });
    await vi.waitFor(() => expect(button('编辑文案').disabled).toBe(false));
    expect(api.getTelegramBotButtonsApi).toHaveBeenCalledTimes(2);
    expect(document.querySelector('tbody')?.textContent).toContain(
      otherButton.text,
    );
  });
});

describe('Telegram 按钮并发编辑', () => {
  it('主动移交时绑定原归属，版本冲突保留草稿并提示刷新', async () => {
    const target = { id: 20, name: '另一台机器人' };
    api.getTelegramBotApi.mockResolvedValue(visibilityBot);
    api.getTelegramBotsApi.mockResolvedValue(page([target]));
    api.getTelegramBotButtonsApi.mockResolvedValue(page([keyboardButton]));
    api.updateTelegramBotButtonApi.mockRejectedValue(new BotApiError(409, ''));
    await mountSettings(visibilityBot.id);

    await vi.waitFor(() => expect(button('编辑').disabled).toBe(false));
    button('编辑').click();
    await vi.waitFor(() => expect(field('机器人')).toBeDefined());
    await chooseOption('机器人', target.name);
    await enterText('按钮文字', '新草稿');
    button('保存').click();
    await vi.waitFor(() =>
      expect(
        document.querySelector('[role="dialog"] [role="alert"]')?.textContent,
      ).toContain('按钮配置已变更，请刷新列表后重试。'),
    );
    expect(field('按钮文字').querySelector('input')?.value).toBe('新草稿');
    expect(api.updateTelegramBotButtonApi).toHaveBeenCalledExactlyOnceWith(
      keyboardButton.id,
      expect.objectContaining({ bot: target.id, text: '新草稿' }),
      originalVersion,
    );
  });

  it('删除前核对原归属和版本，已移走的按钮提示刷新', async () => {
    api.getTelegramBotApi.mockResolvedValue(visibilityBot);
    api.getTelegramBotButtonsApi.mockResolvedValue(page([keyboardButton]));
    api.deleteTelegramBotButtonApi.mockRejectedValue(new BotApiError(404, ''));
    await mountSettings(visibilityBot.id);

    await vi.waitFor(() => expect(button('删除').disabled).toBe(false));
    button('删除').click();
    const confirm = await vi.waitFor(() => {
      const result = document.querySelector<HTMLButtonElement>(
        '.ant-popconfirm .ant-btn-primary',
      );
      if (!result) throw new Error('找不到删除确认键');
      return result;
    });
    confirm.click();
    await vi.waitFor(() =>
      expect(document.querySelector('[role="alert"]')?.textContent).toContain(
        '刷新',
      ),
    );
    expect(api.deleteTelegramBotButtonApi).toHaveBeenCalledExactlyOnceWith(
      keyboardButton.id,
      originalVersion,
    );
  });
});

describe('Telegram 按钮列表恢复', () => {
  it('编辑后最后一页失效时保留搜索条件并重新显示有效页', async () => {
    const first = Array.from({ length: 20 }, (_, index) => ({
      ...keyboardButton,
      id: index + 1,
      text: `帮助 ${index + 1}`,
    }));
    const firstPage = { ...page(first), count: 21, next: '?page=2' };
    api.getTelegramBotApi.mockResolvedValue(visibilityBot);
    api.getTelegramBotButtonsApi
      .mockResolvedValueOnce(page([]))
      .mockResolvedValueOnce(firstPage)
      .mockResolvedValueOnce({ ...page([keyboardButton]), count: 21 })
      .mockRejectedValueOnce(new BotApiError(404, '页码无效'))
      .mockResolvedValueOnce(page(first));
    api.updateTelegramBotButtonApi.mockResolvedValue({});
    await mountSettings(visibilityBot.id);
    await vi.waitFor(() =>
      expect(api.getTelegramBotButtonsApi).toHaveBeenCalledOnce(),
    );
    const input = document.querySelector<HTMLInputElement>(
      'input[aria-label="搜索按钮"]',
    );
    if (!input) throw new Error('找不到搜索框');
    input.value = '帮助';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    await nextTick();
    button('搜索').click();
    const nextPage = await vi.waitFor(() => {
      const result = document.querySelector<HTMLElement>(
        '.ant-pagination-item-2',
      );
      if (!result) throw new Error('找不到第二页');
      return result;
    });
    nextPage.click();
    await vi.waitFor(() =>
      expect(document.querySelector('tbody')?.textContent).toContain(
        keyboardButton.text,
      ),
    );
    button('编辑文案').click();
    await vi.waitFor(() => expect(field('按钮文字')).toBeDefined());
    await enterText('按钮文字', '客服');
    button('保存').click();
    await vi.waitFor(() =>
      expect(document.querySelector('tbody')?.textContent).toContain('帮助 1'),
    );
    expect(api.getTelegramBotButtonsApi).toHaveBeenCalledTimes(5);
    expect(api.getTelegramBotButtonsApi).toHaveBeenLastCalledWith({
      bot: visibilityBot.id,
      page: 1,
      page_size: 20,
      search: '帮助',
    });
    expect(document.querySelector('[role="alert"]')).toBeNull();
  });

  it('请求失败时展示错误，刷新成功后才显示正常空结果', async () => {
    api.getTelegramBotApi.mockResolvedValue(visibilityBot);
    api.getTelegramBotButtonsApi
      .mockRejectedValueOnce(new BotApiError(503, '服务暂时不可用。'))
      .mockResolvedValueOnce(page([]));
    await mountSettings(visibilityBot.id);
    await vi.waitFor(() =>
      expect(document.querySelector('[role="alert"]')?.textContent).toContain(
        '加载按钮列表失败',
      ),
    );
    expect(document.body.textContent).not.toContain('该机器人暂无按钮');
    button('刷新').click();
    await vi.waitFor(() =>
      expect(document.body.textContent).toContain('该机器人暂无按钮'),
    );
    expect(document.querySelector('[role="alert"]')).toBeNull();
  });
});
