// 仅比较表单明确选取并完成规范化的标量字段。只写凭据由调用方单独处理。
export function changedFields<
  T extends Record<string, boolean | null | number | string>,
>(initial: T, draft: T): Partial<T> {
  const changes: Partial<T> = {};
  for (const key of Object.keys(draft) as Array<keyof T>) {
    if (draft[key] !== initial[key]) changes[key] = draft[key];
  }
  return changes;
}
