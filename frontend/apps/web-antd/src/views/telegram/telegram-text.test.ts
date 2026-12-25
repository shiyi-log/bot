import { describe, expect, it } from 'vitest';

import { TELEGRAM_TEXT_LIMIT, telegramTextLength } from './telegram-text';

describe('telegramTextLength', () => {
  it('counts UTF-16 code units for Telegram message limits', () => {
    expect(telegramTextLength('字'.repeat(TELEGRAM_TEXT_LIMIT))).toBe(
      TELEGRAM_TEXT_LIMIT,
    );
    expect(telegramTextLength('😀')).toBe(2);
    expect(telegramTextLength('😀'.repeat(2048))).toBe(TELEGRAM_TEXT_LIMIT);
    expect(telegramTextLength('😀'.repeat(4096))).toBe(
      TELEGRAM_TEXT_LIMIT * 2,
    );
  });
});
