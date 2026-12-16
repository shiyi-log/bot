import type {
  TelegramBotButtonModule,
  TelegramButtonSubmenu,
} from '#/api/telegram-bots';

import { createApp, h, nextTick, ref } from 'vue';

import { Form } from 'ant-design-vue';
import { afterEach, describe, expect, it, vi } from 'vitest';

import SubmenuEditor from './submenu-editor.vue';
import { submenuError } from './submenu-validation';

const transfer = { enabled: true, position: 1, row: 1, text: '转账监听' };
const resource = { enabled: true, position: 2, row: 1, text: '资源监听' };
const monitor = { transfer, resource };
const floor = { ...transfer, text: '📊 地板价' };
const rate = { ...resource, text: '💱 汇率' };
const mine = { ...transfer, row: 2, text: '📋 我的监控' };
const priceMenu = { ...resource, text: '888价格监听' };
const withPrices = {
  'price_888.floor': floor,
  'price_888.mine': mine,
  'price_888.rate': rate,
  price_888: priceMenu,
  transfer,
};

let unmount: (() => void) | undefined;

afterEach(() => {
  unmount?.();
  document.body.replaceChildren();
});

describe('内置按钮路径', () => {
  it('只检查同组位置，每组至少启用一项，拒绝无效路径', () => {
    expect(submenuError(withPrices, {})).toBe('');
    expect(
      submenuError(withPrices, {
        'price_888.floor': { ...floor, enabled: false, position: 2 },
      }),
    ).toContain('「内置按钮 · 888价格监听」位置重复');
    expect(
      submenuError(withPrices, {
        'price_888.floor': { ...floor, enabled: false },
        'price_888.mine': { ...mine, enabled: false },
        'price_888.rate': { ...rate, enabled: false },
      }),
    ).toContain('「内置按钮 · 888价格监听」中至少启用一个按钮');
    expect(
      submenuError(withPrices, {
        price_888: { ...priceMenu, enabled: false },
        transfer: { ...transfer, enabled: false },
      }),
    ).toContain('「内置按钮」中至少启用一个按钮');
    for (const key of ['rate', 'price_888.unknown', 'price_888.floor.rate']) {
      expect(submenuError(withPrices, { [key]: rate })).toContain('预设已变更');
    }
  });

  it('预览按实际行列排序，停用或恢复上级时保留下级改动', async () => {
    const { host, presets, value } = mountEditor();
    presets.value = withPrices;
    await nextTick();
    const [parent, nested] = host.querySelectorAll('details');
    if (!parent || !nested) throw new Error('找不到多级预设');
    nested.querySelector('summary')?.click();
    await edit('888价格监听的按钮文字', '号码行情');
    expect(nested.querySelector('summary')?.textContent).toContain('号码行情');
    await edit('💱 汇率的行号', '3');
    await edit('📋 我的监控的按钮文字', '提醒');
    const rows = () =>
      [...nested.querySelectorAll('.submenu-preview-row')].map((node) =>
        [...node.children].map((item) => item.textContent),
      );
    expect(rows()).toEqual([[floor.text], ['提醒'], [rate.text]]);
    control('启用📊 地板价').click();
    await nextTick();
    control('启用📋 我的监控').click();
    await nextTick();
    expect(rows()).toEqual([[rate.text]]);
    expect(control('启用💱 汇率').disabled).toBe(true);
    expect(control('启用888价格监听').disabled).toBe(false);
    control('启用888价格监听').click();
    await nextTick();
    expect(nested.textContent).toContain('上级已停用');
    expect(control('启用转账监听').disabled).toBe(true);
    parent.querySelector<HTMLButtonElement>('.submenu-toolbar button')?.click();
    await nextTick();
    expect(nested.textContent).not.toContain('上级已停用');
    expect(rows()).toEqual([[rate.text]]);
    expect(value.value).toEqual({
      'price_888.floor': { ...floor, enabled: false },
      'price_888.mine': { ...mine, enabled: false, text: '提醒' },
      'price_888.rate': { ...rate, row: 3 },
    });
  });

  it('按完整路径显示深层预设，任一上级停用时保留后代设置', async () => {
    const { host, presets, value } = mountEditor();
    const key = 'price_888.floor.type.region';
    presets.value = {
      [key]: { ...transfer, text: '地区' },
      'price_888.floor.type': { ...transfer, text: '号码类型' },
      ...withPrices,
    };
    await nextTick();
    const nested = [...host.querySelectorAll('details')].at(-1)!;
    await edit('888价格监听的按钮文字', '号码行情');
    await edit('地区的按钮文字', '区域');
    expect(nested.querySelector('summary')?.textContent).toContain(
      '内置按钮 · 号码行情 › 📊 地板价 › 号码类型',
    );
    for (const label of ['启用888价格监听', '启用📊 地板价']) {
      control(label).click();
      await nextTick();
      expect(nested.textContent).toContain('上级已停用');
      control(label).click();
      await nextTick();
      expect(nested.textContent).not.toContain('上级已停用');
      expect(value.value[key]?.text).toBe('区域');
    }
  });

  it('可独立使用的动作按当前文案另存，留空复用默认文案，不改动原配置', async () => {
    const { presets, saveEntry, value } = mountEditor({}, false, {
      'price_888.floor': 'price_888_floor',
      'price_888.mine': '',
    });
    presets.value = withPrices;
    await nextTick();
    expect(
      document.querySelectorAll('[aria-label$="另存为入口"]'),
    ).toHaveLength(1);
    await edit('📊 地板价的按钮文字', ' 最低价 ');
    control('将📊 地板价另存为入口').click();
    expect(saveEntry).toHaveBeenCalledExactlyOnceWith({
      key: 'price_888.floor',
      module: 'price_888_floor',
      text: '最低价',
    });
    expect(value.value['price_888.floor']?.text).toBe(' 最低价 ');
    await edit('📊 地板价的按钮文字', '  ');
    control('将📊 地板价另存为入口').click();
    expect(saveEntry).toHaveBeenLastCalledWith({
      key: 'price_888.floor',
      module: 'price_888_floor',
      text: floor.text,
    });
  });
});

