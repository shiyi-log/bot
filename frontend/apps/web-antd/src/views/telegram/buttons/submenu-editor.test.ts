import type { TelegramButtonSubmenu } from '#/api/telegram-bots';

import { createApp, h, nextTick, ref } from 'vue';

import { Form } from 'ant-design-vue';
import { afterEach, describe, expect, it } from 'vitest';

import SubmenuEditor from './submenu-editor.vue';
import { submenuError } from './submenu-validation';

const transfer = { enabled: true, position: 1, row: 1, text: '转账监听' };
const resource = { enabled: true, position: 2, row: 1, text: '资源监听' };
const monitor = { transfer, resource };

let unmount: (() => void) | undefined;

afterEach(() => {
  unmount?.();
  document.body.replaceChildren();
});

function mountEditor(initial: TelegramButtonSubmenu = {}, disabled = false) {
  const presets = ref<TelegramButtonSubmenu>(monitor);
  const value = ref(initial);
  const host = document.createElement('div');
  document.body.append(host);
  const app = createApp(() =>
    h(Form, { disabled }, () =>
      h(SubmenuEditor, {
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
  return { host, presets, value };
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

describe('二级按钮预设', () => {
  it('编辑名称、行列和开关时只保存修改项，恢复预设不修改上层数据', async () => {
    const initial = { transfer: { ...transfer, text: '交易通知' } };
    const { host, value } = mountEditor(initial);
    expect(host.querySelector('summary')?.textContent).toContain('二级按钮');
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
