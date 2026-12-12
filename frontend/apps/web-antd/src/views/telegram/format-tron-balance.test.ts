import { describe, expect, it } from 'vitest';

import { formatTronBalance } from './format-tron-balance';

describe('formatTronBalance', () => {
  it.each([
    [0, '0'],
    [1, '0.000001'],
    [-1, '-0.000001'],
    [1_200_100, '1.2001'],
    [Number.MAX_SAFE_INTEGER, '9,007,199,254.740991'],
    [Number.MAX_SAFE_INTEGER + 1, '超出显示精度'],
    [undefined, '—'],
  ])('将最小单位 %s 显示为 %s', (balanceSun, display) => {
    expect(formatTronBalance(balanceSun)).toBe(display);
  });
});