function mountEditor(
  initial: TelegramButtonSubmenu = {},
  disabled = false,
  entryModules?: Partial<Record<string, TelegramBotButtonModule>>,
) {
  const saveEntry = vi.fn();
  const presets = ref<TelegramButtonSubmenu>(monitor);
  const value = ref(initial);
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(() =>
    h(Form, { disabled }, () =>
      h(SubmenuEditor, {
        entryModules,
        onSaveEntry: saveEntry,
        presets: presets.value,
        value: value.value,
        'onUpdate:value': (next: TelegramButtonSubmenu) => {
          value.value = next;
        },
      }),
    ),
  );
  app.mount(host);
  unmount = () => app.unmount();
  host.querySelector('summary')?.click();
  return { host, presets, saveEntry, value };
}

function control(label: string) {
  const el = document.querySelector<HTMLButtonElement | HTMLInputElement>(
    `[aria-label="${label}"]`,
  );
  if (!el) throw new Error(`找不到控件 ${label}`);
  return el;
}

async function edit(label: string, text: string) {
  const input = control(label);
  input.value = text;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  await nextTick();
}

describe('内置按钮预设', () => {
  it('编辑名称、行列和开关时只保存修改项，恢复预设不修改上层数据', async () => {
    const initial = { transfer: { ...transfer, text: '交易通知' } };
    const { host, value } = mountEditor(initial);
    expect(host.querySelector('summary')?.textContent).toContain('内置按钮');
    expect(host.textContent).toContain('转账监听');
    expect(control('转账监听的按钮文字').value).toBe('交易通知');
    await edit('转账监听的按钮文字', '转账监听');
    expect(value.value).toEqual({});
    await edit('资源监听的按钮文字', '能量变化');
    await edit('资源监听的行号', '3');
    await edit('资源监听的列号', '1');
    control('启用资源监听').click();
    await nextTick();
    expect(value.value).toEqual({
      resource: { enabled: false, position: 1, row: 3, text: '能量变化' },
    });
    expect(control('启用转账监听').disabled).toBe(true);
    expect(host.querySelector('summary')?.textContent).toContain('1 / 2');
    const reset = [...host.querySelectorAll('button')].find(
      (el) => el.textContent?.trim() === '恢复预设',
    );
    expect(reset).toBeDefined();
    reset?.click();
    await nextTick();
    expect(value.value).toEqual({});
    expect(control('资源监听的按钮文字').value).toBe('资源监听');
    expect(initial.transfer.text).toBe('交易通知');
  });

  it('冲突提示随输入更新，包含停用项的位置冲突也需纠正', async () => {
    const { host } = mountEditor({ resource: { ...resource, enabled: false } });
    await edit('转账监听的列号', '2');
    expect(host.querySelector('[role="alert"]')?.textContent).toContain(
      '位置重复',
    );
    await edit('转账监听的列号', '1');
    expect(host.querySelector('[role="alert"]')).toBeNull();
    await edit('转账监听的按钮文字', '  ');
    expect(host.querySelector('[role="alert"]')?.textContent).toContain(
      '按钮文字',
    );
  });

  it('按 Unicode 码点限制名称长度，输入 64 个 emoji 时不截断', async () => {
    const { host, value } = mountEditor();
    const label = '转账监听的按钮文字';
    const text = '💰'.repeat(64);
    expect(control(label).hasAttribute('maxlength')).toBe(false);
    await edit(label, text);
    expect(value.value.transfer?.text).toBe(text);
    expect(host.querySelector('[role="alert"]')).toBeNull();
    await edit(label, text + '币');
    expect(host.querySelector('[role="alert"]')?.textContent).toContain('64');
  });

  it('去除首尾空白后拒绝内部控制符、孤立代理项、行和段落分隔符', () => {
    const error = (text: string) =>
      submenuError(monitor, { transfer: { ...transfer, text } });
    expect(error('\u001C\u0085' + '💰'.repeat(64) + '\t ')).toBe('');
    expect(error('💰 我的钱包')).toBe('');
    expect(error('\u3000\t\u0085')).toContain('按钮文字');
    for (const char of [
      '\0',
      '\t',
      '\n',
      '\u0085',
      '\uD800',
      '\u2028',
      '\u2029',
    ]) {
      expect(error('我的' + char + '钱包')).toContain('按钮文字');
    }
  });

  it('无预设时隐藏，只有确认克隆时不能关闭，保存中禁用输入', async () => {
    const { host, presets } = mountEditor({}, true);
    expect(control('启用转账监听').disabled).toBe(true);
    expect(control('资源监听的按钮文字').disabled).toBe(true);
    presets.value = {};
    await nextTick();
    expect(host.querySelector('summary')).toBeNull();
    presets.value = { confirm: { ...transfer, text: '确认克隆' } };
    await nextTick();
    expect(control('启用确认克隆').disabled).toBe(true);
    expect(host.textContent).not.toContain('资源监听');
  });

  it('保存前校验当前模块的预设范围与至少一个可用动作', () => {
    expect(submenuError(monitor, {})).toBe('');
    expect(submenuError(monitor, { other: transfer })).toBeTruthy();
    expect(
      submenuError(monitor, { transfer: { ...transfer, row: 21 } }),
    ).toBeTruthy();
    expect(
      submenuError(monitor, { resource: { ...resource, position: 9 } }),
    ).toBeTruthy();
    expect(
      submenuError(monitor, {
        transfer: { ...transfer, enabled: false },
        resource: { ...resource, enabled: false },
      }),
    ).toContain('至少');
  });
});
