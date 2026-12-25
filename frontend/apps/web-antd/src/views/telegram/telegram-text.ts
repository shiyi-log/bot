export const TELEGRAM_TEXT_LIMIT = 4096;

export function telegramTextLength(text: string): number {
  let length = 0;
  for (const character of text) {
    length += character.codePointAt(0)! > 0xffff ? 2 : 1;
  }
  return length;
}
