import type { TypedSchema } from 'vee-validate';

import { isObject } from '@vben-core/shared/utils';

import { ZodDefault, ZodPipe, ZodPrefault, ZodTransform, ZodType } from 'zod';

export function unwrapRule(schema: ZodType): ZodType {
  if ('innerType' in schema.def && schema.def.innerType instanceof ZodType) {
    return schema.def.innerType;
  }
  return schema;
}

function getInnerRule(schema: ZodType): ZodType {
  if (schema instanceof ZodPipe) {
    const innerRule =
      schema.in instanceof ZodTransform ? schema.out : schema.in;
    return innerRule instanceof ZodType ? innerRule : schema;
  }
  return unwrapRule(schema);
}

export function getBaseRules(schema: ZodType): ZodType {
  const innerRule = getInnerRule(schema);
  return innerRule === schema ? schema : getBaseRules(innerRule);
}

export function getDefaultValueInZodStack(schema: ZodType): unknown {
  if (schema instanceof ZodDefault || schema instanceof ZodPrefault) {
    return schema.def.defaultValue;
  }
  const innerRule = getInnerRule(schema);
  return innerRule === schema
    ? undefined
    : getDefaultValueInZodStack(innerRule);
}

export function toFieldSchema(schema: ZodType): TypedSchema<unknown> {
  return {
    __type: 'VVTypedSchema',
    describe: () => ({ exists: true, required: !schema.isOptional() }),
    async parse(value) {
      const result = await schema.safeParseAsync(value);
      if (result.success) {
        return { errors: [], value: result.data };
      }
      return {
        errors: [{ errors: result.error.issues.map(({ message }) => message) }],
      };
    },
  };
}

export function isEventObjectLike(obj: any) {
  if (!obj || !isObject(obj)) {
    return false;
  }
  return Reflect.has(obj, 'target') && Reflect.has(obj, 'stopPropagation');
}
