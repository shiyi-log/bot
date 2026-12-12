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

  it('omits the credential and unchanged identity fields when editing other settings', async () => {
    const onSaved = vi.fn().mockResolvedValue(undefined);
    const editor = useBotEditor(onSaved);
    editor.openEditor(bot);
    editor.tokenInput.value = '  ';
    await editor.saveBot(valid);

    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      clone_enabled: bot.clone_enabled,
      name: bot.name,
      welcome_enabled: bot.welcome_enabled,
      welcome_message: bot.welcome_message,
    });
    expect(editor.modalOpen.value).toBe(false);
    expect(onSaved).toHaveBeenCalledOnce();
  });

  it('sends explicitly edited Telegram identities without losing 64-bit precision', async () => {
    const editor = useBotEditor(vi.fn().mockResolvedValue(undefined));
    editor.openEditor(bot);
    editor.form.telegram_id = '9007199254740995';
    editor.form.username = ' @updated_bot ';
    await editor.saveBot(valid);

    expect(api.update).toHaveBeenCalledWith(
      bot.id,
      expect.objectContaining({
        telegram_id: '9007199254740995',
        username: 'updated_bot',
      }),
    );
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
      welcome_enabled: bot.welcome_enabled,
      welcome_message: bot.welcome_message,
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
    expect(api.update).toHaveBeenLastCalledWith(
      bot.id,
      expect.objectContaining({
        enabled: true,
        token: 'synthetic-replacement',
      }),
    );
    expect(editor.tokenInput.value).toBe('');
    expect(editor.saveError.value).toBe('');

    editor.openEditor(bot);
    editor.clearStoredToken.value = true;
    await editor.saveBot(valid);
    expect(api.update).toHaveBeenLastCalledWith(
      bot.id,
      expect.objectContaining({ token: '' }),
    );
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
