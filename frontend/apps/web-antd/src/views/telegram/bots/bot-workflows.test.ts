import type { TelegramBot } from '../../../api/telegram-bots';

import { beforeEach, describe, expect, it, vi } from 'vitest';

import { BotApiError } from '../../../api/bot-api-error';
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
  updated_at: '2026-01-13T05:00:00.000000Z',
  username: 'example_bot',
  welcome_enabled: true,
  welcome_message: '欢迎！',
};

const newVersion = '2026-01-13T05:00:01.000000Z';
const valid = () => Promise.resolve();

describe('bot editor', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    api.update.mockImplementation(async (id, fields) => {
      const { token, expected_updated_at, ...values } = fields;
      expect(expected_updated_at).toBe(bot.updated_at);
      return {
        ...bot,
        ...values,
        id,
        credential_source: token === '' ? null : 'stored',
        credential_configured: token !== '',
        updated_at: newVersion,
      };
    });
    api.create.mockImplementation(async ({ token, ...values }) => ({
      ...bot,
      ...values,
      id: 22,
      credential_source: token ? 'stored' : null,
      credential_configured: !!token,
      updated_at: newVersion,
    }));
  });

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
      expected_updated_at: bot.updated_at,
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
      expected_updated_at: bot.updated_at,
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
      expected_updated_at: bot.updated_at,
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
      expected_updated_at: bot.updated_at,
      telegram_id: '9007199254740995',
      username: 'updated_bot',
    });
  });

  it.each([
    ['00123', 123],
    ['000', 0],
    ['009223372036854775807', '9223372036854775807'],
    ['-009223372036854775808', '-9223372036854775808'],
  ] as const)('创建和编辑时核对十进制 ID %s 的回执', async (input, id) => {
    const onSaved = vi.fn().mockResolvedValue(undefined);
    const editor = useBotEditor(onSaved);
    api.create.mockImplementationOnce(async (fields) => ({
      ...bot,
      ...fields,
      telegram_id: id,
    }));
    editor.openEditor();
    editor.form.name = bot.name;
    editor.form.telegram_id = input;
    await editor.saveBot(valid);
    expect(api.create).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ telegram_id: String(id) }),
    );
    expect(editor.needsReload.value).toBe(false);

    api.update.mockResolvedValueOnce({
      ...bot,
      telegram_id: id,
      updated_at: newVersion,
    });
    editor.openEditor(bot);
    editor.form.telegram_id = input;
    await editor.saveBot(valid);
    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      expected_updated_at: bot.updated_at,
      telegram_id: String(id),
    });
    expect(editor.needsReload.value).toBe(false);
    expect(onSaved).toHaveBeenCalledTimes(2);
  });

  it('仅增加前导零不提交，相邻的超安全整数仍须匹配回执', async () => {
    const onSaved = vi.fn().mockResolvedValue(undefined);
    const editor = useBotEditor(onSaved);
    editor.openEditor(bot);
    editor.form.telegram_id = '009007199254740993';
    await editor.saveBot(valid);
    expect(api.update).not.toHaveBeenCalled();
    onSaved.mockClear();

    api.update.mockResolvedValueOnce({ ...bot, updated_at: newVersion });
    editor.openEditor(bot);
    editor.form.telegram_id = '009007199254740992';
    await editor.saveBot(valid);
    expect(editor.needsReload.value).toBe(true);
    await editor.saveBot(valid);
    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      expected_updated_at: bot.updated_at,
      telegram_id: '9007199254740992',
    });
    expect(onSaved).not.toHaveBeenCalled();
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
      expected_updated_at: bot.updated_at,
      enabled: !bot.enabled,
      name: '运营修改',
    });
  });

  it('retains failed edits, then replaces or explicitly clears the token', async () => {
    api.update.mockRejectedValueOnce(new BotApiError(400, 'invalid field'));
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
    expect(editor.saveError.value).toContain('检查令牌格式');

    await editor.saveBot(valid);
    expect(api.update).toHaveBeenLastCalledWith(bot.id, {
      expected_updated_at: bot.updated_at,
      enabled: false,
      token: 'synthetic-replacement',
    });
    expect(editor.tokenInput.value).toBe('');
    expect(editor.saveError.value).toBe('');

    editor.openEditor(bot);
    editor.clearStoredToken.value = true;
    await editor.saveBot(valid);
    expect(api.update).toHaveBeenLastCalledWith(bot.id, {
      expected_updated_at: bot.updated_at,
      token: '',
      enabled: false,
    });
  });
});

