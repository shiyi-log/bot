import type { TelegramBot } from '../../../api/telegram-bots';

import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useBotEditor } from './use-bot-editor';
import { useBotEnabled } from './use-bot-enabled';

const { api, feedback } = vi.hoisted(() => ({
  api: { create: vi.fn(), update: vi.fn() },
  feedback: { error: vi.fn(), success: vi.fn(), warning: vi.fn() },
}));

vi.mock('../../../api/request', () => ({ requestClient: {} }));
vi.mock('../../../api/telegram-bots', () => ({
  createTelegramBotApi: api.create,
  updateTelegramBotApi: api.update,
}));
vi.mock('ant-design-vue', () => ({ message: feedback }));

const bot: TelegramBot = {
  button_count: 0,
  clone_count: 0,
  clone_enabled: true,
  cloned_from: null,
  created_at: '',
  credential_configured: true,
  credential_source: 'stored',
  enabled: false,
  id: 12,
  inline_buttons_visible: true,
  name: '测试机器人',
  reply_keyboard_visible: true,
  telegram_id: '9007199254740993',
  token_env_var: 'TEST_TOKEN',
  updated_at: '',
  username: 'example_bot',
  welcome_enabled: true,
  welcome_message: '欢迎！',
};

const valid = () => Promise.resolve();

describe('bot editor', () => {
  beforeEach(() => vi.resetAllMocks());

  it('编辑期间关闭模块时省略未生效字段，创建也不发送对应默认值', async () => {
    const enabled = vi.fn(() => true);
    const editor = useBotEditor(vi.fn(), () => true, enabled);
    editor.openEditor(bot);
    editor.form.name = '改名';
    editor.form.clone_enabled = false;
    editor.form.welcome_enabled = false;
    editor.form.welcome_message = '未保存内容';
    enabled.mockReturnValue(false);
    await editor.saveBot(valid);
    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      name: '改名',
    });

    editor.openEditor();
    editor.form.name = '另一台';
    await editor.saveBot(valid);
    expect(api.create).toHaveBeenCalledExactlyOnceWith({
      name: '另一台',
      username: '',
      telegram_id: null,
      enabled: false,
    });
  });

  it('只改名称时不覆盖另一页刚关闭的欢迎和克隆开关', async () => {
    const onSaved = vi.fn().mockResolvedValue(undefined);
    const editor = useBotEditor(onSaved);
    const saved = { ...bot };
    editor.openEditor(saved);
    saved.welcome_enabled = false;
    saved.clone_enabled = false;
    editor.form.name = ' 新名称 ';
    editor.tokenInput.value = '  ';
    await editor.saveBot(valid);

    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      name: '新名称',
    });
    expect(editor.modalOpen.value).toBe(false);
    expect(onSaved).toHaveBeenCalledOnce();
  });

  it('未改动和恢复原值时不提交更改，单独关闭开关时保留 false', async () => {
    const editor = useBotEditor(vi.fn().mockResolvedValue(undefined));
    editor.openEditor(bot);
    editor.form.username = ` @${bot.username} `;
    editor.form.name = ` ${bot.name} `;
    editor.form.welcome_enabled = false;
    editor.form.welcome_enabled = true;
    await editor.saveBot(valid);
    expect(api.update).not.toHaveBeenCalled();

    editor.openEditor(bot);
    editor.form.welcome_enabled = false;
    editor.form.clone_enabled = false;
    await editor.saveBot(valid);
    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      clone_enabled: false,
      welcome_enabled: false,
    });
  });

  it('新建时仍提交完整配置和录入的令牌', async () => {
    const editor = useBotEditor(vi.fn().mockResolvedValue(undefined));
    editor.openEditor();
    editor.form.name = '新机器人';
    editor.tokenInput.value = ' synthetic-token ';
    await editor.saveBot(valid);
    expect(api.create).toHaveBeenCalledExactlyOnceWith({
      clone_enabled: true,
      enabled: false,
      name: '新机器人',
      telegram_id: null,
      token: 'synthetic-token',
      username: '',
      welcome_enabled: true,
      welcome_message: '欢迎 {first_name} 加入 {group_title}！',
    });
  });

  it('sends explicitly edited Telegram identities without losing 64-bit precision', async () => {
    const editor = useBotEditor(vi.fn().mockResolvedValue(undefined));
    editor.openEditor(bot);
    editor.form.telegram_id = '9007199254740995';
    editor.form.username = ' @updated_bot ';
    await editor.saveBot(valid);

    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      telegram_id: '9007199254740995',
      username: 'updated_bot',
    });
  });

  it('运营只能提交获准的字段且不能创建机器人', async () => {
    const editor = useBotEditor(
      vi.fn().mockResolvedValue(undefined),
      () => false,
    );
    editor.openEditor();
    expect(editor.modalOpen.value).toBe(false);

    editor.openEditor(bot);
    editor.form.name = '运营修改';
    editor.form.enabled = !bot.enabled;
    editor.form.telegram_id = '9007199254740995';
    editor.form.username = 'restricted';
    editor.form.clone_enabled = !bot.clone_enabled;
    editor.tokenInput.value = 'synthetic-token';
    await editor.saveBot(valid);

    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      enabled: !bot.enabled,
      name: '运营修改',
    });
  });

  it('retains failed edits, then replaces or explicitly clears the token', async () => {
    api.update.mockRejectedValueOnce(new Error('synthetic request failure'));
    const onSaved = vi.fn().mockResolvedValue(undefined);
    const editor = useBotEditor(onSaved);
    editor.openEditor(bot);
    editor.tokenInput.value = ' synthetic-replacement ';
    editor.form.enabled = true;
    await editor.saveBot(valid);

    expect(editor.modalOpen.value).toBe(true);
    expect(editor.saving.value).toBe(false);
    expect(editor.tokenInput.value).toBe(' synthetic-replacement ');
    expect(onSaved).not.toHaveBeenCalled();
    expect(editor.saveError.value).toBe('保存机器人失败，请重试');

    await editor.saveBot(valid);
    expect(api.update).toHaveBeenLastCalledWith(bot.id, {
      enabled: true,
      token: 'synthetic-replacement',
    });
    expect(editor.tokenInput.value).toBe('');
    expect(editor.saveError.value).toBe('');

    editor.openEditor(bot);
    editor.clearStoredToken.value = true;
    await editor.saveBot(valid);
    expect(api.update).toHaveBeenLastCalledWith(bot.id, { token: '' });
  });
});

