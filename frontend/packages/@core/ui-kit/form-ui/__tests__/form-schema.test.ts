import { validate } from 'vee-validate';
import { describe, expect, it } from 'vitest';
import { z } from 'zod';

import {
  getBaseRules,
  getDefaultValueInZodStack,
  toFieldSchema,
} from '../src/form-render/helper';

describe('Zod form schema', () => {
  it('passes parsed values and asynchronous validation errors to vee-validate', async () => {
    const rule = toFieldSchema(
      z
        .string()
        .trim()
        .refine(async (value) => value.length > 0, '请输入名称'),
    );

    await expect(validate(' Bot ', rule)).resolves.toMatchObject({
      errors: [],
      valid: true,
      value: 'Bot',
    });
    await expect(validate(' ', rule)).resolves.toMatchObject({
      errors: ['请输入名称'],
      valid: false,
    });
    expect(rule.describe?.()).toEqual({ exists: true, required: true });
    expect(toFieldSchema(z.string().optional()).describe?.()).toEqual({
      exists: true,
      required: false,
    });
  });

  it('finds explicit defaults and base rules inside wrapped schemas', () => {
    const baseRule = z.string();
    const rule = baseRule
      .transform((value) => value.trim())
      .default('')
      .optional();

    expect(getBaseRules(rule)).toBe(baseRule);
    expect(getDefaultValueInZodStack(rule)).toBe('');
    expect(getDefaultValueInZodStack(baseRule)).toBeUndefined();
  });
});