describe('bot enable changes', () => {
  beforeEach(() => vi.resetAllMocks());

  it('patches only enabled with the version and ignores duplicate clicks while saving', async () => {
    api.update.mockResolvedValue({
      ...bot,
      enabled: true,
      updated_at: newVersion,
    });
    const onUpdated = vi.fn().mockResolvedValue(undefined);
    const workflow = useBotEnabled(onUpdated);
    const pending = workflow.toggleBotEnabled(bot);
    expect(workflow.updatingEnabledIds.has(bot.id)).toBe(true);
    await workflow.toggleBotEnabled(bot);
    await pending;

    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      expected_updated_at: bot.updated_at,
      enabled: true,
    });
    expect(onUpdated).toHaveBeenCalledExactlyOnceWith({
      ...bot,
      updated_at: newVersion,
      enabled: true,
    });
    expect(workflow.updatingEnabledIds.has(bot.id)).toBe(false);
  });

  it('requires a usable credential to start and allows stopping regardless of it', async () => {
    const workflow = useBotEnabled(vi.fn().mockResolvedValue(undefined));
    await workflow.toggleBotEnabled({ ...bot, credential_configured: false });
    expect(api.update).not.toHaveBeenCalled();
    expect(feedback.warning).toHaveBeenCalledOnce();

    api.update.mockResolvedValue({ ...bot, updated_at: newVersion });
    await workflow.toggleBotEnabled({
      ...bot,
      credential_configured: false,
      enabled: true,
    });
    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      expected_updated_at: bot.updated_at,
      enabled: false,
    });
  });
});