describe('bot enable changes', () => {
  beforeEach(() => vi.resetAllMocks());

  it('patches only enabled and ignores duplicate clicks while saving', async () => {
    api.update.mockResolvedValue({ ...bot, enabled: true });
    const onUpdated = vi.fn().mockResolvedValue(undefined);
    const workflow = useBotEnabled(onUpdated);
    const pending = workflow.toggleBotEnabled(bot);
    expect(workflow.updatingEnabledIds.has(bot.id)).toBe(true);
    await workflow.toggleBotEnabled(bot);
    await pending;

    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      enabled: true,
    });
    expect(onUpdated).toHaveBeenCalledExactlyOnceWith({
      ...bot,
      enabled: true,
    });
    expect(workflow.updatingEnabledIds.has(bot.id)).toBe(false);
  });

  it('requires a usable credential to start and allows stopping regardless of it', async () => {
    const workflow = useBotEnabled(vi.fn().mockResolvedValue(undefined));
    await workflow.toggleBotEnabled({ ...bot, credential_configured: false });
    expect(api.update).not.toHaveBeenCalled();
    expect(feedback.warning).toHaveBeenCalledOnce();

    api.update.mockResolvedValue(bot);
    await workflow.toggleBotEnabled({
      ...bot,
      credential_configured: false,
      enabled: true,
    });
    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      enabled: false,
    });
  });
});