describe('机器人保存结果核对', () => {
  beforeEach(() => vi.resetAllMocks());

  it.each([
    undefined,
    { ...bot, enabled: true, updated_at: newVersion, id: 13 },
    { ...bot, enabled: true },
    { ...bot, enabled: true, updated_at: 'invalid' },
    { ...bot, enabled: true, updated_at: '2026-01-13T04:59:59.999999Z' },
    { ...bot, enabled: true, updated_at: '2026-01-13T13:00:00+08:00' },
    { ...bot, enabled: false, updated_at: newVersion },
  ])('回执缺失、目标或版本与预期不一致时只重读，不重发', async (result) => {
    api.update.mockResolvedValue(result);
    const update = vi.fn();
    const reload = vi.fn();
    const workflow = useBotEnabled(update, reload);
    await workflow.toggleBotEnabled(bot);
    expect(api.update).toHaveBeenCalledOnce();
    expect(reload).toHaveBeenCalledOnce();
    expect(update).not.toHaveBeenCalled();
    expect(feedback.success).not.toHaveBeenCalled();
    expect(feedback.warning).toHaveBeenCalledWith(
      expect.stringContaining('核对'),
    );
    expect(workflow.updatingEnabledIds.size).toBe(0);
  });

  it('连接中断时不展示底层错误，不自动重发', async () => {
    api.update.mockRejectedValue(new Error('synthetic-private-message'));
    const reload = vi.fn();
    await useBotEnabled(vi.fn(), reload).toggleBotEnabled(bot);
    expect(feedback.warning).toHaveBeenCalledExactlyOnceWith(
      '启停保存结果未知，请刷新核对配置后再操作',
    );
    expect(feedback.success).not.toHaveBeenCalled();
    expect(reload).toHaveBeenCalledOnce();
    expect(api.update).toHaveBeenCalledOnce();
  });

  it('接受比原版本增加一微秒的新回执', async () => {
    const updated = {
      ...bot,
      enabled: true,
      updated_at: '2026-01-13T13:00:00.000001+08:00',
    };
    api.update.mockResolvedValue(updated);
    const refresh = vi.fn();
    await useBotEnabled(refresh).toggleBotEnabled(bot);
    expect(refresh).toHaveBeenCalledExactlyOnceWith(updated);
    expect(feedback.success).toHaveBeenCalledOnce();
  });

  it('旧记录缺失版本时不发送无版本启停或编辑请求', async () => {
    const current = { ...bot, updated_at: '' };
    const reload = vi.fn();
    await useBotEnabled(vi.fn(), reload).toggleBotEnabled(current);
    expect(reload).toHaveBeenCalledOnce();
    const editor = useBotEditor(vi.fn());
    editor.openEditor(current);
    editor.form.name = '改名';
    await editor.saveBot(valid);
    expect(editor.needsReload.value).toBe(true);
    expect(api.update).not.toHaveBeenCalled();
  });

  it('列表刷新失败时弹窗也不能启动，停止仍可提交', async () => {
    const editor = useBotEditor(
      vi.fn(),
      () => true,
      () => true,
      () => false,
    );
    editor.openEditor(bot);
    editor.form.enabled = true;
    await editor.saveBot(valid);
    expect(api.update).not.toHaveBeenCalled();
    expect(editor.saveError.value).toContain('列表刷新失败');
    editor.openEditor({ ...bot, enabled: true });
    editor.form.enabled = false;
    api.update.mockResolvedValue({ ...bot, updated_at: newVersion });
    await editor.saveBot(valid);
    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      enabled: false,
      expected_updated_at: bot.updated_at,
    });
  });

  it.each([
    [null, false, true],
    ['environment', true, true],
    ['environment', false, false],
    [undefined, false, false],
    ['stored', true, false],
  ] as const)(
    '清除令牌后核对来源 %s 和可用性 %s',
    async (source, configured, accepted) => {
      const editor = useBotEditor(vi.fn());
      editor.openEditor({ ...bot, enabled: true });
      editor.clearStoredToken.value = true;
      api.update.mockResolvedValue({
        ...bot,
        updated_at: newVersion,
        credential_source: source,
        credential_configured: configured,
      });
      await editor.saveBot(valid);
      expect(editor.needsReload.value).toBe(!accepted);
      expect(feedback.success).toHaveBeenCalledTimes(accepted ? 1 : 0);
    },
  );

  it('保存成功但回读失败仍区分配置和实际状态', async () => {
    api.update.mockResolvedValue({
      ...bot,
      enabled: true,
      updated_at: newVersion,
      runtime_state: 'blocked',
    });
    const refresh = vi.fn().mockRejectedValue(new Error('unavailable'));
    await useBotEnabled(refresh).toggleBotEnabled(bot);
    expect(feedback.success).toHaveBeenCalledExactlyOnceWith(
      '启动配置已保存，请核对本机轮询状态',
    );
    expect(feedback.warning).toHaveBeenCalledExactlyOnceWith(
      '配置已保存，列表刷新失败，请手动刷新核对',
    );
    expect(feedback.error).not.toHaveBeenCalled();
    expect(api.update).toHaveBeenCalledOnce();
  });

  it.each([
    new BotApiError(409, 'synthetic-private-message'),
    new Error('synthetic-private-message'),
  ])('配置冲突或结果未知后抹掉令牌草稿并禁止直接重发', async (error) => {
    api.update.mockRejectedValue(error);
    const editor = useBotEditor(vi.fn());
    editor.openEditor({ ...bot, enabled: true });
    editor.tokenInput.value = 'synthetic-replacement';
    await editor.saveBot(valid);
    await editor.saveBot(valid);
    expect(api.update).toHaveBeenCalledExactlyOnceWith(bot.id, {
      token: 'synthetic-replacement',
      enabled: false,
      expected_updated_at: bot.updated_at,
    });
    expect(editor.tokenInput.value).toBe('');
    expect(editor.needsReload.value).toBe(true);
    expect(editor.saveError.value).toContain('刷新列表核对');
    expect(editor.saveError.value).not.toContain('synthetic-private-message');
    expect(feedback.success).not.toHaveBeenCalled();
  });

  it('创建回执不一致，禁止重复创建', async () => {
    api.create.mockResolvedValue({ ...bot, id: 2, name: '其他名称' });
    const editor = useBotEditor(vi.fn());
    editor.openEditor();
    editor.form.name = '本次新增';
    await editor.saveBot(valid);
    await editor.saveBot(valid);
    expect(api.create).toHaveBeenCalledOnce();
    expect(editor.needsReload.value).toBe(true);
    expect(feedback.success).not.toHaveBeenCalled();
  });
});
